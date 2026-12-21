"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  DEFAULT_HUB_CANDIDATES,
  HAZARD_KEYWORDS,
  buildAuthHeaders,
  buildWsUrl,
  isHazardTrigger,
  probeHubHealth,
  readStoredHubUrl,
  readStoredToken,
  saveStoredHubUrl,
  saveStoredToken,
  speakWithFallback,
} from "@/lib/hub";
import type {
  CoreState,
  DeckView,
  DecodeResult,
  EventLogEntry,
  HealthResponse,
  MemoryEpisode,
  MissionItem,
  SpokeNode,
  TelemetryData,
  VisionResult,
} from "@/lib/types";
import MissionsDrawer from "./MissionsDrawer";
import NeuralCoreCanvas from "./NeuralCoreCanvas";

const NAV_ITEMS: { id: DeckView; label: string; keyHint: string; icon: string }[] = [
  { id: "acoustic", label: "ACOUSTIC", keyHint: "1", icon: "◈" },
  { id: "vision", label: "VISION", keyHint: "2", icon: "◎" },
  { id: "memory", label: "MEMORY", keyHint: "3", icon: "◇" },
  { id: "agent", label: "AGENT", keyHint: "4", icon: "▸" },
  { id: "mesh", label: "MESH", keyHint: "5", icon: "⊞" },
  { id: "adapt", label: "ADAPT", keyHint: "6", icon: "✦" },
];

const QUICK_REPLIES_DEFAULT = [
  "Ji bilkul, main samajh gaya hoon.",
  "Ek minute ruk jayein, main abhi check karta hoon.",
  "Kya aap thora aahista aur clear bol sakte hain?",
];

interface ChatMsg {
  role: "user" | "assistant";
  text: string;
  meta?: string;
}

export default function CommandDeck() {
  const [activeView, setActiveView] = useState<DeckView>("acoustic");
  const [railCollapsed, setRailCollapsed] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [largeCaptions, setLargeCaptions] = useState(false);
  const [strobeEnabled, setStrobeEnabled] = useState(true);
  const [hazardBanner, setHazardBanner] = useState<string | null>(null);
  const [confirmCmd, setConfirmCmd] = useState<string | null>(null);
  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [tokenInput, setTokenInput] = useState("");
  const [authToken, setAuthToken] = useState("");
  const [hubUrl, setHubUrl] = useState(DEFAULT_HUB_CANDIDATES[0] ?? "http://127.0.0.1:8000");

  const [online, setOnline] = useState(false);
  const [coreState, setCoreState] = useState<CoreState>("idle");
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [telemetry, setTelemetry] = useState<TelemetryData | null>(null);
  const [spokes, setSpokes] = useState<SpokeNode[]>([]);
  const [missions, setMissions] = useState<MissionItem[]>([]);
  const [events, setEvents] = useState<EventLogEntry[]>([]);
  const [toast, setToast] = useState<string | null>(null);
  const [clock, setClock] = useState("--:--:--");

  // Acoustic deck
  const [audioDb, setAudioDb] = useState(-60);
  const [audioLevel, setAudioLevel] = useState(0);
  const [decodeData, setDecodeData] = useState<DecodeResult | null>(null);
  const [ttsText, setTtsText] = useState("");
  const [ttsVoice, setTtsVoice] = useState("Kore");

  // Vision deck
  const [visionPrompt, setVisionPrompt] = useState("");
  const [visionPreview, setVisionPreview] = useState<string | null>(null);
  const [visionData, setVisionData] = useState<VisionResult | null>(null);

  // Memory deck
  const [memoryQuery, setMemoryQuery] = useState("");
  const [episodes, setEpisodes] = useState<MemoryEpisode[]>([]);

  // Agent deck
  const [chatInput, setChatInput] = useState("");
  const [chatBusy, setChatBusy] = useState(false);
  const [chatMsgs, setChatMsgs] = useState<ChatMsg[]>([
    {
      role: "assistant",
      meta: "N.O.V.A. HYPERION // READY",
      text: "Salam! Main N.O.V.A. v5.0 Next.js Command Deck hoon. Audio decode, Vision OCR, Memory Vault, ya missions ke baray mein pooch sakte hain.",
    },
  ]);

  // Adapt deck
  const [corrWrong, setCorrWrong] = useState("");
  const [corrRight, setCorrRight] = useState("");
  const [adaptStatus, setAdaptStatus] = useState("");

  const toastTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const strobeTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const pushToast = useCallback((msg: string) => {
    setToast(msg);
    if (toastTimer.current) clearTimeout(toastTimer.current);
    toastTimer.current = setTimeout(() => setToast(null), 2600);
  }, []);

  const pushEvent = useCallback((msg: string, level: EventLogEntry["level"] = "info") => {
    const ts = new Date().toTimeString().slice(0, 8);
    setEvents((prev) => [
      { id: `${Date.now()}_${Math.random()}`, ts, msg, level },
      ...prev.slice(0, 49),
    ]);
  }, []);

  const triggerHazard = useCallback(
    (summary: string) => {
      if (!strobeEnabled) return;
      setHazardBanner(summary);
      if (strobeTimer.current) clearTimeout(strobeTimer.current);
      strobeTimer.current = setTimeout(() => setHazardBanner(null), 7000);
    },
    [strobeEnabled]
  );

  useEffect(() => {
    document.body.setAttribute("data-state", coreState);
  }, [coreState]);

  useEffect(() => {
    setAuthToken(readStoredToken());
    setHubUrl(readStoredHubUrl());
    const tick = () => setClock(new Date().toTimeString().slice(0, 8));
    tick();
    const id = setInterval(tick, 1000);
    return () => clearInterval(id);
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (e.key === "Escape") {
        setHazardBanner(null);
        setConfirmCmd(null);
        setDrawerOpen(false);
        setAuthModalOpen(false);
      } else {
        const hit = NAV_ITEMS.find((n) => n.keyHint === e.key);
        if (hit) setActiveView(hit.id);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const loadMissions = useCallback(
    async (base: string, tok: string) => {
      try {
        const res = await fetch(`${base}/api/missions?status=all`, {
          headers: buildAuthHeaders(tok),
        });
        if (res.status === 401) {
          setAuthModalOpen(true);
          return;
        }
        if (res.ok) {
          const data = (await res.json()) as { missions?: MissionItem[] };
          setMissions(data.missions ?? []);
        }
      } catch {}
    },
    []
  );

  const loadMemory = useCallback(
    async (base: string, tok: string, q = "") => {
      try {
        const endpoint = q.trim()
          ? `/api/memory/search?q=${encodeURIComponent(q.trim())}&limit=25`
          : `/api/memory/recent?limit=30`;
        const res = await fetch(`${base}${endpoint}`, { headers: buildAuthHeaders(tok) });
        if (res.status === 401) {
          setAuthModalOpen(true);
          return;
        }
        if (res.ok) {
          const data = (await res.json()) as {
            matches?: MemoryEpisode[];
            episodes?: MemoryEpisode[];
          };
          setEpisodes(q.trim() ? data.matches ?? [] : data.episodes ?? []);
        }
      } catch {}
    },
    []
  );

  // Auto-probe Hub (127.0.0.1:8000 -> 127.0.0.1:8050 fallback) + WebSocket telemetry
  useEffect(() => {
    let cancelled = false;
    let ws: WebSocket | null = null;
    let retryTimer: ReturnType<typeof setTimeout> | null = null;

    const connect = async () => {
      const found = await probeHubHealth([hubUrl, ...DEFAULT_HUB_CANDIDATES]);
      if (cancelled) return;
      if (!found) {
        setOnline(false);
        pushEvent("Hub offline (probed 8000 / 8050) — retrying...", "warn");
        retryTimer = setTimeout(connect, 4000);
        return;
      }
      setOnline(true);
      setHealth(found.health);
      if (found.hubUrl !== hubUrl) {
        setHubUrl(found.hubUrl);
        saveStoredHubUrl(found.hubUrl);
      }
      pushEvent(`Connected to ${found.hubUrl} (${found.health.model})`, "ok");
      void loadMissions(found.hubUrl, authToken);
      void loadMemory(found.hubUrl, authToken);

      try {
        const wsUrl = buildWsUrl(found.hubUrl, "/ws/telemetry?name=NEXTJS+COMMAND+DECK", authToken);
        ws = new WebSocket(wsUrl);
        ws.onmessage = (ev) => {
          try {
            const msg = JSON.parse(String(ev.data)) as Record<string, unknown>;
            if (msg.type === "telemetry") {
              setTelemetry(msg.data as TelemetryData);
              setSpokes((msg.spokes as SpokeNode[]) ?? []);
            } else if (msg.type === "mesh_update") {
              setSpokes((msg.spokes as SpokeNode[]) ?? []);
            } else if (msg.type === "decode_broadcast") {
              const payload = msg.payload as DecodeResult;
              setDecodeData(payload);
              setCoreState(payload.robot_state ?? "happy");
              if (isHazardTrigger(payload.urgency_score, payload.sound_events)) {
                triggerHazard(`ALERT [${payload.urgency_score ?? 0}/100]: ${payload.roman_urdu_transcript.slice(0, 110)}`);
              }
              void loadMissions(found.hubUrl, authToken);
            } else if (msg.type === "vision_broadcast") {
              setVisionData(msg.payload as VisionResult);
              void loadMissions(found.hubUrl, authToken);
            } else if (msg.type === "hazard_alert") {
              const tags = ((msg.hazards as string[]) ?? []).join(", ").toUpperCase();
              triggerHazard(`ALERT [${String(msg.urgency_score ?? 0)}/100] ${tags}: ${String(msg.summary ?? "")}`);
              pushEvent(`HAZARD ALERT: ${tags}`, "alert");
            } else if (msg.type === "command_confirmation_request") {
              setConfirmCmd(String(msg.command ?? ""));
              pushEvent(`Policy gate held command: ${String(msg.command ?? "").toUpperCase()}`, "warn");
            } else if (msg.type === "mission_added" || msg.type === "mission_updated") {
              void loadMissions(found.hubUrl, authToken);
            }
          } catch {}
        };
        ws.onclose = (ev) => {
          if (cancelled) return;
          setOnline(false);
          if (ev.code === 1008) {
            setAuthModalOpen(true);
            pushEvent("WebSocket rejected (1008) — NOVA_ACCESS_TOKEN required", "alert");
          } else {
            retryTimer = setTimeout(connect, 3000);
          }
        };
      } catch {
        retryTimer = setTimeout(connect, 3000);
      }
    };

    void connect();
    return () => {
      cancelled = true;
      if (retryTimer) clearTimeout(retryTimer);
      if (ws) ws.close();
    };
  }, [hubUrl, authToken, loadMemory, loadMissions, pushEvent, triggerHazard]);

  const handleAudioUpload = async (file: File) => {
    setCoreState("thinking");
    setAudioLevel(0.65);
    setAudioDb(-14);
    const form = new FormData();
    form.append("file", file, file.name);
    form.append("platform", "nextjs-deck");
    try {
      const res = await fetch(`${hubUrl}/api/decode?response_format=json`, {
        method: "POST",
        headers: buildAuthHeaders(authToken),
        body: form,
      });
      if (res.status === 401) {
        setAuthModalOpen(true);
        return;
      }
      if (!res.ok) throw new Error(await res.text());
      const data = (await res.json()) as DecodeResult;
      setDecodeData(data);
      setCoreState(data.robot_state ?? "happy");
      pushEvent(`Decoded [${data.latency_ms}ms] "${data.roman_urdu_transcript.slice(0, 48)}"`, "ok");
      void loadMissions(hubUrl, authToken);
      void loadMemory(hubUrl, authToken);
    } catch (err) {
      setCoreState("alert");
      pushToast(`Decode error: ${(err as Error).message}`);
      pushEvent(`Decode unavailable: ${(err as Error).message}`, "warn");
    } finally {
      setAudioLevel(0);
      setAudioDb(-60);
    }
  };

  const handleVisionUpload = async (file: File) => {
    setVisionPreview(URL.createObjectURL(file));
    setCoreState("thinking");
    const form = new FormData();
    form.append("file", file, file.name);
    form.append("prompt", visionPrompt.trim());
    form.append("platform", "nextjs-deck");
    try {
      const res = await fetch(`${hubUrl}/api/vision/analyze`, {
        method: "POST",
        headers: buildAuthHeaders(authToken),
        body: form,
      });
      if (res.status === 401) {
        setAuthModalOpen(true);
        return;
      }
      if (!res.ok) throw new Error(await res.text());
      const data = (await res.json()) as VisionResult;
      setVisionData(data);
      setCoreState("happy");
      pushEvent(`Vision scan complete [${data.latency_ms}ms]`, "ok");
    } catch (err) {
      setCoreState("alert");
      pushToast(`Vision scan failed: ${(err as Error).message}`);
    }
  };

  const handleSpeak = async (text: string) => {
    const mode = await speakWithFallback(hubUrl, authToken, text, ttsVoice);
    if (mode === "tts") pushToast(`Spoken via Hub TTS (${ttsVoice})`);
    else if (mode === "webspeech") pushToast("Spoken via local WebSpeech fallback");
    else pushToast("Speech synthesis unavailable");
  };

  const handleSendChat = async (e: React.FormEvent) => {
    e.preventDefault();
    const prompt = chatInput.trim();
    if (!prompt || chatBusy) return;
    setChatInput("");
    setChatBusy(true);
    setCoreState("thinking");
    setChatMsgs((prev) => [
      ...prev,
      { role: "user", text: prompt, meta: "OPERATOR" },
      { role: "assistant", text: "", meta: "N.O.V.A. // STREAMING..." },
    ]);
    try {
      const res = await fetch(`${hubUrl}/api/agent/chat`, {
        method: "POST",
        headers: buildAuthHeaders(authToken, { "Content-Type": "application/json" }),
        body: JSON.stringify({ message: prompt, history: chatMsgs.slice(-6) }),
      });
      if (res.status === 401) {
        setAuthModalOpen(true);
        throw new Error("NOVA_ACCESS_TOKEN required");
      }
      if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = "";
      let acc = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        const parts = buf.split("\n\n");
        buf = parts.pop() ?? "";
        for (const chunk of parts) {
          if (!chunk.startsWith("data:")) continue;
          const ev = JSON.parse(chunk.slice(5).trim()) as { type: string; text?: string; detail?: string; latency_ms?: number };
          if (ev.type === "chunk" && ev.text) {
            acc += ev.text;
            setChatMsgs((prev) => {
              const copy = [...prev];
              copy[copy.length - 1] = { ...copy[copy.length - 1], text: acc };
              return copy;
            });
          } else if (ev.type === "error") {
            acc = `Offline / provider note: ${ev.detail ?? "unavailable"}`;
            setChatMsgs((prev) => {
              const copy = [...prev];
              copy[copy.length - 1] = { ...copy[copy.length - 1], text: acc, meta: "N.O.V.A. // NOTICE" };
              return copy;
            });
          } else if (ev.type === "done") {
            setChatMsgs((prev) => {
              const copy = [...prev];
              copy[copy.length - 1] = {
                ...copy[copy.length - 1],
                meta: `N.O.V.A. · ${ev.latency_ms ?? 0}ms`,
              };
              return copy;
            });
          }
        }
      }
    } catch (err) {
      setChatMsgs((prev) => {
        const copy = [...prev];
        copy[copy.length - 1] = {
          role: "assistant",
          meta: "N.O.V.A. // OFFLINE",
          text: `Unable to reach Hub chat: ${(err as Error).message}`,
        };
        return copy;
      });
    } finally {
      setChatBusy(false);
      setCoreState("idle");
    }
  };

  const dispatchCommand = async (cmd: string, confirmed = false) => {
    try {
      const res = await fetch(`${hubUrl}/api/spokes/dispatch`, {
        method: "POST",
        headers: buildAuthHeaders(authToken, { "Content-Type": "application/json" }),
        body: JSON.stringify({ command: cmd, confirmed }),
      });
      if (res.status === 401) {
        setAuthModalOpen(true);
        return;
      }
      const data = (await res.json()) as { status?: string; requires_confirmation?: boolean; count?: number };
      if (data.status === "confirmation_required" && data.requires_confirmation) {
        setConfirmCmd(cmd);
        return;
      }
      pushToast(`Dispatched ${cmd.toUpperCase()} → ${data.count ?? 0} node(s)`);
      pushEvent(`Command dispatched: ${cmd.toUpperCase()}`, "warn");
    } catch (err) {
      pushToast(`Dispatch failed: ${(err as Error).message}`);
    }
  };

  const handleModelSwitch = async (model: string) => {
    try {
      const res = await fetch(`${hubUrl}/api/config/model`, {
        method: "POST",
        headers: buildAuthHeaders(authToken, { "Content-Type": "application/json" }),
        body: JSON.stringify({ model }),
      });
      if (res.status === 401) {
        setAuthModalOpen(true);
        return;
      }
      if (!res.ok) throw new Error(await res.text());
      setHealth((h) => (h ? { ...h, model } : h));
      pushToast(`Model switched → ${model}`);
    } catch (err) {
      pushToast(`Switch failed: ${(err as Error).message}`);
    }
  };

  const handleAddMission = async (title: string, priority: MissionItem["priority"]) => {
    const res = await fetch(`${hubUrl}/api/missions`, {
      method: "POST",
      headers: buildAuthHeaders(authToken, { "Content-Type": "application/json" }),
      body: JSON.stringify({ title, priority }),
    });
    if (res.ok) void loadMissions(hubUrl, authToken);
  };

  const handleToggleMission = async (m: MissionItem) => {
    await fetch(`${hubUrl}/api/missions/${m.id}`, {
      method: "PATCH",
      headers: buildAuthHeaders(authToken, { "Content-Type": "application/json" }),
      body: JSON.stringify({ status: m.status === "completed" ? "active" : "completed" }),
    });
    void loadMissions(hubUrl, authToken);
  };

  const handleDeleteMission = async (id: string) => {
    await fetch(`${hubUrl}/api/missions/${id}`, {
      method: "DELETE",
      headers: buildAuthHeaders(authToken),
    });
    void loadMissions(hubUrl, authToken);
  };

  const handleSaveCorrection = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!corrWrong.trim() || !corrRight.trim()) return;
    try {
      const res = await fetch(`${hubUrl}/api/learn/correction`, {
        method: "POST",
        headers: buildAuthHeaders(authToken, { "Content-Type": "application/json" }),
        body: JSON.stringify({ wrong: corrWrong.trim(), correct: corrRight.trim() }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      setAdaptStatus(`Learned: ${corrWrong.trim()} → ${corrRight.trim()}`);
      setCorrWrong("");
      setCorrRight("");
    } catch (err) {
      setAdaptStatus(`Unavailable: ${(err as Error).message}`);
    }
  };

  const activeMissionsCount = missions.filter((m) => m.status === "active").length;
  const providerLabel = (
    health?.active_provider ||
    health?.policy?.active_provider ||
    (health?.model?.includes("deepseek") ? "DEEPSEEK" : "GEMINI")
  ).toUpperCase();

  return (
    <div className="relative flex h-dvh w-screen flex-col overflow-hidden bg-[#000000] text-[#FAFAFA]">
      <div className="bg-tactical-grid pointer-events-none fixed inset-0 z-0" aria-hidden="true" />

      {/* Full-screen Crimson Hazard Strobe */}
      {hazardBanner && (
        <div className="hazard-strobe-active fixed inset-0 z-[100] flex items-start justify-center pt-5">
          <div className="flex items-center gap-3 rounded-md border border-[#EF4444] bg-[#0A0A0A] px-5 py-2.5">
            <span className="h-2.5 w-2.5 rounded-full bg-[#EF4444]" />
            <span className="font-display text-xs font-bold tracking-[0.12em] text-[#FAFAFA]">
              {hazardBanner}
            </span>
            <button
              type="button"
              onClick={() => setHazardBanner(null)}
              className="rounded border border-[#EF4444] bg-[#EF4444] px-2.5 py-1 font-mono text-[10px] font-bold text-[#000000] hover:bg-[#DC2626]"
            >
              ACKNOWLEDGE
            </button>
          </div>
        </div>
      )}

      {/* High-Impact Command Confirmation Banner */}
      {confirmCmd && (
        <div className="fixed left-1/2 top-[70px] z-[90] flex -translate-x-1/2 flex-wrap items-center gap-2.5 rounded-md border border-[#FFFFFF] bg-[#0A0A0A] px-4 py-2">
          <span className="font-display text-[11px] tracking-[0.1em] text-[#FAFAFA]">
            POLICY GATE: CONFIRM &quot;{confirmCmd.toUpperCase()}&quot;
          </span>
          <button
            type="button"
            onClick={() => {
              const c = confirmCmd;
              setConfirmCmd(null);
              void dispatchCommand(c, true);
            }}
            className="rounded bg-[#FFFFFF] px-2.5 py-1 font-mono text-[10px] font-bold text-[#000000] hover:bg-[#E5E5E5]"
          >
            CONFIRM &amp; EXECUTE
          </button>
          <button
            type="button"
            onClick={() => setConfirmCmd(null)}
            className="rounded border border-[#262626] bg-[#0A0A0A] px-2.5 py-1 font-mono text-[10px] text-[#FAFAFA] hover:bg-[#141414]"
          >
            CANCEL
          </button>
        </div>
      )}

      {/* Optional NOVA_ACCESS_TOKEN Auth Modal */}
      {authModalOpen && (
        <div className="fixed inset-0 z-[110] flex items-center justify-center bg-black/80 p-4 backdrop-blur-sm">
          <form
            onSubmit={(e) => {
              e.preventDefault();
              saveStoredToken(tokenInput);
              setAuthToken(tokenInput.trim());
              setAuthModalOpen(false);
              pushToast(tokenInput.trim() ? "NOVA_ACCESS_TOKEN saved" : "Token cleared");
            }}
            className="nova-panel w-full max-w-sm rounded-lg p-5"
          >
            <h3 className="font-display text-xs font-bold tracking-[0.14em] text-[#FAFAFA]">
              ACCESS TOKEN // AUTH
            </h3>
            <p className="mt-1.5 text-xs text-[#A1A1AA]">
              Optional Bearer token for protected Hub routes. Leave empty for open loopback dev mode.
            </p>
            <input
              type="password"
              value={tokenInput}
              onChange={(e) => setTokenInput(e.target.value)}
              placeholder="Paste NOVA_ACCESS_TOKEN..."
              className="mt-3 w-full rounded border border-[#262626] bg-[#000000] px-3 py-2 font-mono text-xs text-[#FAFAFA] outline-none focus:border-[#FFFFFF]"
            />
            <div className="mt-4 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setAuthModalOpen(false)}
                className="rounded border border-[#262626] bg-[#0A0A0A] px-3 py-1.5 font-mono text-[11px] text-[#FAFAFA] hover:bg-[#141414]"
              >
                CANCEL
              </button>
              <button
                type="submit"
                className="rounded bg-[#FFFFFF] px-3 py-1.5 font-mono text-[11px] font-bold text-[#000000] hover:bg-[#E5E5E5]"
              >
                SAVE
              </button>
            </div>
          </form>
        </div>
      )}

      {/* TOP ORBITAL BAR — engineered to fit cleanly at 1036px and 1440px */}
      <header className="relative z-20 flex h-[58px] shrink-0 items-center justify-between gap-2 border-b border-[#262626] bg-[#000000] px-3">
        <div className="flex min-w-0 items-center gap-2.5">
          <button
            type="button"
            onClick={() => setRailCollapsed((c) => !c)}
            className="rounded border border-[#262626] bg-[#0A0A0A] px-2 py-1 font-mono text-[11px] text-[#FAFAFA] hover:bg-[#141414]"
            title="Collapse / expand navigation rail"
          >
            {railCollapsed ? "»" : "«"}
          </button>
          <div className="min-w-0">
            <div className="truncate font-display text-sm font-bold tracking-[0.12em] text-[#FAFAFA]">
              N.O.V.A. <span className="text-[10px] font-semibold text-[#A1A1AA]">v5 // NEXT</span>
            </div>
            <div className="hidden truncate text-[9px] tracking-[0.14em] text-[#A1A1AA] sm:block">
              AGENTWATCH COMMAND DECK
            </div>
          </div>
        </div>

        <div className="flex min-w-0 items-center gap-1.5 overflow-x-auto">
          <div className="rounded border border-[#262626] bg-[#0A0A0A] px-2 py-1">
            <div className="text-[8px] tracking-[0.12em] text-[#A1A1AA]">STATE</div>
            <div className="font-display text-[10px] font-bold text-[#FAFAFA]">
              {coreState.toUpperCase()}
            </div>
          </div>

          <div className="hidden rounded border border-[#262626] bg-[#0A0A0A] px-2 py-1 md:block">
            <div className="text-[8px] tracking-[0.12em] text-[#A1A1AA]">HUB</div>
            <select
              value={hubUrl}
              onChange={(e) => {
                setHubUrl(e.target.value);
                saveStoredHubUrl(e.target.value);
              }}
              className="bg-transparent font-mono text-[10px] font-semibold text-[#FAFAFA] outline-none"
            >
              {Array.from(new Set(DEFAULT_HUB_CANDIDATES)).map((u) => (
                <option key={u} value={u} className="bg-[#0A0A0A] text-[#FAFAFA]">
                  {u.replace("http://", "")}
                </option>
              ))}
            </select>
          </div>

          <div className="rounded border border-[#262626] bg-[#0A0A0A] px-2 py-1">
            <div className="text-[8px] tracking-[0.12em] text-[#A1A1AA]">{providerLabel}</div>
            <select
              value={health?.model ?? "gemini-3.5-flash-lite"}
              onChange={(e) => void handleModelSwitch(e.target.value)}
              className="max-w-[140px] bg-transparent font-mono text-[10px] font-semibold text-[#FAFAFA] outline-none"
              aria-label="Active neural model"
            >
              {(health?.models?.length
                ? health.models
                : [
                    { id: "gemini-3.5-flash-lite", label: "FLASH-LITE 3.5" },
                    { id: "deepseek-v4.1-flash-1214", label: "DEEPSEEK 1214" },
                    { id: "gemini-4-hydrogen", label: "GEMINI 4 HYDROGEN" },
                  ]
              ).map((m) => (
                <option key={m.id} value={m.id} className="bg-[#0A0A0A] text-[#FAFAFA]">
                  {m.label}
                </option>
              ))}
            </select>
          </div>

          <div className="hidden rounded border border-[#262626] bg-[#0A0A0A] px-2 py-1 font-mono tabular-nums lg:block">
            <div className="text-[8px] tracking-[0.12em] text-[#A1A1AA]">LATENCY</div>
            <div className="text-[11px] font-semibold text-[#FAFAFA]">
              {telemetry?.avg_latency_ms ? `${telemetry.avg_latency_ms} ms` : "-- ms"}
            </div>
          </div>

          <div className="hidden rounded border border-[#262626] bg-[#0A0A0A] px-2 py-1 font-mono tabular-nums sm:block">
            <div className="text-[8px] tracking-[0.12em] text-[#A1A1AA]">CPU / RAM</div>
            <div className="text-[11px] font-semibold text-[#FAFAFA]">
              {telemetry ? `${telemetry.cpu_percent}% / ${telemetry.ram_percent}%` : "--% / --%"}
            </div>
          </div>
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          <button
            type="button"
            onClick={() => setLargeCaptions((v) => !v)}
            className={`rounded border px-2 py-1 font-mono text-[10px] font-semibold ${
              largeCaptions
                ? "border-[#FFFFFF] bg-[#FFFFFF] text-[#000000] hover:bg-[#E5E5E5]"
                : "border-[#262626] bg-[#0A0A0A] text-[#FAFAFA] hover:bg-[#141414]"
            }`}
            title="Toggle Large Accessibility Captions"
          >
            Aa+
          </button>
          <button
            type="button"
            onClick={() => setStrobeEnabled((v) => !v)}
            className={`hidden rounded border px-2 py-1 font-mono text-[10px] font-semibold sm:inline-block ${
              strobeEnabled
                ? "border-[#FFFFFF] bg-[#FFFFFF] text-[#000000] hover:bg-[#E5E5E5]"
                : "border-[#262626] bg-[#0A0A0A] text-[#FAFAFA] hover:bg-[#141414]"
            }`}
          >
            STROBE
          </button>
          <button
            type="button"
            onClick={() => {
              setTokenInput(authToken);
              setAuthModalOpen(true);
            }}
            className={`rounded border px-2 py-1 font-mono text-[10px] font-semibold ${
              authToken
                ? "border-[#FFFFFF] bg-[#FFFFFF] text-[#000000] hover:bg-[#E5E5E5]"
                : "border-[#262626] bg-[#0A0A0A] text-[#FAFAFA] hover:bg-[#141414]"
            }`}
          >
            {authToken ? "AUTH ON" : "AUTH"}
          </button>
          <button
            type="button"
            onClick={() => setDrawerOpen(true)}
            className="rounded border border-[#262626] bg-[#0A0A0A] px-2.5 py-1 font-mono text-[10px] font-bold text-[#FAFAFA] hover:bg-[#141414] tabular-nums"
          >
            MISSIONS ({activeMissionsCount})
          </button>
          <span
            className={`flex items-center gap-1.5 rounded border px-2 py-1 font-mono text-[10px] font-bold ${
              online
                ? "border-[#525252] bg-[#0A0A0A] text-[#FAFAFA]"
                : "border-[#262626] bg-[#0A0A0A] text-[#A1A1AA]"
            }`}
          >
            <span
              className={`h-1.5 w-1.5 rounded-full ${
                online ? "bg-[#FFFFFF]" : "bg-[#525252]"
              }`}
            />
            <span className="hidden md:inline">{online ? "ONLINE" : "OFFLINE"}</span>
          </span>
        </div>
      </header>

      {/* MAIN WORKSPACE: Collapsible Left Rail + Fluid Center Stage */}
      <div className="relative z-10 flex min-h-0 flex-1 overflow-hidden">
        <nav
          aria-label="N.O.V.A. Modules"
          className={`flex shrink-0 flex-col items-center gap-1.5 border-r border-[#262626] bg-[#000000] py-3 transition-all duration-200 ${
            railCollapsed ? "w-[54px] px-1" : "w-[82px] px-2"
          }`}
        >
          {NAV_ITEMS.map((item) => {
            const active = activeView === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setActiveView(item.id)}
                title={`${item.label} [${item.keyHint}]`}
                className={`relative flex w-full flex-col items-center gap-1 rounded-md border py-2.5 transition ${
                  active
                    ? "border-[#FFFFFF] bg-[#FFFFFF] text-[#000000]"
                    : "border-transparent bg-transparent text-[#A1A1AA] hover:bg-[#141414] hover:text-[#FAFAFA]"
                }`}
              >
                <span className="text-base leading-none">{item.icon}</span>
                {!railCollapsed && (
                  <span className="text-[9px] font-bold tracking-[0.08em]">{item.label}</span>
                )}
              </button>
            );
          })}
          <div className="flex-1" />
          <div className="font-mono text-[9px] text-[#A1A1AA] tabular-nums">{clock}</div>
        </nav>

        <main className="nova-scroll min-h-0 min-w-0 flex-1 overflow-y-auto bg-[#000000] p-3">
          {/* 1. ACOUSTIC DECK */}
          {activeView === "acoustic" && (
            <div className="grid h-full min-h-0 gap-3 lg:grid-cols-[330px_1fr]">
              <section className="nova-panel flex flex-col gap-3 rounded-lg p-3.5">
                <div className="flex items-center justify-between border-b border-[#262626] pb-2">
                  <span className="font-display text-[11px] font-bold tracking-[0.14em] text-[#FAFAFA]">
                    QUANTUM ACOUSTIC CORE
                  </span>
                  <span className="font-mono text-[11px] text-[#A1A1AA] tabular-nums">{audioDb} dB</span>
                </div>
                <div className="relative flex flex-col items-center justify-center rounded-md bg-[#000000] py-2">
                  <NeuralCoreCanvas state={coreState} audioLevel={audioLevel} />
                  <div className="pointer-events-none absolute text-center">
                    <div className="font-display text-sm font-extrabold tracking-[0.16em] text-[#FAFAFA]">
                      {coreState.toUpperCase()}
                    </div>
                    <div className="font-mono text-[9px] text-[#A1A1AA]">
                      {online ? "HUB LINK READY" : "OFFLINE / LOCAL READY"}
                    </div>
                  </div>
                </div>
                <label className="cursor-pointer rounded-md bg-[#FFFFFF] px-3 py-2.5 text-center font-display text-[11px] font-bold tracking-[0.1em] text-[#000000] hover:bg-[#E5E5E5]">
                  DECODE AUDIO FILE
                  <input
                    type="file"
                    accept="audio/*,.ogg,.m4a,.wav,.mp3,.webm"
                    className="hidden"
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      if (f) void handleAudioUpload(f);
                      e.target.value = "";
                    }}
                  />
                </label>
                <div>
                  <div className="mb-1 flex justify-between font-mono text-[10px] tabular-nums">
                    <span className="text-[#A1A1AA]">URGENCY INDEX</span>
                    <span className="text-[#FAFAFA]">{decodeData?.urgency_score ?? 0} / 100</span>
                  </div>
                  <div className="h-2 overflow-hidden rounded-full bg-[#141414]">
                    <div
                      className={`h-full rounded-full transition-all ${
                        (decodeData?.urgency_score ?? 0) >= 75 ? "bg-[#EF4444]" : "bg-[#FFFFFF]"
                      }`}
                      style={{ width: `${Math.min(100, decodeData?.urgency_score ?? 0)}%` }}
                    />
                  </div>
                </div>
                <div>
                  <div className="mb-1.5 font-display text-[9px] tracking-[0.14em] text-[#A1A1AA]">
                    ENVIRONMENTAL ACOUSTIC RADAR
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {(decodeData?.sound_events?.length ? decodeData.sound_events : ["STANDBY"]).map((ev) => {
                      const isHaz = HAZARD_KEYWORDS.has(ev.toLowerCase().replace(/\s+/g, "_"));
                      return (
                        <span
                          key={ev}
                          className={`rounded border px-2 py-0.5 font-mono text-[10px] ${
                            isHaz
                              ? "border-[#EF4444] bg-[#EF4444]/15 text-[#FCA5A5]"
                              : "border-[#262626] bg-[#141414] text-[#FAFAFA]"
                          }`}
                        >
                          {ev.toUpperCase()}
                        </span>
                      );
                    })}
                  </div>
                </div>
              </section>

              <section className="nova-panel flex min-h-0 flex-col gap-3 rounded-lg p-3.5">
                <div className="flex items-center justify-between border-b border-[#262626] pb-2">
                  <span className="font-display text-[11px] font-bold tracking-[0.14em] text-[#FAFAFA]">
                    ROMAN URDU TELEPROMPTER
                  </span>
                  <span className="rounded-full border border-[#262626] bg-[#141414] px-2.5 py-0.5 font-mono text-[10px] text-[#FAFAFA] tabular-nums">
                    LATIN ONLY · {decodeData ? `${decodeData.latency_ms}ms` : "--"}
                  </span>
                </div>

                <div
                  className={`nova-scroll min-h-[120px] flex-1 overflow-y-auto rounded-md border border-[#262626] bg-[#000000] p-4 font-semibold leading-relaxed text-[#FAFAFA] ${
                    largeCaptions ? "text-2xl" : "text-lg"
                  }`}
                >
                  {decodeData?.roman_urdu_transcript ? (
                    decodeData.roman_urdu_transcript
                  ) : (
                    <span className="text-sm font-normal text-[#A1A1AA]">
                      Upload any Urdu/English audio clip to decode into Latin-script Roman Urdu, English translation, Aasan Khulasa bullets, acoustic hazard alerts, and one-tap spoken replies.
                    </span>
                  )}
                </div>

                {decodeData?.english_translation && (
                  <div className="rounded-r border-l-2 border-[#FFFFFF] bg-[#141414] px-3 py-2 text-sm text-[#FAFAFA]">
                    <div className="font-display text-[9px] tracking-[0.14em] text-[#A1A1AA]">
                      ENGLISH MIRROR
                    </div>
                    {decodeData.english_translation}
                  </div>
                )}

                <div className="grid gap-2.5 sm:grid-cols-2">
                  <div className="rounded-md border border-[#262626] bg-[#000000] p-3">
                    <div className="mb-1.5 font-display text-[9px] tracking-[0.14em] text-[#A1A1AA]">
                      AASAN KHULASA
                    </div>
                    <ul className={`space-y-1 text-[#FAFAFA] ${largeCaptions ? "text-base" : "text-sm"}`}>
                      {(decodeData?.aasan_khulasa?.length
                        ? decodeData.aasan_khulasa
                        : ["Decoded action bullets appear here."]
                      ).map((b, i) => (
                        <li key={i}>▸ {b}</li>
                      ))}
                    </ul>
                  </div>
                  <div className="rounded-md border border-[#262626] bg-[#000000] p-3">
                    <div className="mb-1.5 font-display text-[9px] tracking-[0.14em] text-[#A1A1AA]">
                      EXTRACTED ENTITIES
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {(decodeData?.entities?.length ? decodeData.entities : []).map((ent, i) => (
                        <span
                          key={i}
                          className="rounded border border-[#262626] bg-[#141414] px-2 py-0.5 font-mono text-[10px] text-[#FAFAFA]"
                        >
                          {ent.category.toUpperCase()}: {ent.value}
                        </span>
                      ))}
                      {!decodeData?.entities?.length && (
                        <span className="font-mono text-[10px] text-[#A1A1AA]">NO ENTITIES YET</span>
                      )}
                    </div>
                  </div>
                </div>

                <div className="rounded-md border border-[#262626] bg-[#000000] p-3">
                  <div className="mb-2 flex items-center justify-between">
                    <span className="font-display text-[9px] tracking-[0.14em] text-[#A1A1AA]">
                      ONE-TAP TTS / WEBSPEECH FALLBACK
                    </span>
                    <select
                      value={ttsVoice}
                      onChange={(e) => setTtsVoice(e.target.value)}
                      className="rounded border border-[#262626] bg-[#0A0A0A] px-2 py-0.5 font-mono text-[10px] text-[#FAFAFA]"
                    >
                      {["Kore", "Puck", "Fenrir", "Aoede", "Charon", "Zephyr"].map((v) => (
                        <option key={v} value={v}>
                          {v}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="mb-2 flex flex-wrap gap-1.5">
                    {(decodeData?.suggested_replies?.length
                      ? decodeData.suggested_replies
                      : QUICK_REPLIES_DEFAULT
                    ).map((r) => (
                      <button
                        key={r}
                        type="button"
                        onClick={() => void handleSpeak(r)}
                        className="rounded-full border border-[#262626] bg-[#0A0A0A] px-3 py-1 text-xs font-semibold text-[#FAFAFA] hover:border-[#FFFFFF] hover:bg-[#141414]"
                      >
                        {r}
                      </button>
                    ))}
                  </div>
                  <form
                    onSubmit={(e) => {
                      e.preventDefault();
                      if (!ttsText.trim()) return;
                      void handleSpeak(ttsText);
                      setTtsText("");
                    }}
                    className="flex gap-2"
                  >
                    <input
                      value={ttsText}
                      onChange={(e) => setTtsText(e.target.value)}
                      placeholder="Type Roman Urdu or English to speak aloud..."
                      className="min-w-0 flex-1 rounded border border-[#262626] bg-[#0A0A0A] px-3 py-1.5 text-sm text-[#FAFAFA] placeholder-[#737373] outline-none focus:border-[#FFFFFF]"
                    />
                    <button
                      type="submit"
                      className="rounded bg-[#FFFFFF] px-3 py-1.5 font-display text-[10px] font-bold tracking-[0.1em] text-[#000000] hover:bg-[#E5E5E5]"
                    >
                      SPEAK
                    </button>
                  </form>
                </div>
              </section>
            </div>
          )}

          {/* 2. VISION DECK */}
          {activeView === "vision" && (
            <div className="grid gap-3 lg:grid-cols-2">
              <section className="nova-panel rounded-lg p-3.5">
                <div className="mb-3 flex items-center justify-between border-b border-[#262626] pb-2">
                  <span className="font-display text-[11px] font-bold tracking-[0.14em] text-[#FAFAFA]">
                    OPTICAL VISION CORTEX
                  </span>
                  <label className="cursor-pointer rounded bg-[#FFFFFF] px-3 py-1 font-mono text-[10px] font-bold text-[#000000] hover:bg-[#E5E5E5]">
                    UPLOAD IMAGE
                    <input
                      type="file"
                      accept="image/*"
                      className="hidden"
                      onChange={(e) => {
                        const f = e.target.files?.[0];
                        if (f) void handleVisionUpload(f);
                        e.target.value = "";
                      }}
                    />
                  </label>
                </div>
                <div className="flex h-[280px] items-center justify-center overflow-hidden rounded border border-[#262626] bg-[#000000]">
                  {visionPreview ? (
                    // eslint-disable-next-line @next/next/no-img-element
                    <img src={visionPreview} alt="Scan target" className="h-full w-full object-contain" />
                  ) : (
                    <span className="font-mono text-xs text-[#A1A1AA]">
                      UPLOAD PHOTO, BILL, SIGN, OR SCREENSHOT
                    </span>
                  )}
                </div>
                <input
                  value={visionPrompt}
                  onChange={(e) => setVisionPrompt(e.target.value)}
                  placeholder="Optional directive (e.g., 'Is bill ki total amount aur due date parho')"
                  className="mt-3 w-full rounded border border-[#262626] bg-[#000000] px-3 py-2 text-sm text-[#FAFAFA] placeholder-[#737373] outline-none focus:border-[#FFFFFF]"
                />
              </section>

              <section className="nova-panel flex flex-col gap-3 rounded-lg p-3.5">
                <div className="flex items-center justify-between border-b border-[#262626] pb-2">
                  <span className="font-display text-[11px] font-bold tracking-[0.14em] text-[#FAFAFA]">
                    OCR &amp; HAZARD READOUT
                  </span>
                  <span className="font-mono text-[10px] text-[#A1A1AA] tabular-nums">
                    {visionData ? `${visionData.latency_ms} ms` : "-- ms"}
                  </span>
                </div>
                <div className="rounded border border-[#262626] bg-[#000000] p-3 text-sm text-[#FAFAFA]">
                  {visionData?.roman_urdu_summary ?? "No visual frame scanned yet."}
                </div>
                <pre className="nova-scroll max-h-36 overflow-y-auto whitespace-pre-wrap rounded border border-[#262626] bg-[#000000] p-3 font-mono text-xs text-[#FAFAFA]">
                  {visionData?.extracted_text || "No OCR text extracted."}
                </pre>
                <div className="flex flex-wrap gap-1.5">
                  {(visionData?.hazards ?? []).map((h) => (
                    <span key={h} className="rounded border border-[#EF4444] bg-[#EF4444]/15 px-2 py-0.5 font-mono text-[10px] text-[#FCA5A5]">
                      HAZARD: {h}
                    </span>
                  ))}
                  {(visionData?.detected_objects ?? []).map((o) => (
                    <span key={o} className="rounded border border-[#262626] bg-[#141414] px-2 py-0.5 font-mono text-[10px] text-[#FAFAFA]">
                      {o}
                    </span>
                  ))}
                </div>
              </section>
            </div>
          )}

          {/* 3. MEMORY DECK */}
          {activeView === "memory" && (
            <section className="nova-panel flex h-full min-h-0 flex-col gap-3 rounded-lg p-3.5">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#262626] pb-2">
                <span className="font-display text-[11px] font-bold tracking-[0.14em] text-[#FAFAFA]">
                  EPISODIC MEMORY VAULT ({episodes.length})
                </span>
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    void loadMemory(hubUrl, authToken, memoryQuery);
                  }}
                  className="flex gap-1.5"
                >
                  <input
                    value={memoryQuery}
                    onChange={(e) => setMemoryQuery(e.target.value)}
                    placeholder="Search Roman Urdu & English..."
                    className="rounded border border-[#262626] bg-[#000000] px-2.5 py-1 text-xs text-[#FAFAFA] placeholder-[#737373] outline-none focus:border-[#FFFFFF]"
                  />
                  <button
                    type="submit"
                    className="rounded bg-[#FFFFFF] px-2.5 py-1 font-mono text-[10px] font-bold text-[#000000] hover:bg-[#E5E5E5]"
                  >
                    SEARCH
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setMemoryQuery("");
                      void loadMemory(hubUrl, authToken, "");
                    }}
                    className="rounded border border-[#262626] bg-[#0A0A0A] px-2 py-1 font-mono text-[10px] text-[#FAFAFA] hover:bg-[#141414]"
                  >
                    ALL
                  </button>
                </form>
              </div>
              <div className="nova-scroll grid flex-1 gap-2.5 overflow-y-auto sm:grid-cols-2">
                {episodes.length === 0 ? (
                  <p className="text-sm text-[#A1A1AA]">
                    {online ? "No matching memories found." : "Connect Hub to inspect the SQLite Neural Vault."}
                  </p>
                ) : (
                  episodes.map((ep) => (
                    <div
                      key={ep.id}
                      className={`rounded-md border border-[#262626] bg-[#000000] p-3 ${
                        ep.pinned ? "border-l-2 border-l-[#FFFFFF]" : ""
                      }`}
                    >
                      <div className="mb-1 flex justify-between font-mono text-[9px] text-[#A1A1AA] tabular-nums">
                        <span>{(ep.source_type ?? "audio").toUpperCase()} · URG {ep.urgency_score ?? 0}</span>
                        <span>{ep.metadata?.platform ?? ""}</span>
                      </div>
                      <div className="text-sm font-semibold text-[#FAFAFA]">
                        {ep.transcript ?? ep.content}
                      </div>
                      {ep.english_translation && (
                        <div className="mt-1 text-xs text-[#A1A1AA]">{ep.english_translation}</div>
                      )}
                      <div className="mt-2 flex gap-1.5">
                        <button
                          type="button"
                          onClick={() => void handleSpeak(ep.transcript ?? ep.summary ?? "")}
                          className="rounded bg-[#FFFFFF] px-2 py-0.5 font-mono text-[10px] font-bold text-[#000000] hover:bg-[#E5E5E5]"
                        >
                          SPEAK
                        </button>
                        <button
                          type="button"
                          onClick={async () => {
                            await fetch(`${hubUrl}/api/memory/${ep.id}/pin`, {
                              method: "POST",
                              headers: buildAuthHeaders(authToken),
                            });
                            void loadMemory(hubUrl, authToken, memoryQuery);
                          }}
                          className="rounded border border-[#262626] bg-[#0A0A0A] px-2 py-0.5 font-mono text-[10px] text-[#FAFAFA] hover:bg-[#141414]"
                        >
                          {ep.pinned ? "UNPIN" : "PIN"}
                        </button>
                      </div>
                    </div>
                  ))
                )}
              </div>
            </section>
          )}

          {/* 4. AGENT DECK */}
          {activeView === "agent" && (
            <section className="nova-panel flex h-full min-h-0 flex-col gap-3 rounded-lg p-3.5">
              <div className="flex items-center justify-between border-b border-[#262626] pb-2">
                <span className="font-display text-[11px] font-bold tracking-[0.14em] text-[#FAFAFA]">
                  AUTONOMOUS AGENT TERMINAL
                </span>
                <span className="font-mono text-[10px] text-[#A1A1AA]">
                  {providerLabel} · SSE
                </span>
              </div>
              <div className="nova-scroll flex flex-1 flex-col gap-2.5 overflow-y-auto pr-1">
                {chatMsgs.map((m, i) => (
                  <div
                    key={i}
                    className={`flex max-w-[82%] flex-col ${
                      m.role === "user" ? "self-end items-end" : "self-start"
                    }`}
                  >
                    <span className="mb-1 font-mono text-[9px] text-[#A1A1AA]">{m.meta}</span>
                    <div
                      className={`whitespace-pre-wrap rounded-lg border px-3.5 py-2 text-sm leading-relaxed ${
                        m.role === "user"
                          ? "border-[#FFFFFF] bg-[#FFFFFF] text-[#000000]"
                          : "border-[#262626] bg-[#141414] text-[#FAFAFA]"
                      }`}
                    >
                      {m.text || "..."}
                    </div>
                  </div>
                ))}
              </div>
              <form onSubmit={handleSendChat} className="flex items-center gap-2">
                <span className="font-mono text-sm font-bold text-[#FAFAFA]">&gt;_</span>
                <input
                  value={chatInput}
                  onChange={(e) => setChatInput(e.target.value)}
                  placeholder="Enter command or query for N.O.V.A...."
                  className="min-w-0 flex-1 rounded border border-[#262626] bg-[#000000] px-3 py-2 text-sm text-[#FAFAFA] placeholder-[#737373] outline-none focus:border-[#FFFFFF]"
                />
                <button
                  type="submit"
                  disabled={chatBusy}
                  className="rounded bg-[#FFFFFF] px-4 py-2 font-display text-[10px] font-bold tracking-[0.12em] text-[#000000] hover:bg-[#E5E5E5] disabled:opacity-40"
                >
                  TRANSMIT
                </button>
              </form>
            </section>
          )}

          {/* 5. MESH DECK */}
          {activeView === "mesh" && (
            <div className="grid gap-3 lg:grid-cols-2">
              <section className="nova-panel rounded-lg p-3.5">
                <div className="mb-3 flex items-center justify-between border-b border-[#262626] pb-2">
                  <span className="font-display text-[11px] font-bold tracking-[0.14em] text-[#FAFAFA]">
                    SPOKE MESH ({spokes.length})
                  </span>
                </div>
                <div className="space-y-2">
                  {spokes.length === 0 ? (
                    <p className="text-xs text-[#A1A1AA]">No connected spokes yet.</p>
                  ) : (
                    spokes.map((s) => (
                      <div
                        key={s.spoke_id}
                        className="flex items-center justify-between rounded border border-[#262626] bg-[#000000] p-2.5"
                      >
                        <div>
                          <div className="font-display text-[11px] text-[#FAFAFA]">{s.name}</div>
                          <div className="font-mono text-[10px] text-[#A1A1AA]">{s.spoke_id}</div>
                        </div>
                        <span className="rounded-full border border-[#525252] bg-[#141414] px-2 py-0.5 font-mono text-[10px] text-[#FAFAFA]">
                          {(s.state ?? "online").toUpperCase()}
                        </span>
                      </div>
                    ))
                  )}
                </div>
                <div className="mt-4 border-t border-[#262626] pt-3">
                  <div className="mb-2 font-display text-[9px] tracking-[0.14em] text-[#A1A1AA]">
                    REMOTE OS DISPATCH (GATED)
                  </div>
                  <div className="grid grid-cols-3 gap-2">
                    {[
                      ["volume_up", "VOL +"],
                      ["volume_down", "VOL -"],
                      ["mute", "MUTE"],
                      ["play_pause", "PLAY"],
                      ["go_home", "HOME"],
                      ["flash_alert", "STROBE"],
                    ].map(([cmd, label]) => (
                      <button
                        key={cmd}
                        type="button"
                        onClick={() => void dispatchCommand(cmd, false)}
                        className="rounded border border-[#262626] bg-[#0A0A0A] py-2 font-mono text-[10px] font-semibold text-[#FAFAFA] hover:border-[#FFFFFF] hover:bg-[#141414]"
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                </div>
              </section>

              <section className="nova-panel rounded-lg p-3.5">
                <div className="mb-3 flex items-center justify-between border-b border-[#262626] pb-2">
                  <span className="font-display text-[11px] font-bold tracking-[0.14em] text-[#FAFAFA]">
                    HOST TELEMETRY
                  </span>
                  <span className="font-mono text-[10px] text-[#A1A1AA]">
                    {telemetry?.host_os ?? "HUB"}
                  </span>
                </div>
                <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3">
                  {[
                    ["HOST CPU", telemetry ? `${telemetry.cpu_percent}%` : "--%"],
                    ["SYSTEM RAM", telemetry ? `${telemetry.ram_percent}%` : "--%"],
                    ["DECODES", telemetry?.total_decodes ?? 0],
                    ["VISION", telemetry?.total_vision_scans ?? 0],
                    ["AVG LATENCY", telemetry?.avg_latency_ms ? `${telemetry.avg_latency_ms} ms` : "--"],
                    ["SPOKES", telemetry?.connected_spokes ?? 0],
                  ].map(([k, v]) => (
                    <div key={String(k)} className="rounded border border-[#262626] bg-[#000000] p-3">
                      <div className="font-display text-[9px] tracking-[0.12em] text-[#A1A1AA]">
                        {k}
                      </div>
                      <div className="mt-1 font-mono text-xl font-bold text-[#FAFAFA] tabular-nums">
                        {v}
                      </div>
                    </div>
                  ))}
                </div>
              </section>
            </div>
          )}

          {/* 6. ADAPT DECK */}
          {activeView === "adapt" && (
            <div className="grid gap-3 lg:grid-cols-2">
              <section className="nova-panel rounded-lg p-3.5">
                <div className="mb-3 border-b border-[#262626] pb-2 font-display text-[11px] font-bold tracking-[0.14em] text-[#FAFAFA]">
                  ADAPTIVE LEXICON CORRECTION
                </div>
                <form onSubmit={handleSaveCorrection} className="space-y-2.5">
                  <input
                    value={corrWrong}
                    onChange={(e) => setCorrWrong(e.target.value)}
                    placeholder="Heard / incorrect term"
                    className="w-full rounded border border-[#262626] bg-[#000000] px-3 py-2 text-sm text-[#FAFAFA] placeholder-[#737373] outline-none focus:border-[#FFFFFF]"
                  />
                  <input
                    value={corrRight}
                    onChange={(e) => setCorrRight(e.target.value)}
                    placeholder="Preferred Roman Urdu / English term"
                    className="w-full rounded border border-[#262626] bg-[#000000] px-3 py-2 text-sm text-[#FAFAFA] placeholder-[#737373] outline-none focus:border-[#FFFFFF]"
                  />
                  <button
                    type="submit"
                    className="rounded bg-[#FFFFFF] px-4 py-2 font-display text-[10px] font-bold tracking-[0.1em] text-[#000000] hover:bg-[#E5E5E5]"
                  >
                    SAVE CORRECTION
                  </button>
                  {adaptStatus && <div className="font-mono text-xs text-[#FAFAFA]">{adaptStatus}</div>}
                </form>
              </section>

              <section className="nova-panel rounded-lg p-3.5">
                <div className="mb-3 border-b border-[#262626] pb-2 font-display text-[11px] font-bold tracking-[0.14em] text-[#FAFAFA]">
                  PROVIDER &amp; POLICY STATUS
                </div>
                <dl className="space-y-2 font-mono text-xs">
                  <div className="flex justify-between">
                    <dt className="text-[#A1A1AA]">HUB ENDPOINT</dt>
                    <dd className="text-[#FAFAFA]">{hubUrl}</dd>
                  </div>
                  <div className="flex justify-between">
                    <dt className="text-[#A1A1AA]">ACTIVE PROVIDER</dt>
                    <dd className="text-[#FAFAFA]">{providerLabel}</dd>
                  </div>
                  <div className="flex justify-between">
                    <dt className="text-[#A1A1AA]">ACTIVE MODEL</dt>
                    <dd className="text-[#FAFAFA]">{health?.model ?? "offline"}</dd>
                  </div>
                  <div className="flex justify-between">
                    <dt className="text-[#A1A1AA]">AUTH REQUIRED</dt>
                    <dd className="text-[#FAFAFA]">
                      {health?.policy?.auth_enabled ? "YES (BEARER/WS)" : "OPEN LOOPBACK"}
                    </dd>
                  </div>
                  <div className="flex justify-between">
                    <dt className="text-[#A1A1AA]">MEMORY ENGINE</dt>
                    <dd className="text-[#FAFAFA]">{health?.memory_engine ?? "sqlite-hybrid-vector"}</dd>
                  </div>
                </dl>
              </section>
            </div>
          )}
        </main>
      </div>

      {/* Slide-Over Tactical Missions Drawer */}
      <MissionsDrawer
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        missions={missions}
        events={events}
        onAddMission={handleAddMission}
        onToggleMission={handleToggleMission}
        onDeleteMission={handleDeleteMission}
      />

      {toast && (
        <div className="fixed bottom-4 left-1/2 z-[95] -translate-x-1/2 rounded-md border border-[#525252] bg-[#0A0A0A] px-4 py-2 font-mono text-xs text-[#FAFAFA]">
          {toast}
        </div>
      )}
    </div>
  );
}
