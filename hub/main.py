import os
import json
import logging
import hmac
import msvcrt
from contextlib import asynccontextmanager
from typing import Any, Literal, Optional
from pathlib import Path
from datetime import datetime, timezone
from uuid import uuid4
import threading

from dotenv import load_dotenv
from fastapi import (
    FastAPI, File, Form, Header, HTTPException, Query, UploadFile, WebSocket, WebSocketDisconnect
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, StreamingResponse
from starlette.websockets import WebSocketDisconnect as StarletteWebSocketDisconnect

from core import (
    EpisodicMemoryStore,
    AdaptiveLearner,
    NeuralAudioBrain,
    NovaOrchestrator,
    SlateStore,
    redact_sensitive_info,
    strip_sensitive_fields,
    strip_credentials_from_payload,
    purge_persisted_data,
)
from pydantic import BaseModel, Field

load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), ".env"))

logger = logging.getLogger(__name__)

nova: Optional[NovaOrchestrator] = None
learning_store: Optional[AdaptiveLearner] = None
slate_store: Optional[SlateStore] = None
state_lock = threading.Lock()
tasks_path = Path(__file__).resolve().parent / "nova_tasks.json"
alerts_path = Path(__file__).resolve().parent / "nova_alerts.json"
actions_path = Path(__file__).resolve().parent / "nova_actions.json"
runtime_dir = Path(__file__).resolve().parent / "runtime"
runtime_dir.mkdir(parents=True, exist_ok=True)
hub_lock_handle = None


def acquire_hub_instance_lock() -> bool:
    global hub_lock_handle
    lock_path = runtime_dir / "hub.lock"
    hub_lock_handle = lock_path.open("a+", encoding="utf-8")
    try:
        hub_lock_handle.seek(0)
        msvcrt.locking(hub_lock_handle.fileno(), msvcrt.LK_NBLCK, 1)
        hub_lock_handle.seek(0)
        hub_lock_handle.truncate()
        hub_lock_handle.write(str(os.getpid()))
        hub_lock_handle.flush()
        return True
    except OSError:
        hub_lock_handle.close()
        hub_lock_handle = None
        return False


class CorrectionRequest(BaseModel):
    wrong: str = Field(min_length=1)
    correct: str = Field(min_length=1)


class FeedbackRequest(BaseModel):
    signal: Literal["useful", "dismissed"]
    alert_id: Optional[str] = None


class TaskRequest(BaseModel):
    title: str = Field(min_length=1)
    notes: Optional[str] = None
    due_at: Optional[str] = None
    priority: Literal["P1_CRITICAL", "P2_ACTION", "P3_ARCHIVE"] = "P2_ACTION"


class SentinelRequest(BaseModel):
    message: str = Field(min_length=1)
    source: str = "sentinel"
    priority: Literal["P1_CRITICAL", "P2_ACTION", "P3_ARCHIVE"] = "P2_ACTION"


class SlateNotesRequest(BaseModel):
    course: str = Field(min_length=1)
    title: str = Field(min_length=1)
    content: str = Field(min_length=1)


class CopilotRequest(BaseModel):
    instruction: str = Field(min_length=1)
    context: Optional[str] = None
    proposed_action: Optional[dict[str, Any]] = None
    requires_approval: bool = False
    approval_id: Optional[str] = None


class ActionRequest(BaseModel):
    action_id: str = Field(min_length=1)


def read_json(path: Path, default: Any) -> Any:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return default


def write_json(path: Path, value: Any) -> None:
    clean = strip_credentials_from_payload(value)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def check_token(authorization: Optional[str] = Header(default=None)) -> None:
    expected = os.environ.get("NOVA_ACCESS_TOKEN", "").strip()
    if not expected:
        return
    if not authorization:
        raise HTTPException(status_code=401, detail="Unauthorized Spoke")
    scheme, _, credential = authorization.partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(credential.strip(), expected):
        raise HTTPException(status_code=401, detail="Unauthorized Spoke")


@asynccontextmanager
async def lifespan(app: FastAPI):
    global nova, learning_store, slate_store
    del app
    try:
        if not acquire_hub_instance_lock():
            raise RuntimeError("Another N.O.V.A. Neural Hub instance is already running")
        learning_store = AdaptiveLearner()
        nova = NovaOrchestrator(
            brain=NeuralAudioBrain(),
            memory=EpisodicMemoryStore(),
            learner=learning_store,
        )
        slate_store = SlateStore()
        yield
    except Exception:
        nova = None
        logger.exception("Failed to initialize N.O.V.A. Neural Hub")
        raise


app = FastAPI(title="N.O.V.A. Agent OS — Neural Hub", version="3.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health() -> dict[str, object]:
    return {
        "status": "online",
        "system": "N.O.V.A. Agent OS",
        "model": os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        "pid": os.getpid(),
    }


@app.post("/api/decode")
async def api_decode(
    file: UploadFile = File(...),
    platform: str = Form(default="mobile"),
    response_format: Literal["json", "text", "sse"] = Query(default="json"),
    authorization: Optional[str] = Header(default=None),
):
    check_token(authorization)
    if nova is None:
        raise HTTPException(status_code=503, detail="Neural Hub initializing")

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Empty audio stream")
    if len(data) > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Audio stream too large")

    if response_format == "sse":
        orchestrator = nova
        async def sse_gen():
            yield f"data: {json.dumps({'type': 'state', 'state': 'thinking'})}\n\n"
            try:
                async for token in orchestrator.brain.stream_plain_decode(data, mime_type=file.content_type):
                    yield f"data: {json.dumps({'type': 'chunk', 'text': token})}\n\n"
                yield f"data: {json.dumps({'type': 'done', 'state': 'happy'})}\n\n"
            except Exception:
                logger.exception("SSE neural decode failed")
                yield f"data: {json.dumps({'type': 'error', 'detail': 'Neural decode failed'})}\n\n"
        return StreamingResponse(sse_gen(), media_type="text/event-stream")

    try:
        result = await nova.execute_audio_pipeline(
            audio_bytes=data, mime_type=file.content_type, platform=platform
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        logger.exception("Neural audio pipeline failed")
        raise HTTPException(status_code=502, detail="Neural decode failed")
    if response_format == "text":
        return PlainTextResponse(content=result.formatted_display)
    return result


@app.websocket("/ws/audio")
async def ws_audio_channel(
    websocket: WebSocket,
    platform: str = Query(default="windows"),
    token: Optional[str] = Query(default=None),
):
    expected = os.environ.get("NOVA_ACCESS_TOKEN", "").strip()
    if expected and token != expected:
        await websocket.close(code=1008, reason="Unauthorized")
        return
    if nova is None:
        await websocket.close(code=1013, reason="Neural Hub initializing")
        return

    await websocket.accept()
    await websocket.send_json({"type": "connected", "state": "idle", "platform": platform})

    pcm_buffer = bytearray()
    sample_rate = 16000
    channels = 1
    mime_type = "audio/pcm"

    try:
        while True:
            packet = await websocket.receive()
            if packet.get("type") == "websocket.disconnect":
                break
            if "bytes" in packet and packet["bytes"] is not None:
                if len(pcm_buffer) + len(packet["bytes"]) > 25 * 1024 * 1024:
                    pcm_buffer.clear()
                    await websocket.send_json({"type": "error", "detail": "Audio stream too large"})
                    continue
                pcm_buffer.extend(packet["bytes"])
            elif "text" in packet and packet["text"] is not None:
                try:
                    raw_message: str = packet["text"]
                    msg: dict[str, Any] = json.loads(raw_message)
                except json.JSONDecodeError:
                    await websocket.send_json({"type": "error", "detail": "Invalid control message"})
                    continue
                if not isinstance(msg, dict):
                    await websocket.send_json({"type": "error", "detail": "Invalid control message"})
                    continue
                action = msg.get("action")

                if action == "start":
                    pcm_buffer.clear()
                    try:
                        sample_rate = int(msg.get("sample_rate", 16000))
                        channels = int(msg.get("channels", 1))
                    except (TypeError, ValueError):
                        await websocket.send_json({"type": "error", "detail": "Invalid audio parameters"})
                        continue
                    if sample_rate < 8000 or sample_rate > 48000 or channels not in (1, 2):
                        await websocket.send_json({"type": "error", "detail": "Unsupported audio parameters"})
                        continue
                    mime_type = msg.get("mime_type", "audio/pcm")
                    await websocket.send_json({"type": "state", "state": "listening"})

                elif action == "stop":
                    if not pcm_buffer:
                        await websocket.send_json({"type": "state", "state": "idle"})
                        await websocket.send_json({"type": "error", "detail": "No audio frames received"})
                        continue

                    await websocket.send_json({"type": "state", "state": "thinking"})
                    try:
                        telemetry = await nova.execute_audio_pipeline(
                            audio_bytes=bytes(pcm_buffer),
                            mime_type=mime_type,
                            platform=platform,
                            sample_rate=sample_rate,
                            channels=channels,
                        )
                        pcm_buffer.clear()
                        await websocket.send_json({"type": "state", "state": telemetry.robot_state})
                        await websocket.send_json({"type": "result", **telemetry.model_dump()})
                    except Exception:
                        pcm_buffer.clear()
                        await websocket.send_json({"type": "state", "state": "idle"})
                        logger.exception("WebSocket neural pipeline failed")
                        await websocket.send_json({"type": "error", "detail": "Neural decode failed"})
                elif action is not None:
                    await websocket.send_json({"type": "error", "detail": "Unknown control action"})
    except (WebSocketDisconnect, StarletteWebSocketDisconnect):
        pass


@app.post("/api/compliance/purge")
async def compliance_purge(authorization: Optional[str] = Header(default=None)) -> dict[str, bool]:
    check_token(authorization)
    if nova is not None:
        await nova.memory.purge()
    if learning_store is not None:
        await learning_store.purge()
    if slate_store is not None:
        await slate_store.purge()
    with state_lock:
        for path in (tasks_path, alerts_path, actions_path):
            write_json(path, [] if path != actions_path else {})
    purge_persisted_data()
    return {"purged": True}


@app.post("/api/learn/correction")
async def learn_correction(payload: CorrectionRequest, authorization: Optional[str] = Header(default=None)) -> dict[str, str]:
    check_token(authorization)
    if learning_store is None:
        raise HTTPException(status_code=503, detail="Learning engine initializing")
    clean = strip_credentials_from_payload(payload.model_dump())
    return await learning_store.correction(str(clean["wrong"]), str(clean["correct"]))


@app.post("/api/learn/feedback")
async def learn_feedback(payload: FeedbackRequest, authorization: Optional[str] = Header(default=None)) -> dict[str, Any]:
    check_token(authorization)
    if learning_store is None:
        raise HTTPException(status_code=503, detail="Learning engine initializing")
    return await learning_store.feedback(payload.signal, payload.alert_id)


@app.get("/api/tasks")
async def get_tasks(authorization: Optional[str] = Header(default=None)) -> dict[str, list[dict[str, Any]]]:
    check_token(authorization)
    tasks = read_json(tasks_path, [])
    return {"tasks": tasks if isinstance(tasks, list) else []}


@app.post("/api/tasks")
async def post_task(payload: TaskRequest, authorization: Optional[str] = Header(default=None)) -> dict[str, Any]:
    check_token(authorization)
    clean = strip_sensitive_fields(payload.model_dump())
    task = {
        "id": str(uuid4()),
        "title": redact_sensitive_info(str(clean["title"])),
        "notes": redact_sensitive_info(str(clean.get("notes") or "")),
        "due_at": clean.get("due_at"),
        "priority": clean["priority"],
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    with state_lock:
        tasks = read_json(tasks_path, [])
        if not isinstance(tasks, list):
            tasks = []
        tasks.append(task)
        write_json(tasks_path, tasks)
    return {"task": task}


@app.post("/api/sentinel/ingest")
async def sentinel_ingest(payload: SentinelRequest, authorization: Optional[str] = Header(default=None)) -> dict[str, Any]:
    check_token(authorization)
    clean = strip_sensitive_fields(payload.model_dump())
    alert = {
        "id": str(uuid4()),
        "message": redact_sensitive_info(str(clean["message"])),
        "source": redact_sensitive_info(str(clean["source"])),
        "priority": clean["priority"],
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    with state_lock:
        alerts = read_json(alerts_path, [])
        if not isinstance(alerts, list):
            alerts = []
        alerts.append(alert)
        write_json(alerts_path, alerts)
    return {"alert": alert}


@app.post("/api/slate/import-ics")
async def import_slate_ics(
    file: UploadFile = File(...),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    check_token(authorization)
    if slate_store is None:
        raise HTTPException(status_code=503, detail="SLATE store initializing")
    content = (await file.read()).decode("utf-8", errors="replace")
    if not content.strip():
        raise HTTPException(status_code=400, detail="Empty ICS file")
    try:
        return await slate_store.import_ics(content)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid ICS calendar") from exc


@app.post("/api/slate/ingest-notes")
async def ingest_slate_notes(payload: SlateNotesRequest, authorization: Optional[str] = Header(default=None)) -> dict[str, Any]:
    check_token(authorization)
    if slate_store is None:
        raise HTTPException(status_code=503, detail="SLATE store initializing")
    clean = strip_sensitive_fields(payload.model_dump())
    return await slate_store.ingest_notes(str(clean["course"]), str(clean["title"]), str(clean["content"]))


@app.get("/api/slate/deadlines")
async def slate_deadlines(authorization: Optional[str] = Header(default=None)) -> dict[str, Any]:
    check_token(authorization)
    if slate_store is None:
        raise HTTPException(status_code=503, detail="SLATE store initializing")
    snapshot = await slate_store.snapshot()
    return {
        "deadlines": snapshot["deadlines"],
        "sync": snapshot["sync"],
    }


@app.post("/api/copilot/assist")
async def copilot_assist(payload: CopilotRequest, authorization: Optional[str] = Header(default=None)) -> dict[str, Any]:
    check_token(authorization)
    if nova is None:
        raise HTTPException(status_code=503, detail="Neural Hub initializing")
    clean = strip_sensitive_fields(payload.model_dump())
    instruction = redact_sensitive_info(str(clean["instruction"]))
    user_context = redact_sensitive_info(str(clean.get("context") or ""))
    memory_hits = await nova.memory.search(instruction, limit=3)
    recalled = "\n".join(str(item.get("content", "")) for item in memory_hits)
    combined_context = "\n".join(part for part in (recalled, user_context) if part)
    answer = await nova.brain.assist_text(instruction, combined_context)
    response: dict[str, Any] = {
        "answer": redact_sensitive_info(answer),
        "memory_hits": len(memory_hits),
    }
    proposed = clean.get("proposed_action")
    if payload.requires_approval and isinstance(proposed, dict):
        action_id = str(uuid4())
        pending = {
            "id": action_id,
            "approval_id": action_id,
            "status": "pending",
            "action": strip_sensitive_fields(proposed),
            "requires_approval": True,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        with state_lock:
            actions = read_json(actions_path, {})
            if not isinstance(actions, dict):
                actions = {}
            actions[action_id] = pending
            write_json(actions_path, actions)
        response["approval_required"] = True
        response["action_id"] = action_id
        response["approval_id"] = action_id
    else:
        response["approval_required"] = False
    return response


@app.post("/api/actions/approve")
async def approve_action(payload: ActionRequest, authorization: Optional[str] = Header(default=None)) -> dict[str, Any]:
    check_token(authorization)
    action_id_value = payload.action_id
    if not action_id_value:
        raise HTTPException(status_code=400, detail="action_id is required")
    with state_lock:
        actions = read_json(actions_path, {})
        if not isinstance(actions, dict) or action_id_value not in actions:
            raise HTTPException(status_code=404, detail="Action not found")
        action = actions[action_id_value]
        if action.get("status") != "pending":
            raise HTTPException(status_code=409, detail="Action is no longer pending")
        action["status"] = "approved"
        action["resolved_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        write_json(actions_path, actions)
    return {"action": strip_sensitive_fields(action)}


@app.post("/api/actions/reject")
async def reject_action(payload: ActionRequest, authorization: Optional[str] = Header(default=None)) -> dict[str, Any]:
    check_token(authorization)
    action_id_value = payload.action_id
    if not action_id_value:
        raise HTTPException(status_code=400, detail="action_id is required")
    with state_lock:
        actions = read_json(actions_path, {})
        if not isinstance(actions, dict) or action_id_value not in actions:
            raise HTTPException(status_code=404, detail="Action not found")
        action = actions[action_id_value]
        if action.get("status") != "pending":
            raise HTTPException(status_code=409, detail="Action is no longer pending")
        action["status"] = "rejected"
        action["resolved_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        write_json(actions_path, actions)
    return {"action": strip_sensitive_fields(action)}


@app.get("/api/actions")
async def list_actions(authorization: Optional[str] = Header(default=None)) -> dict[str, list[dict[str, Any]]]:
    check_token(authorization)
    actions = read_json(actions_path, {})
    if not isinstance(actions, dict):
        return {"actions": []}
    return {"actions": [strip_sensitive_fields(action) for action in actions.values()]}


@app.get("/api/memory/search")
async def search_memory(q: str = Query(..., min_length=1), authorization: Optional[str] = Header(default=None)):
    check_token(authorization)
    if nova is None:
        raise HTTPException(status_code=503, detail="Neural Hub initializing")
    return {"matches": await nova.memory.search(q, limit=5)}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host=os.environ.get("HUB_HOST", "0.0.0.0"), port=int(os.environ.get("HUB_PORT", 8000)))