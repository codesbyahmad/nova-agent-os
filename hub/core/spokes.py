import asyncio
import os
import platform as py_platform
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

from fastapi import WebSocket

try:
    import psutil  # type: ignore
except Exception:
    psutil = None


@dataclass
class ConnectedSpoke:
    spoke_id: str
    platform: str
    name: str
    role: str
    websocket: WebSocket
    connected_at: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    state: str = "idle"
    capabilities: list[str] = field(default_factory=list)

    def to_public(self) -> dict[str, Any]:
        return {
            "spoke_id": self.spoke_id,
            "platform": self.platform,
            "name": self.name,
            "role": self.role,
            "state": self.state,
            "capabilities": self.capabilities,
            "connected_at": int(self.connected_at),
            "last_seen": int(self.last_seen),
            "uptime_sec": int(time.time() - self.connected_at),
        }


class SpokeMeshManager:
    """Manages real-time connected HUD consoles and OS Spokes (Windows/Android/Web) + Event Bus."""

    def __init__(self):
        self._spokes: dict[str, ConnectedSpoke] = {}
        self._lock = asyncio.Lock()

    async def register(
        self,
        websocket: WebSocket,
        platform: str = "web-hud",
        name: Optional[str] = None,
        role: str = "spoke",
        capabilities: Optional[list[str]] = None,
    ) -> ConnectedSpoke:
        spoke_id = f"spk_{platform[:6]}_{uuid.uuid4().hex[:5]}"
        spoke = ConnectedSpoke(
            spoke_id=spoke_id,
            platform=platform,
            name=name or f"{platform.upper()} NODE",
            role=role,
            websocket=websocket,
            capabilities=capabilities or ["audio", "telemetry"],
        )
        async with self._lock:
            self._spokes[spoke_id] = spoke
        await self.broadcast({"type": "mesh_update", "spokes": self.list_spokes()})
        return spoke

    async def unregister(self, spoke_id: str) -> None:
        async with self._lock:
            self._spokes.pop(spoke_id, None)
        await self.broadcast({"type": "mesh_update", "spokes": self.list_spokes()})

    def touch(self, spoke_id: str, state: Optional[str] = None) -> None:
        spoke = self._spokes.get(spoke_id)
        if spoke:
            spoke.last_seen = time.time()
            if state:
                spoke.state = state

    def list_spokes(self) -> list[dict[str, Any]]:
        return [s.to_public() for s in self._spokes.values()]

    async def broadcast(self, payload: dict[str, Any], exclude_id: Optional[str] = None) -> int:
        dead: list[str] = []
        sent = 0
        spokes_snapshot = list(self._spokes.values())
        for spoke in spokes_snapshot:
            if exclude_id and spoke.spoke_id == exclude_id:
                continue
            try:
                await spoke.websocket.send_json(payload)
                sent += 1
            except Exception:
                dead.append(spoke.spoke_id)
        if dead:
            async with self._lock:
                for sid in dead:
                    self._spokes.pop(sid, None)
        return sent

    async def dispatch_command(
        self,
        command: str,
        target_spoke_id: Optional[str] = None,
        args: Optional[dict[str, Any]] = None,
        *,
        confirmed: bool = False,
        require_capability: Optional[str] = "os-commands",
    ) -> dict[str, Any]:
        """Policy-gated command dispatch.

        This is the Hub-side half of the command choke point: it re-evaluates
        the allowlist + confirmation policy itself (never trusting callers) and
        only delivers to spokes that advertise the ``os-commands`` capability.
        """
        from .command_executor import validate_command_args
        from .policy import evaluate_device_command

        decision = evaluate_device_command(
            command if isinstance(command, str) else "", confirmed=(confirmed is True)
        )
        if not decision.allowed:
            return {
                "command": decision.command,
                "delivered_to": [],
                "count": 0,
                "status": "command_not_allowlisted",
                "requires_confirmation": False,
                "reason": decision.reason,
            }
        if decision.command == "none":
            return {
                "command": "none",
                "delivered_to": [],
                "count": 0,
                "status": "noop",
                "requires_confirmation": False,
                "reason": decision.reason,
            }
        if decision.requires_confirmation and not decision.approved:
            return {
                "command": decision.command,
                "delivered_to": [],
                "count": 0,
                "status": "confirmation_required",
                "requires_confirmation": True,
                "reason": decision.reason,
            }
        try:
            clean_args = validate_command_args(args)
        except ValueError:
            return {
                "command": decision.command,
                "delivered_to": [],
                "count": 0,
                "status": "invalid_args",
                "requires_confirmation": decision.requires_confirmation,
                "reason": "invalid_args",
            }

        packet = {
            "type": "spoke_command",
            "command": decision.command,
            "args": clean_args,
            # Spokes only unlock high-impact commands when the Hub explicitly
            # confirmed them (confirmed=True + policy approval).
            "confirmed": bool(decision.requires_confirmation and confirmed is True),
            "timestamp": int(time.time()),
        }
        delivered_to: list[str] = []
        dead: list[str] = []
        for spoke in list(self._spokes.values()):
            if target_spoke_id and spoke.spoke_id != target_spoke_id:
                continue
            if require_capability and require_capability not in spoke.capabilities:
                continue
            try:
                await spoke.websocket.send_json(packet)
                delivered_to.append(spoke.spoke_id)
            except Exception:
                dead.append(spoke.spoke_id)
        if dead:
            async with self._lock:
                for sid in dead:
                    self._spokes.pop(sid, None)
        return {
            "command": decision.command,
            "delivered_to": delivered_to,
            "count": len(delivered_to),
            "status": "dispatched",
            "requires_confirmation": decision.requires_confirmation,
            "reason": decision.reason,
        }


class SystemTelemetryMonitor:
    """Samples live host CPU, RAM, disk, neural throughput, and latency telemetry."""

    def __init__(self):
        self.started_at = time.time()
        self.total_decodes = 0
        self.total_vision_scans = 0
        self.total_tts_calls = 0
        self.total_hazards = 0
        self.recent_latencies: list[int] = []
        self.last_state = "idle"
        self.last_urgency = 0
        if psutil is not None:
            try:
                psutil.cpu_percent(interval=None)
            except Exception:
                pass

    def record_decode(self, latency_ms: int, urgency_score: int, state: str, kind: str = "audio") -> None:
        if kind == "vision":
            self.total_vision_scans += 1
        elif kind == "tts":
            self.total_tts_calls += 1
        else:
            self.total_decodes += 1

        if urgency_score >= 70:
            self.total_hazards += 1
        self.last_urgency = urgency_score
        self.last_state = state
        self.recent_latencies.append(int(latency_ms))
        if len(self.recent_latencies) > 30:
            self.recent_latencies.pop(0)

    def snapshot(self, active_model: str, memory_engine: str, spoke_count: int) -> dict[str, Any]:
        cpu_pct = 0.0
        mem_pct = 0.0
        mem_used_gb = 0.0
        mem_total_gb = 0.0
        disk_pct = 0.0
        proc_mb = 0.0

        if psutil is not None:
            try:
                cpu_pct = round(psutil.cpu_percent(interval=None), 1)
                vm = psutil.virtual_memory()
                mem_pct = round(vm.percent, 1)
                mem_used_gb = round(vm.used / (1024**3), 2)
                mem_total_gb = round(vm.total / (1024**3), 2)
                disk = psutil.disk_usage(os.path.abspath(os.sep))
                disk_pct = round(disk.percent, 1)
                proc = psutil.Process(os.getpid())
                proc_mb = round(proc.memory_info().rss / (1024**2), 1)
            except Exception:
                pass

        avg_latency = int(sum(self.recent_latencies) / len(self.recent_latencies)) if self.recent_latencies else 0
        return {
            "timestamp": int(time.time()),
            "uptime_sec": int(time.time() - self.started_at),
            "host_os": f"{py_platform.system()} {py_platform.release()}",
            "cpu_percent": cpu_pct,
            "ram_percent": mem_pct,
            "ram_used_gb": mem_used_gb,
            "ram_total_gb": mem_total_gb,
            "disk_percent": disk_pct,
            "hub_process_mb": proc_mb,
            "active_model": active_model,
            "memory_engine": memory_engine,
            "connected_spokes": spoke_count,
            "total_decodes": self.total_decodes,
            "total_vision_scans": self.total_vision_scans,
            "total_tts_calls": self.total_tts_calls,
            "total_hazards": self.total_hazards,
            "avg_latency_ms": avg_latency,
            "latency_history": self.recent_latencies[-20:],
            "neural_state": self.last_state,
            "last_urgency": self.last_urgency,
        }
