export type DeckView = "acoustic" | "vision" | "memory" | "agent" | "mesh" | "adapt";

export type CoreState =
  | "idle"
  | "listening"
  | "thinking"
  | "happy"
  | "calm"
  | "excited"
  | "neutral"
  | "alert"
  | "urgent";

export interface ModelInfo {
  id: string;
  label: string;
  tier?: string;
  provider?: string;
  description?: string;
}

export interface PolicyStatus {
  auth_enabled: boolean;
  active_model: string;
  active_tier: string;
  active_provider?: string;
  default_provider?: string | null;
  allowed_commands: string[];
  high_impact_commands: string[];
  latin_script_enforcement?: string;
}

export interface HealthResponse {
  status: string;
  system: string;
  codename?: string;
  version: string;
  model: string;
  active_provider?: string;
  default_provider?: string | null;
  memory_engine?: string;
  connected_spokes?: number;
  policy?: PolicyStatus;
  models?: ModelInfo[];
}

export interface EntityItem {
  category: string;
  value: string;
}

export interface DecodeResult {
  episode_id: string;
  roman_urdu_transcript: string;
  english_translation?: string;
  aasan_khulasa: string[];
  formatted_display: string;
  robot_state: CoreState;
  spoke_command: string;
  latency_ms: number;
  memory_hits: number;
  urgency_score?: number;
  sound_events?: string[];
  speaker_profile?: { tone?: string; pace?: string; intent?: string };
  entities?: EntityItem[];
  suggested_replies?: string[];
  confidence?: number;
  model_used?: string;
  policy_flags?: string[];
  command_confirmation_required?: boolean;
}

export interface VisionResult {
  episode_id: string;
  roman_urdu_summary: string;
  english_summary?: string;
  extracted_text?: string;
  aasan_khulasa?: string[];
  detected_objects?: string[];
  hazards?: string[];
  robot_state?: CoreState;
  urgency_score?: number;
  suggested_replies?: string[];
  latency_ms: number;
  model_used?: string;
}

export interface MemoryEpisode {
  id: string;
  content?: string;
  transcript?: string;
  english_translation?: string;
  summary?: string;
  emotion_state?: string;
  urgency_score?: number;
  source_type?: string;
  pinned?: boolean;
  metadata?: {
    timestamp?: number;
    platform?: string;
    summary?: string;
  };
}

export interface MissionItem {
  id: string;
  title: string;
  priority: "low" | "medium" | "high" | "critical";
  status: "active" | "completed" | "dismissed";
  due_hint?: string;
  created_at?: number;
}

export interface SpokeNode {
  spoke_id: string;
  platform: string;
  name: string;
  role?: string;
  state?: string;
  capabilities?: string[];
}

export interface TelemetryData {
  cpu_percent: number;
  ram_percent: number;
  disk_percent?: number;
  hub_process_mb?: number;
  active_model?: string;
  memory_engine?: string;
  connected_spokes: number;
  total_decodes: number;
  total_vision_scans: number;
  total_tts_calls?: number;
  total_hazards?: number;
  avg_latency_ms: number;
  latency_history?: number[];
  host_os?: string;
}

export interface EventLogEntry {
  id: string;
  ts: string;
  msg: string;
  level: "info" | "ok" | "warn" | "alert";
}
