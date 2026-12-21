import type { HealthResponse } from "./types";

const TOKEN_STORAGE_KEY = "nova_access_token";
const HUB_URL_STORAGE_KEY = "nova_hub_url";

export const DEFAULT_HUB_CANDIDATES = [
  process.env.NEXT_PUBLIC_HUB_URL?.replace(/\/$/, ""),
  "http://127.0.0.1:8000",
  "http://127.0.0.1:8050",
].filter((v): v is string => Boolean(v));

export const HAZARD_KEYWORDS = new Set([
  "siren",
  "alarm",
  "fire_alarm",
  "smoke_alarm",
  "scream",
  "crash",
  "glass_breaking",
  "doorbell",
  "knocking",
  "crying",
]);

export function readStoredToken(): string {
  if (typeof window === "undefined") return "";
  try {
    const hashParams = new URLSearchParams(window.location.hash.replace(/^#/, ""));
    const queryParams = new URLSearchParams(window.location.search);
    const urlToken = (hashParams.get("token") || queryParams.get("token") || "").trim();
    const hadToken = hashParams.has("token") || queryParams.has("token");
    if (urlToken) {
      window.localStorage.setItem(TOKEN_STORAGE_KEY, urlToken);
    }
    if (hadToken) {
      hashParams.delete("token");
      queryParams.delete("token");
      const h = hashParams.toString();
      const q = queryParams.toString();
      const clean = `${window.location.pathname}${q ? `?${q}` : ""}${h ? `#${h}` : ""}`;
      window.history.replaceState(null, "", clean || "/");
    }
    return (urlToken || window.localStorage.getItem(TOKEN_STORAGE_KEY) || "").trim();
  } catch {
    return "";
  }
}

export function saveStoredToken(token: string): void {
  if (typeof window === "undefined") return;
  try {
    const trimmed = token.trim();
    if (trimmed) window.localStorage.setItem(TOKEN_STORAGE_KEY, trimmed);
    else window.localStorage.removeItem(TOKEN_STORAGE_KEY);
  } catch {}
}

export function readStoredHubUrl(): string {
  if (typeof window === "undefined") return DEFAULT_HUB_CANDIDATES[0] ?? "http://127.0.0.1:8000";
  try {
    const saved = window.localStorage.getItem(HUB_URL_STORAGE_KEY)?.replace(/\/$/, "");
    if (saved) return saved;
  } catch {}
  return DEFAULT_HUB_CANDIDATES[0] ?? "http://127.0.0.1:8000";
}

export function saveStoredHubUrl(url: string): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(HUB_URL_STORAGE_KEY, url.replace(/\/$/, ""));
  } catch {}
}

export function buildAuthHeaders(token: string, extra: Record<string, string> = {}): Record<string, string> {
  const headers: Record<string, string> = { ...extra };
  if (token.trim()) {
    headers.Authorization = `Bearer ${token.trim()}`;
  }
  return headers;
}

export function buildWsUrl(hubHttpUrl: string, path: string, token: string): string {
  const base = hubHttpUrl.replace(/^http/, "ws").replace(/\/$/, "");
  const sep = path.includes("?") ? "&" : "?";
  const withToken = token.trim()
    ? `${path}${sep}token=${encodeURIComponent(token.trim())}`
    : path;
  return `${base}${withToken}`;
}

export async function probeHubHealth(candidates = DEFAULT_HUB_CANDIDATES): Promise<{
  hubUrl: string;
  health: HealthResponse;
} | null> {
  const unique = Array.from(new Set(candidates));
  for (const url of unique) {
    try {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 1600);
      const res = await fetch(`${url}/health`, { signal: controller.signal });
      clearTimeout(timer);
      if (res.ok) {
        const health = (await res.json()) as HealthResponse;
        if (health && typeof health.status === "string") {
          return { hubUrl: url, health };
        }
      }
    } catch {
      // Try next candidate port (8000 -> 8050 fallback).
    }
  }
  return null;
}

export async function speakWithFallback(
  hubUrl: string,
  token: string,
  text: string,
  voice = "Kore"
): Promise<"tts" | "webspeech" | "none"> {
  const clean = text.trim();
  if (!clean) return "none";

  try {
    const res = await fetch(`${hubUrl}/api/tts/speak`, {
      method: "POST",
      headers: buildAuthHeaders(token, { "Content-Type": "application/json" }),
      body: JSON.stringify({ text: clean, voice, style: "clear, natural, and warm" }),
    });
    if (res.ok) {
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const audio = new Audio(url);
      audio.onended = () => URL.revokeObjectURL(url);
      await audio.play();
      return "tts";
    }
  } catch {
    // Graceful offline fallback to browser WebSpeech API.
  }

  if (typeof window !== "undefined" && "speechSynthesis" in window) {
    const utt = new SpeechSynthesisUtterance(clean);
    utt.rate = 0.96;
    window.speechSynthesis.cancel();
    window.speechSynthesis.speak(utt);
    return "webspeech";
  }
  return "none";
}

export function isHazardTrigger(urgencyScore = 0, soundEvents: string[] = []): boolean {
  if (urgencyScore >= 75) return true;
  return soundEvents.some((s) => HAZARD_KEYWORDS.has(s.toLowerCase().replace(/\s+/g, "_")));
}
