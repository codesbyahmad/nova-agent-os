"""N.O.V.A. Agent OS v5.0 — Hyperion Neural Hub (FastAPI).

Security model
--------------
* When ``NOVA_ACCESS_TOKEN`` is set, EVERY ``/api/*`` HTTP route is gated by the
  ``enforce_access_token`` middleware (constant-time comparison) and every
  ``/ws/*`` endpoint verifies the token before accepting. ``/health`` and ``/``
  stay public so local launchers can probe liveness.
* CORS is restricted to localhost origins (plus optional ``NOVA_CORS_ORIGINS``).
* Uploads, query parameters, path IDs and WebSocket control frames are validated
  and size-limited.
* OS/device command execution is policy-gated through ``core.command_executor``
  (allowlist + explicit confirmation for high-impact commands).

This module never imports ``google.genai`` directly: all model SDK usage lives
behind ``core.providers``.
"""

import asyncio
import contextlib
import json
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal, Optional

from dotenv import load_dotenv
from fastapi import (
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictBool, field_validator

from core import (
    AVAILABLE_MODELS,
    AVAILABLE_VOICES,
    EpisodicMemoryStore,
    MissionQueueStore,
    NeuralAudioBrain,
    NovaOrchestrator,
    SpokeMeshManager,
    SystemTelemetryMonitor,
    evaluate_device_command,
    get_model_tier,
    get_policy_status,
    require_rest_token,
    resolve_model,
    verify_access_token,
    verify_ws_token,
)
from core.brain import ALLOWED_VOICE_IDS, detect_image_mime
from core.command_executor import validate_command_args
from core.compliance import purge_persisted_data
from core.learning import AdaptiveLearner

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

load_dotenv(BASE_DIR / ".env")

nova: Optional[NovaOrchestrator] = None

# ─── Validation limits ────────────────────────────────────────────────────────

MAX_AUDIO_UPLOAD_BYTES = int(os.environ.get("NOVA_MAX_AUDIO_BYTES", str(15 * 1024 * 1024)))
MAX_IMAGE_UPLOAD_BYTES = int(os.environ.get("NOVA_MAX_IMAGE_BYTES", str(10 * 1024 * 1024)))
MAX_WS_AUDIO_BYTES = int(os.environ.get("NOVA_MAX_WS_AUDIO_BYTES", str(20 * 1024 * 1024)))

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{0,63}$")
_PLATFORM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.\-]{0,31}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

_ALLOWED_SAMPLE_RATES = {8000, 16000, 22050, 24000, 44100, 48000}
_ALLOWED_WS_MIME = {
    "audio/pcm",
    "audio/wav",
    "audio/x-wav",
    "audio/webm",
    "audio/ogg",
    "audio/mp4",
    "audio/mpeg",
}
_ALLOWED_AUDIO_EXTRA_TYPES = {"application/octet-stream", "video/webm", "video/mp4"}
_ALLOWED_IMAGE_MIMES = {"image/png", "image/jpeg", "image/webp", "image/gif"}


def check_token(authorization: Optional[str] = Header(default=None), token: Optional[str] = None):
    require_rest_token(authorization=authorization, query_token=token)


def _require_nova() -> NovaOrchestrator:
    if nova is None:
        raise HTTPException(status_code=503, detail="Neural Hub initializing")
    return nova


def _validate_id(value: str, label: str = "id") -> str:
    if not _ID_RE.match(value or ""):
        raise HTTPException(status_code=400, detail=f"Invalid {label}")
    return value


def _validate_platform(value: str) -> str:
    cleaned = (value or "").strip()
    if not _PLATFORM_RE.match(cleaned):
        raise HTTPException(status_code=400, detail="Invalid platform identifier")
    return cleaned


def _sanitize_label(value: Optional[str], default: str, max_len: int = 64) -> str:
    raw = _CONTROL_RE.sub("", value or "").strip()
    return (raw or default)[:max_len]


def _validate_audio_content_type(content_type: Optional[str]) -> None:
    ct = (content_type or "").split(";")[0].strip().lower()
    if not ct:
        return
    if ct.startswith("audio/") or ct in _ALLOWED_AUDIO_EXTRA_TYPES:
        return
    raise HTTPException(status_code=415, detail="Unsupported audio content type")


def _resolve_requested_model(model: Optional[str], default_model: str) -> Optional[str]:
    if not model:
        return None
    try:
        return resolve_model(requested=model, default_model=default_model)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@asynccontextmanager
async def lifespan(app: FastAPI):
    global nova
    persist_dir = os.environ.get("CHROMA_DIR", str(BASE_DIR / "nova_memory_db"))
    if not os.path.isabs(persist_dir):
        persist_dir = str((BASE_DIR / persist_dir).resolve())

    nova = NovaOrchestrator(
        brain=NeuralAudioBrain(),
        memory=EpisodicMemoryStore(persist_dir=persist_dir),
        missions=MissionQueueStore(persist_dir=persist_dir),
        mesh=SpokeMeshManager(),
        telemetry=SystemTelemetryMonitor(),
        learner=AdaptiveLearner(),
    )
    try:
        yield
    finally:
        aclose = getattr(nova.brain, "aclose", None)
        if aclose is not None:
            with contextlib.suppress(Exception):
                await aclose()


app = FastAPI(title="N.O.V.A. Agent OS — Hyperion Neural Hub", version="5.0.0", lifespan=lifespan)


# ─── Auth middleware (all /api/*) + localhost-only CORS ───────────────────────

@app.middleware("http")
async def enforce_access_token(request: Request, call_next):
    path = request.url.path
    if path == "/api" or path.startswith("/api/"):
        if not verify_access_token(
            authorization=request.headers.get("authorization"),
            query_token=request.query_params.get("token"),
        ):
            return JSONResponse(status_code=401, content={"detail": "Unauthorized Spoke"})
    return await call_next(request)


# Registered AFTER the auth middleware so CORS wraps it (401s stay readable by
# local browser UIs). Origins are limited to localhost unless explicitly extended.
_extra_cors_origins = [
    origin.strip()
    for origin in os.environ.get("NOVA_CORS_ORIGINS", "").split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_extra_cors_origins,
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$",
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ─── Request Schemas ──────────────────────────────────────────────────────────

class ModelSelectRequest(BaseModel):
    model: str = Field(..., min_length=1, max_length=80)


class SpeakRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=1200)
    voice: str = Field(default="Kore", max_length=32)
    style: str = Field(default="clear, natural, and warm", max_length=200)

    @field_validator("text")
    @classmethod
    def _text_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text must not be blank")
        return value

    @field_validator("voice")
    @classmethod
    def _known_voice(cls, value: str) -> str:
        if value not in ALLOWED_VOICE_IDS:
            raise ValueError(f"voice must be one of {sorted(ALLOWED_VOICE_IDS)}")
        return value


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    history: list[dict[str, str]] = Field(default_factory=list, max_length=20)
    model: Optional[str] = Field(default=None, max_length=80)

    @field_validator("message")
    @classmethod
    def _message_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("message must not be blank")
        return value

    @field_validator("history")
    @classmethod
    def _clean_history(cls, value: list[dict[str, str]]) -> list[dict[str, str]]:
        cleaned: list[dict[str, str]] = []
        for turn in value:
            if not isinstance(turn, dict):
                raise ValueError("history entries must be JSON objects")
            role = str(turn.get("role", "user")).strip().lower()
            if role not in {"user", "assistant", "system"}:
                raise ValueError("history role must be user, assistant, or system")
            text = str(turn.get("text", ""))
            if len(text) > 2000:
                raise ValueError("history text too long (max 2000 chars)")
            cleaned.append({"role": role, "text": text})
        return cleaned


class MissionCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    priority: Literal["low", "medium", "high", "critical"] = "medium"
    due_hint: str = Field(default="", max_length=200)

    @field_validator("title")
    @classmethod
    def _title_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("title must not be blank")
        return value.strip()


class MissionUpdateRequest(BaseModel):
    status: Literal["active", "completed", "dismissed"]


class SpokeDispatchRequest(BaseModel):
    command: str = Field(..., min_length=1, max_length=64)
    target_spoke_id: Optional[str] = Field(
        default=None, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$"
    )
    args: dict[str, Any] = Field(default_factory=dict)
    # StrictBool: only a literal JSON true unlocks high-impact commands.
    confirmed: StrictBool = False


class LearningCorrectionRequest(BaseModel):
    wrong: str = Field(..., min_length=1, max_length=120)
    correct: str = Field(..., min_length=1, max_length=120)

    @field_validator("wrong", "correct")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("value must not be blank")
        return cleaned


class LearningFeedbackRequest(BaseModel):
    signal: Literal["useful", "dismissed"]
    alert_id: Optional[str] = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")


class PurgeRequest(BaseModel):
    confirm: StrictBool = False


# ─── Command Deck Root & Health ───────────────────────────────────────────────

@app.get("/", include_in_schema=False)
async def root_hud():
    index_file = STATIC_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return JSONResponse({"status": "online", "system": "N.O.V.A. Agent OS v5.0", "hud": "not built yet"})


@app.get("/health")
async def health():
    active_model = nova.brain.model if nova else resolve_model()
    models = AVAILABLE_MODELS
    provider_status = None
    if nova is not None:
        if hasattr(nova.brain, "available_models"):
            models = nova.brain.available_models()
        if hasattr(nova.brain, "provider_status"):
            provider_status = nova.brain.provider_status()
    return {
        "status": "online",
        "service": "nova-hub",
        "system": "N.O.V.A. Agent OS",
        "codename": "HYPERION",
        "version": "5.0.0",
        "pid": os.getpid(),
        "instance_root": str(BASE_DIR.parent),
        "model": active_model,
        "tts_model": nova.brain.tts_model if nova else "gemini-3.8-flash-lite-tts",
        "live_model": nova.brain.live_transcribe_model if nova else "gemini-3.5-transcribe-live",
        "memory_engine": nova.memory.engine_name if nova else "initializing",
        "connected_spokes": len(nova.mesh.list_spokes()) if nova else 0,
        "policy": get_policy_status(active_model=active_model),
        "provider_status": provider_status,
        "models": models,
        "voices": AVAILABLE_VOICES,
    }


@app.get("/api/policy/status")
async def policy_status(
    authorization: Optional[str] = Header(default=None),
    token: Optional[str] = Query(default=None),
):
    check_token(authorization, token)
    active_model = nova.brain.model if nova else resolve_model()
    return get_policy_status(active_model=active_model)


@app.post("/api/config/model")
async def set_model(req: ModelSelectRequest, authorization: Optional[str] = Header(default=None)):
    check_token(authorization)
    orch = _require_nova()
    try:
        resolved = resolve_model(requested=req.model, default_model=orch.brain.model)
        updated = orch.brain.set_model(resolved)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    await orch.mesh.broadcast({"type": "model_changed", "model": updated})
    return {"model": updated, "tier": get_model_tier(updated), "status": "switched"}


# ─── Audio Decode Pipeline (v3.0 Compatible + v5.0 Enriched) ──────────────────

@app.post("/api/decode")
async def api_decode(
    file: UploadFile = File(...),
    platform: str = Form(default="web-hud"),
    model: Optional[str] = Form(default=None, max_length=80),
    response_format: Literal["json", "text", "sse"] = Query(default="json"),
    authorization: Optional[str] = Header(default=None),
):
    check_token(authorization)
    orch = _require_nova()

    _validate_audio_content_type(file.content_type)
    safe_platform = _validate_platform(platform)

    data = await file.read(MAX_AUDIO_UPLOAD_BYTES + 1)
    if not data:
        raise HTTPException(status_code=400, detail="Empty audio stream")
    if len(data) > MAX_AUDIO_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Audio payload exceeds size limit")

    resolved_model = _resolve_requested_model(model, orch.brain.model)

    if response_format == "sse":
        async def sse_gen():
            yield f"data: {json.dumps({'type': 'state', 'state': 'thinking'})}\n\n"
            try:
                async for token in orch.brain.stream_plain_decode(
                    data, mime_type=file.content_type, model_override=resolved_model
                ):
                    yield f"data: {json.dumps({'type': 'chunk', 'text': token})}\n\n"
            except Exception as exc:
                yield f"data: {json.dumps({'type': 'error', 'detail': type(exc).__name__})}\n\n"
            yield f"data: {json.dumps({'type': 'done', 'state': 'happy'})}\n\n"

        return StreamingResponse(sse_gen(), media_type="text/event-stream")

    result = await orch.execute_audio_pipeline(
        audio_bytes=data,
        mime_type=file.content_type,
        platform=safe_platform,
        model_override=resolved_model,
    )
    if response_format == "text":
        return PlainTextResponse(content=result.formatted_display)
    return result


# ─── Optical Vision Cortex Pipeline ───────────────────────────────────────────

@app.post("/api/vision/analyze")
async def api_vision_analyze(
    file: UploadFile = File(...),
    prompt: str = Form(default="", max_length=1000),
    platform: str = Form(default="web-hud"),
    model: Optional[str] = Form(default=None, max_length=80),
    authorization: Optional[str] = Header(default=None),
):
    check_token(authorization)
    orch = _require_nova()

    safe_platform = _validate_platform(platform)
    img_bytes = await file.read(MAX_IMAGE_UPLOAD_BYTES + 1)
    if not img_bytes:
        raise HTTPException(status_code=400, detail="Empty image frame")
    if len(img_bytes) > MAX_IMAGE_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Image payload exceeds size limit")

    declared = (file.content_type or "").split(";")[0].strip().lower()
    if declared and declared != "application/octet-stream" and not declared.startswith("image/"):
        raise HTTPException(status_code=415, detail="Unsupported image content type")
    detected_mime = detect_image_mime(img_bytes, file.content_type)
    if detected_mime not in _ALLOWED_IMAGE_MIMES:
        raise HTTPException(status_code=415, detail="Unsupported image format")

    resolved_model = _resolve_requested_model(model, orch.brain.model)

    return await orch.execute_vision_pipeline(
        image_bytes=img_bytes,
        mime_type=detected_mime,
        prompt_hint=prompt,
        platform=safe_platform,
        model_override=resolved_model,
    )


# ─── Two-Way Neural Voice Synthesis (TTS via capable provider) ────────────────

@app.post("/api/tts/speak")
async def api_tts_speak(req: SpeakRequest, authorization: Optional[str] = Header(default=None)):
    check_token(authorization)
    orch = _require_nova()
    try:
        audio_bytes, mime, model_used, latency_ms = await orch.execute_tts_pipeline(
            text=req.text, voice=req.voice, style=req.style
        )
        return Response(
            content=audio_bytes,
            media_type=mime,
            headers={
                "X-Nova-Model": model_used,
                "X-Nova-Latency-Ms": str(latency_ms),
                "X-Nova-Voice": req.voice,
            },
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Speech synthesis failed ({type(exc).__name__})")


# ─── Streaming Agent Command Terminal ─────────────────────────────────────────

@app.post("/api/agent/chat")
async def api_agent_chat(req: ChatRequest, authorization: Optional[str] = Header(default=None)):
    check_token(authorization)
    orch = _require_nova()
    resolved_model = _resolve_requested_model(req.model, orch.brain.model)

    async def event_stream():
        try:
            async for ev in orch.stream_chat_pipeline(
                message=req.message,
                history=req.history,
                model_override=resolved_model,
            ):
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        except Exception as exc:
            yield f"data: {json.dumps({'type': 'error', 'detail': type(exc).__name__})}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


# ─── Neural Episodic Memory Vault & Constellation Graph ───────────────────────

@app.get("/api/memory/search")
async def search_memory(
    q: str = Query(..., min_length=1, max_length=500),
    limit: int = Query(default=10, ge=1, le=50),
    authorization: Optional[str] = Header(default=None),
):
    check_token(authorization)
    orch = _require_nova()
    return {"matches": await orch.memory.search(q, limit=limit)}


@app.get("/api/memory/recent")
async def recent_memory(
    limit: int = Query(default=25, ge=1, le=100),
    pinned_only: bool = Query(default=False),
    authorization: Optional[str] = Header(default=None),
):
    check_token(authorization)
    orch = _require_nova()
    return {"episodes": await orch.memory.recent(limit=limit, pinned_only=pinned_only)}


@app.get("/api/memory/stats")
async def memory_stats(authorization: Optional[str] = Header(default=None)):
    check_token(authorization)
    orch = _require_nova()
    return await orch.memory.get_stats()


@app.get("/api/memory/graph")
async def memory_graph(
    limit: int = Query(default=45, ge=5, le=100),
    authorization: Optional[str] = Header(default=None),
):
    check_token(authorization)
    orch = _require_nova()
    return await orch.memory.build_constellation_graph(limit=limit)


@app.post("/api/memory/{episode_id}/pin")
async def pin_memory(episode_id: str, authorization: Optional[str] = Header(default=None)):
    check_token(authorization)
    orch = _require_nova()
    episode_id = _validate_id(episode_id, "episode_id")
    pinned = await orch.memory.toggle_pin(episode_id)
    if pinned is None:
        raise HTTPException(status_code=404, detail="Episode not found")
    return {"id": episode_id, "pinned": pinned}


@app.delete("/api/memory/{episode_id}")
async def delete_memory(episode_id: str, authorization: Optional[str] = Header(default=None)):
    check_token(authorization)
    orch = _require_nova()
    episode_id = _validate_id(episode_id, "episode_id")
    deleted = await orch.memory.delete_episode(episode_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Episode not found")
    return {"id": episode_id, "deleted": True}


@app.get("/api/memory/export")
async def export_memory(authorization: Optional[str] = Header(default=None)):
    check_token(authorization)
    orch = _require_nova()
    episodes = await orch.memory.recent(limit=500)
    missions = await orch.missions.list_missions(status="all", limit=200)
    return JSONResponse(
        content={"system": "N.O.V.A. Agent OS v5.0", "episodes": episodes, "missions": missions},
        headers={"Content-Disposition": 'attachment; filename="nova_neural_vault_export.json"'},
    )


# ─── Tactical Mission Queue ───────────────────────────────────────────────────

@app.get("/api/missions")
async def get_missions(
    status: str = Query(default="all", max_length=16),
    authorization: Optional[str] = Header(default=None),
):
    check_token(authorization)
    if status not in {"all", "active", "completed", "dismissed"}:
        raise HTTPException(status_code=400, detail="Invalid status filter")
    orch = _require_nova()
    return {"missions": await orch.missions.list_missions(status=status)}


@app.post("/api/missions")
async def create_mission(req: MissionCreateRequest, authorization: Optional[str] = Header(default=None)):
    check_token(authorization)
    orch = _require_nova()
    mission = await orch.missions.add_mission(title=req.title, priority=req.priority, due_hint=req.due_hint)
    await orch.mesh.broadcast({"type": "mission_added", "mission": mission})
    return mission


@app.patch("/api/missions/{mission_id}")
async def patch_mission(
    mission_id: str,
    req: MissionUpdateRequest,
    authorization: Optional[str] = Header(default=None),
):
    check_token(authorization)
    orch = _require_nova()
    mission_id = _validate_id(mission_id, "mission_id")
    updated = await orch.missions.update_status(mission_id, req.status)
    if not updated:
        raise HTTPException(status_code=404, detail="Mission not found")
    await orch.mesh.broadcast({"type": "mission_updated", "mission": updated})
    return updated


@app.delete("/api/missions/{mission_id}")
async def remove_mission(mission_id: str, authorization: Optional[str] = Header(default=None)):
    check_token(authorization)
    orch = _require_nova()
    mission_id = _validate_id(mission_id, "mission_id")
    ok = await orch.missions.delete_mission(mission_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Mission not found")
    return {"id": mission_id, "deleted": True}


# ─── Multi-Spoke Mesh & Host Telemetry ────────────────────────────────────────

@app.get("/api/spokes")
async def list_spokes(authorization: Optional[str] = Header(default=None)):
    check_token(authorization)
    orch = _require_nova()
    return {"spokes": orch.mesh.list_spokes()}


@app.post("/api/spokes/dispatch")
async def dispatch_spoke_command(
    req: SpokeDispatchRequest,
    authorization: Optional[str] = Header(default=None),
):
    check_token(authorization)
    orch = _require_nova()
    decision = evaluate_device_command(req.command, confirmed=req.confirmed)
    if not decision.allowed:
        raise HTTPException(status_code=400, detail=f"Command '{req.command}' is not allowlisted")
    if decision.requires_confirmation and not decision.approved:
        return {
            "command": decision.command,
            "status": "confirmation_required",
            "requires_confirmation": True,
            "delivered_to": [],
            "count": 0,
        }
    if not decision.approved:
        return {
            "command": decision.command,
            "status": decision.reason,
            "requires_confirmation": False,
            "delivered_to": [],
            "count": 0,
        }
    try:
        clean_args = validate_command_args(req.args)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    result = await orch.mesh.dispatch_command(
        command=decision.command,
        target_spoke_id=req.target_spoke_id,
        args=clean_args,
        confirmed=(req.confirmed is True),
    )
    return {**result, "requires_confirmation": decision.requires_confirmation}


@app.get("/api/telemetry")
async def get_telemetry(authorization: Optional[str] = Header(default=None)):
    check_token(authorization)
    orch = _require_nova()
    snap = orch.telemetry.snapshot(
        active_model=orch.brain.model,
        memory_engine=orch.memory.engine_name,
        spoke_count=len(orch.mesh.list_spokes()),
    )
    snap["memory_stats"] = await orch.memory.get_stats()
    snap["spokes"] = orch.mesh.list_spokes()
    return snap


# ─── Adaptive Learning (Corrections & Feedback) + Compliance Purge ────────────

@app.post("/api/learn/correction")
async def learn_correction(
    req: LearningCorrectionRequest,
    authorization: Optional[str] = Header(default=None),
):
    check_token(authorization)
    orch = _require_nova()
    if orch.learner is None:
        raise HTTPException(status_code=503, detail="Adaptive learner unavailable")
    result = await orch.learner.correction(wrong=req.wrong, correct=req.correct)
    return {"status": "learned", **result}


@app.post("/api/learn/feedback")
async def learn_feedback(
    req: LearningFeedbackRequest,
    authorization: Optional[str] = Header(default=None),
):
    check_token(authorization)
    orch = _require_nova()
    if orch.learner is None:
        raise HTTPException(status_code=503, detail="Adaptive learner unavailable")
    result = await orch.learner.feedback(signal=req.signal, alert_id=req.alert_id)
    return {"status": "recorded", **result}


@app.get("/api/learn/snapshot")
async def learn_snapshot(authorization: Optional[str] = Header(default=None)):
    check_token(authorization)
    orch = _require_nova()
    if orch.learner is None:
        raise HTTPException(status_code=503, detail="Adaptive learner unavailable")
    return await orch.learner.snapshot()


@app.post("/api/compliance/purge")
async def compliance_purge(
    req: PurgeRequest,
    authorization: Optional[str] = Header(default=None),
):
    """Destructive purge of episodic memory, missions, learning state & legacy JSON."""
    check_token(authorization)
    if req.confirm is not True:
        raise HTTPException(status_code=400, detail="Destructive purge requires confirm=true")
    orch = _require_nova()
    episodes_deleted = await orch.memory.purge_all()
    missions_deleted = await orch.missions.purge_all()
    if orch.learner is not None:
        await orch.learner.purge()
    purge_persisted_data()
    await orch.mesh.broadcast({"type": "vault_purged"})
    return {
        "status": "purged",
        "episodes_deleted": episodes_deleted,
        "missions_deleted": missions_deleted,
    }


# ─── WebSocket 1: Spoke Audio Channel (v3.0 Compatible + Mesh Registered) ─────

def _parse_ws_control(packet_text: str) -> Optional[dict[str, Any]]:
    try:
        msg = json.loads(packet_text)
    except (ValueError, TypeError):
        return None
    return msg if isinstance(msg, dict) else None


@app.websocket("/ws/audio")
async def ws_audio_channel(
    websocket: WebSocket,
    platform: str = Query(default="windows", max_length=32),
    name: Optional[str] = Query(default=None, max_length=128),
    token: Optional[str] = Query(default=None),
):
    if not verify_ws_token(query_token=token, authorization=websocket.headers.get("authorization")):
        await websocket.close(code=1008, reason="Unauthorized")
        return
    if not _PLATFORM_RE.match((platform or "").strip()):
        await websocket.close(code=1008, reason="Invalid platform")
        return

    await websocket.accept()
    orch = _require_nova()
    safe_name = _sanitize_label(name, f"{platform.upper()} SPOKE")
    spoke = await orch.mesh.register(
        websocket=websocket,
        platform=platform,
        name=safe_name,
        role="audio-spoke",
        capabilities=["audio", "os-commands", "alerts"],
    )

    await websocket.send_json(
        {
            "type": "connected",
            "spoke_id": spoke.spoke_id,
            "state": "idle",
            "platform": platform,
            "model": orch.brain.model,
        }
    )

    pcm_buffer = bytearray()
    sample_rate = 16000
    channels = 1
    mime_type = "audio/pcm"
    model_override: Optional[str] = None

    try:
        while True:
            packet = await websocket.receive()
            if packet.get("type") == "websocket.disconnect":
                break
            orch.mesh.touch(spoke.spoke_id)
            if "bytes" in packet and packet["bytes"] is not None:
                chunk = packet["bytes"]
                if len(pcm_buffer) + len(chunk) > MAX_WS_AUDIO_BYTES:
                    pcm_buffer.clear()
                    orch.mesh.touch(spoke.spoke_id, state="idle")
                    await websocket.send_json({"type": "state", "state": "idle"})
                    await websocket.send_json({"type": "error", "detail": "Audio buffer limit exceeded"})
                    continue
                pcm_buffer.extend(chunk)
            elif "text" in packet and packet["text"] is not None:
                msg = _parse_ws_control(packet["text"])
                if msg is None:
                    await websocket.send_json({"type": "error", "detail": "Malformed JSON control frame"})
                    continue
                action = msg.get("action")

                if action == "ping":
                    await websocket.send_json({"type": "pong", "ts": msg.get("ts")})
                elif action == "start":
                    raw_sr = msg.get("sample_rate", 16000)
                    raw_ch = msg.get("channels", 1)
                    if isinstance(raw_sr, bool) or isinstance(raw_ch, bool):
                        await websocket.send_json({"type": "error", "detail": "Invalid audio parameters"})
                        continue
                    try:
                        new_sr = int(raw_sr)
                        new_ch = int(raw_ch)
                    except (TypeError, ValueError):
                        await websocket.send_json({"type": "error", "detail": "Invalid audio parameters"})
                        continue
                    if new_sr not in _ALLOWED_SAMPLE_RATES or new_ch not in (1, 2):
                        await websocket.send_json({"type": "error", "detail": "Unsupported audio parameters"})
                        continue
                    new_mime = str(msg.get("mime_type", "audio/pcm")).strip().lower()
                    if new_mime not in _ALLOWED_WS_MIME:
                        await websocket.send_json({"type": "error", "detail": "Unsupported audio mime_type"})
                        continue
                    requested_model = msg.get("model")
                    new_model_override: Optional[str] = None
                    if requested_model:
                        try:
                            new_model_override = resolve_model(
                                requested=str(requested_model), default_model=orch.brain.model
                            )
                        except ValueError as exc:
                            await websocket.send_json({"type": "error", "detail": str(exc)})
                            continue
                    pcm_buffer.clear()
                    sample_rate = new_sr
                    channels = new_ch
                    mime_type = new_mime
                    model_override = new_model_override
                    orch.mesh.touch(spoke.spoke_id, state="listening")
                    await websocket.send_json({"type": "state", "state": "listening"})
                    await orch.mesh.broadcast({"type": "core_state", "state": "listening", "source": spoke.spoke_id})

                elif action == "stop":
                    if not pcm_buffer:
                        orch.mesh.touch(spoke.spoke_id, state="idle")
                        await websocket.send_json({"type": "state", "state": "idle"})
                        await websocket.send_json({"type": "error", "detail": "No audio frames received"})
                        continue

                    orch.mesh.touch(spoke.spoke_id, state="thinking")
                    await websocket.send_json({"type": "state", "state": "thinking"})
                    await orch.mesh.broadcast({"type": "core_state", "state": "thinking", "source": spoke.spoke_id})
                    try:
                        telemetry = await orch.execute_audio_pipeline(
                            audio_bytes=bytes(pcm_buffer),
                            mime_type=mime_type,
                            platform=platform,
                            sample_rate=sample_rate,
                            channels=channels,
                            model_override=model_override,
                        )
                        pcm_buffer.clear()
                        orch.mesh.touch(spoke.spoke_id, state=telemetry.robot_state)
                        await websocket.send_json({"type": "state", "state": telemetry.robot_state})
                        await orch.mesh.broadcast(
                            {"type": "core_state", "state": telemetry.robot_state, "source": spoke.spoke_id}
                        )
                        await websocket.send_json({"type": "result", **telemetry.model_dump()})
                    except Exception as exc:
                        pcm_buffer.clear()
                        orch.mesh.touch(spoke.spoke_id, state="idle")
                        await websocket.send_json({"type": "state", "state": "idle"})
                        await orch.mesh.broadcast(
                            {"type": "core_state", "state": "idle", "source": spoke.spoke_id}
                        )
                        await websocket.send_json(
                            {
                                "type": "error",
                                "error_code": type(exc).__name__,
                                "detail": f"Audio pipeline error ({type(exc).__name__})",
                            }
                        )
    except WebSocketDisconnect:
        pass
    finally:
        await orch.mesh.unregister(spoke.spoke_id)


# ─── WebSocket 2: HUD Live Telemetry & Event Bus ──────────────────────────────

@app.websocket("/ws/telemetry")
async def ws_telemetry_channel(
    websocket: WebSocket,
    name: str = Query(default="HOLODECK COMMAND", max_length=128),
    token: Optional[str] = Query(default=None),
):
    if not verify_ws_token(query_token=token, authorization=websocket.headers.get("authorization")):
        await websocket.close(code=1008, reason="Unauthorized")
        return

    await websocket.accept()
    orch = _require_nova()
    spoke = await orch.mesh.register(
        websocket=websocket,
        platform="web-hud",
        name=_sanitize_label(name, "HOLODECK COMMAND"),
        role="command-hud",
        capabilities=["audio", "vision", "tts", "constellation", "alerts"],
    )

    async def heartbeat_loop():
        try:
            while True:
                snap = orch.telemetry.snapshot(
                    active_model=orch.brain.model,
                    memory_engine=orch.memory.engine_name,
                    spoke_count=len(orch.mesh.list_spokes()),
                )
                await websocket.send_json({"type": "telemetry", "data": snap, "spokes": orch.mesh.list_spokes()})
                await asyncio.sleep(2.0)
        except asyncio.CancelledError:
            return
        except Exception:
            return

    hb_task = asyncio.create_task(heartbeat_loop())
    try:
        while True:
            raw_text = await websocket.receive_text()
            orch.mesh.touch(spoke.spoke_id)
            msg = _parse_ws_control(raw_text)
            if msg is None:
                await websocket.send_json({"type": "error", "detail": "Malformed telemetry control frame"})
                continue
            if msg.get("action") == "ping":
                await websocket.send_json({"type": "pong", "ts": msg.get("ts")})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        hb_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await hb_task
        await orch.mesh.unregister(spoke.spoke_id)


# ─── WebSocket 3: Live Streaming Transcription Bridge (provider-agnostic) ─────

@app.websocket("/ws/live")
async def ws_live_transcribe(
    websocket: WebSocket,
    token: Optional[str] = Query(default=None),
):
    """Sub-second streaming speech-to-text relay via the configured live-capable provider."""
    if not verify_ws_token(query_token=token, authorization=websocket.headers.get("authorization")):
        await websocket.close(code=1008, reason="Unauthorized")
        return

    await websocket.accept()
    orch = _require_nova()
    live_model = orch.brain.live_transcribe_model

    try:
        async with orch.brain.live_session(model=live_model) as session:
            await websocket.send_json({"type": "live_ready", "model": getattr(session, "model", live_model)})

            async def receive_from_provider():
                try:
                    async for event in session.events():
                        if isinstance(event, dict) and event.get("type"):
                            await websocket.send_json(event)
                except (WebSocketDisconnect, asyncio.CancelledError):
                    return
                except Exception as exc:
                    with contextlib.suppress(Exception):
                        await websocket.send_json({"type": "live_error", "detail": type(exc).__name__})

            recv_task = asyncio.create_task(receive_from_provider())
            try:
                while True:
                    pkt = await websocket.receive()
                    if pkt.get("type") == "websocket.disconnect":
                        break
                    if "bytes" in pkt and pkt["bytes"] is not None:
                        await session.send_audio(pkt["bytes"])
                    elif "text" in pkt and pkt["text"] is not None:
                        data = _parse_ws_control(pkt["text"])
                        if data is None:
                            await websocket.send_json({"type": "live_error", "detail": "Malformed control frame"})
                            continue
                        if data.get("action") == "end_turn":
                            await session.end_turn()
                        elif data.get("action") == "close":
                            break
            finally:
                recv_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await recv_task
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        with contextlib.suppress(Exception):
            await websocket.send_json({"type": "live_error", "detail": type(exc).__name__})


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=os.environ.get("HUB_HOST", "127.0.0.1"),
        port=int(os.environ.get("HUB_PORT", 8000)),
    )
