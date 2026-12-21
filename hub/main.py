import asyncio
import contextlib
import json
import os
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
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from google.genai import types as genai_types
from pydantic import BaseModel, Field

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
    verify_ws_token,
)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

load_dotenv(BASE_DIR / ".env")

nova: Optional[NovaOrchestrator] = None


def check_token(authorization: Optional[str] = Header(default=None), token: Optional[str] = None):
    require_rest_token(authorization=authorization, query_token=token)


def _require_nova() -> NovaOrchestrator:
    if nova is None:
        raise HTTPException(status_code=503, detail="Neural Hub initializing")
    return nova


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
    )
    yield


app = FastAPI(title="N.O.V.A. Agent OS — Hyperion Neural Hub", version="5.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ─── Request Schemas ──────────────────────────────────────────────────────────

class ModelSelectRequest(BaseModel):
    model: str


class SpeakRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=1200)
    voice: str = Field(default="Kore")
    style: str = Field(default="clear, natural, and warm")


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    history: list[dict[str, str]] = Field(default_factory=list)
    model: Optional[str] = None


class MissionCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    priority: Literal["low", "medium", "high", "critical"] = "medium"
    due_hint: str = ""


class MissionUpdateRequest(BaseModel):
    status: Literal["active", "completed", "dismissed"]


class SpokeDispatchRequest(BaseModel):
    command: str = Field(..., min_length=1)
    target_spoke_id: Optional[str] = None
    args: dict[str, Any] = Field(default_factory=dict)
    confirmed: bool = False


# ─── Command Deck Root & Health ───────────────────────────────────────────────

@app.get("/", include_in_schema=False)
async def root_hud():
    index_file = STATIC_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return JSONResponse({"status": "online", "system": "N.O.V.A. Agent OS v5.0", "hud": "not built yet"})


@app.get("/health")
async def health():
    active_model = nova.brain.model if nova else os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
    return {
        "status": "online",
        "system": "N.O.V.A. Agent OS",
        "codename": "HYPERION",
        "version": "5.0.0",
        "model": active_model,
        "tts_model": nova.brain.tts_model if nova else "gemini-3.8-flash-lite-tts",
        "live_model": nova.brain.live_transcribe_model if nova else "gemini-3.5-transcribe-live",
        "memory_engine": nova.memory.engine_name if nova else "initializing",
        "policy": get_policy_status(active_model=active_model),
        "models": AVAILABLE_MODELS,
        "voices": AVAILABLE_VOICES,
    }


@app.get("/api/policy/status")
async def policy_status(
    authorization: Optional[str] = Header(default=None),
    token: Optional[str] = Query(default=None),
):
    check_token(authorization, token)
    active_model = nova.brain.model if nova else os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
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
    model: Optional[str] = Form(default=None),
    response_format: Literal["json", "text", "sse"] = Query(default="json"),
    authorization: Optional[str] = Header(default=None),
):
    check_token(authorization)
    orch = _require_nova()

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Empty audio stream")

    resolved_model: Optional[str] = None
    if model:
        try:
            resolved_model = resolve_model(requested=model, default_model=orch.brain.model)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    if response_format == "sse":
        async def sse_gen():
            yield f"data: {json.dumps({'type': 'state', 'state': 'thinking'})}\n\n"
            async for token in orch.brain.stream_plain_decode(
                data, mime_type=file.content_type, model_override=resolved_model
            ):
                yield f"data: {json.dumps({'type': 'chunk', 'text': token})}\n\n"
            yield f"data: {json.dumps({'type': 'done', 'state': 'happy'})}\n\n"

        return StreamingResponse(sse_gen(), media_type="text/event-stream")

    result = await orch.execute_audio_pipeline(
        audio_bytes=data,
        mime_type=file.content_type,
        platform=platform,
        model_override=resolved_model,
    )
    if response_format == "text":
        return PlainTextResponse(content=result.formatted_display)
    return result


# ─── Optical Vision Cortex Pipeline ───────────────────────────────────────────

@app.post("/api/vision/analyze")
async def api_vision_analyze(
    file: UploadFile = File(...),
    prompt: str = Form(default=""),
    platform: str = Form(default="web-hud"),
    model: Optional[str] = Form(default=None),
    authorization: Optional[str] = Header(default=None),
):
    check_token(authorization)
    orch = _require_nova()
    img_bytes = await file.read()
    if not img_bytes:
        raise HTTPException(status_code=400, detail="Empty image frame")

    resolved_model: Optional[str] = None
    if model:
        try:
            resolved_model = resolve_model(requested=model, default_model=orch.brain.model)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    return await orch.execute_vision_pipeline(
        image_bytes=img_bytes,
        mime_type=file.content_type,
        prompt_hint=prompt,
        platform=platform,
        model_override=resolved_model,
    )


# ─── Two-Way Neural Voice Synthesis (Gemini 3.8 TTS) ──────────────────────────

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
        raise HTTPException(status_code=502, detail=str(exc))


# ─── Streaming Agent Command Terminal ─────────────────────────────────────────

@app.post("/api/agent/chat")
async def api_agent_chat(req: ChatRequest, authorization: Optional[str] = Header(default=None)):
    check_token(authorization)
    orch = _require_nova()

    resolved_model: Optional[str] = None
    if req.model:
        try:
            resolved_model = resolve_model(requested=req.model, default_model=orch.brain.model)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    async def event_stream():
        try:
            async for ev in orch.stream_chat_pipeline(
                message=req.message,
                history=req.history,
                model_override=resolved_model,
            ):
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        except Exception as exc:
            yield f"data: {json.dumps({'type': 'error', 'detail': str(exc)})}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


# ─── Neural Episodic Memory Vault & Constellation Graph ───────────────────────

@app.get("/api/memory/search")
async def search_memory(
    q: str = Query(..., min_length=1),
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
    pinned = await orch.memory.toggle_pin(episode_id)
    if pinned is None:
        raise HTTPException(status_code=404, detail="Episode not found")
    return {"id": episode_id, "pinned": pinned}


@app.delete("/api/memory/{episode_id}")
async def delete_memory(episode_id: str, authorization: Optional[str] = Header(default=None)):
    check_token(authorization)
    orch = _require_nova()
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
    status: str = Query(default="all"),
    authorization: Optional[str] = Header(default=None),
):
    check_token(authorization)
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
    updated = await orch.missions.update_status(mission_id, req.status)
    if not updated:
        raise HTTPException(status_code=404, detail="Mission not found")
    await orch.mesh.broadcast({"type": "mission_updated", "mission": updated})
    return updated


@app.delete("/api/missions/{mission_id}")
async def remove_mission(mission_id: str, authorization: Optional[str] = Header(default=None)):
    check_token(authorization)
    orch = _require_nova()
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
    result = await orch.mesh.dispatch_command(
        command=decision.command,
        target_spoke_id=req.target_spoke_id,
        args=req.args,
    )
    return {**result, "status": "dispatched", "requires_confirmation": decision.requires_confirmation}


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


# ─── WebSocket 1: Spoke Audio Channel (v3.0 Compatible + Mesh Registered) ─────

@app.websocket("/ws/audio")
async def ws_audio_channel(
    websocket: WebSocket,
    platform: str = Query(default="windows"),
    name: Optional[str] = Query(default=None),
    token: Optional[str] = Query(default=None),
):
    if not verify_ws_token(query_token=token, authorization=websocket.headers.get("authorization")):
        await websocket.close(code=1008, reason="Unauthorized")
        return

    await websocket.accept()
    orch = _require_nova()
    spoke = await orch.mesh.register(
        websocket=websocket,
        platform=platform,
        name=name or f"{platform.upper()} SPOKE",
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
                pcm_buffer.extend(packet["bytes"])
            elif "text" in packet and packet["text"] is not None:
                msg = json.loads(packet["text"])
                action = msg.get("action")

                if action == "ping":
                    await websocket.send_json({"type": "pong", "ts": msg.get("ts")})
                elif action == "start":
                    pcm_buffer.clear()
                    sample_rate = int(msg.get("sample_rate", 16000))
                    channels = int(msg.get("channels", 1))
                    mime_type = msg.get("mime_type", "audio/pcm")
                    model_override = msg.get("model") or None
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
                        await websocket.send_json({"type": "result", **telemetry.model_dump()})
                    except Exception as exc:
                        pcm_buffer.clear()
                        orch.mesh.touch(spoke.spoke_id, state="idle")
                        await websocket.send_json({"type": "state", "state": "idle"})
                        await websocket.send_json({"type": "error", "detail": str(exc)})
    except WebSocketDisconnect:
        pass
    finally:
        await orch.mesh.unregister(spoke.spoke_id)


# ─── WebSocket 2: HUD Live Telemetry & Event Bus ──────────────────────────────

@app.websocket("/ws/telemetry")
async def ws_telemetry_channel(
    websocket: WebSocket,
    name: str = Query(default="HOLODECK COMMAND"),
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
        name=name,
        role="command-hud",
        capabilities=["audio", "vision", "tts", "constellation", "alerts"],
    )

    async def heartbeat_loop():
        while True:
            snap = orch.telemetry.snapshot(
                active_model=orch.brain.model,
                memory_engine=orch.memory.engine_name,
                spoke_count=len(orch.mesh.list_spokes()),
            )
            await websocket.send_json({"type": "telemetry", "data": snap, "spokes": orch.mesh.list_spokes()})
            await asyncio.sleep(2.0)

    hb_task = asyncio.create_task(heartbeat_loop())
    try:
        while True:
            msg = await websocket.receive_json()
            orch.mesh.touch(spoke.spoke_id)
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


# ─── WebSocket 3: Gemini Live Streaming Transcription Bridge ──────────────────

@app.websocket("/ws/live")
async def ws_live_transcribe(
    websocket: WebSocket,
    token: Optional[str] = Query(default=None),
):
    """Sub-second streaming speech-to-text relay using Gemini 3.5 Transcribe Live (v1beta)."""
    if not verify_ws_token(query_token=token, authorization=websocket.headers.get("authorization")):
        await websocket.close(code=1008, reason="Unauthorized")
        return

    await websocket.accept()
    orch = _require_nova()
    live_model = orch.brain.live_transcribe_model

    try:
        config = genai_types.LiveConnectConfig(
            response_modalities=["TEXT"],
            input_audio_transcription=genai_types.AudioTranscriptionConfig(),
        )
        async with orch.brain.beta_client.aio.live.connect(model=live_model, config=config) as session:
            await websocket.send_json({"type": "live_ready", "model": live_model})

            async def receive_from_gemini():
                while True:
                    async for response in session.receive():
                        sc = getattr(response, "server_content", None)
                        if not sc:
                            continue
                        interim = getattr(sc, "interim_input_transcription", None)
                        if interim and getattr(interim, "text", None):
                            await websocket.send_json({"type": "interim", "text": interim.text})
                        final_t = getattr(sc, "input_transcription", None)
                        if final_t and getattr(final_t, "text", None):
                            await websocket.send_json({"type": "final", "text": final_t.text})
                        if getattr(sc, "model_turn", None):
                            for part in sc.model_turn.parts:
                                if getattr(part, "text", None):
                                    await websocket.send_json({"type": "model_text", "text": part.text})

            recv_task = asyncio.create_task(receive_from_gemini())
            try:
                while True:
                    pkt = await websocket.receive()
                    if "bytes" in pkt and pkt["bytes"] is not None:
                        await session.send_realtime_input(
                            audio=genai_types.Blob(data=pkt["bytes"], mime_type="audio/pcm;rate=16000")
                        )
                    elif "text" in pkt and pkt["text"] is not None:
                        data = json.loads(pkt["text"])
                        if data.get("action") == "end_turn":
                            await session.send_realtime_input(audio_stream_end=True)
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
            await websocket.send_json({"type": "live_error", "detail": str(exc)})


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=os.environ.get("HUB_HOST", "0.0.0.0"),
        port=int(os.environ.get("HUB_PORT", 8000)),
    )
