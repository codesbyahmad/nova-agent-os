"use client";

import { useState } from "react";
import type { EventLogEntry, MissionItem } from "@/lib/types";

interface Props {
  open: boolean;
  onClose: () => void;
  missions: MissionItem[];
  events: EventLogEntry[];
  onAddMission: (title: string, priority: MissionItem["priority"]) => Promise<void>;
  onToggleMission: (mission: MissionItem) => Promise<void>;
  onDeleteMission: (id: string) => Promise<void>;
}

const PRIO_BORDER: Record<MissionItem["priority"], string> = {
  critical: "border-l-[#ff2a5f]",
  high: "border-l-[#ffb020]",
  medium: "border-l-[#00f0ff]",
  low: "border-l-[#526b88]",
};

export default function MissionsDrawer({
  open,
  onClose,
  missions,
  events,
  onAddMission,
  onToggleMission,
  onDeleteMission,
}: Props) {
  const [title, setTitle] = useState("");
  const [priority, setPriority] = useState<MissionItem["priority"]>("medium");

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!title.trim()) return;
    await onAddMission(title.trim(), priority);
    setTitle("");
  };

  return (
    <>
      {open && (
        <div
          className="fixed inset-0 z-40 bg-black/55 backdrop-blur-[2px]"
          onClick={onClose}
          aria-hidden="true"
        />
      )}
      <aside
        aria-label="Tactical Missions Drawer"
        className={`fixed right-0 top-0 z-50 flex h-full w-[340px] max-w-[92vw] flex-col border-l border-[#00f0ff]/25 bg-[#040a16]/95 p-4 shadow-2xl backdrop-blur-xl transition-transform duration-200 ${
          open ? "translate-x-0" : "translate-x-full pointer-events-none"
        }`}
      >
        <div className="flex items-center justify-between border-b border-[#00f0ff]/15 pb-3">
          <div>
            <h2 className="font-display text-xs font-bold tracking-[0.16em] text-[#00f0ff]">
              TACTICAL MISSIONS
            </h2>
            <p className="font-mono text-[10px] text-[#6e8bad] tabular-nums">
              {missions.filter((m) => m.status === "active").length} ACTIVE · {missions.length} TOTAL
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded border border-[#00f0ff]/25 bg-[#0a162c] px-2.5 py-1 font-mono text-[11px] text-[#98b4d4] hover:border-[#00f0ff] hover:text-white"
          >
            CLOSE
          </button>
        </div>

        <form onSubmit={handleSubmit} className="mt-3 flex gap-1.5">
          <input
            type="text"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="Add mission / reminder..."
            className="min-w-0 flex-1 rounded border border-[#00f0ff]/20 bg-[#02060f] px-2.5 py-1.5 text-sm text-white outline-none focus:border-[#00f0ff]"
          />
          <select
            value={priority}
            onChange={(e) => setPriority(e.target.value as MissionItem["priority"])}
            className="rounded border border-[#00f0ff]/20 bg-[#02060f] px-1.5 font-mono text-[10px] text-[#00f0ff] outline-none"
          >
            <option value="low">LOW</option>
            <option value="medium">MED</option>
            <option value="high">HIGH</option>
            <option value="critical">CRIT</option>
          </select>
          <button
            type="submit"
            className="rounded border border-[#00f0ff]/60 bg-[#00f0ff]/15 px-2.5 font-mono text-xs font-bold text-[#00f0ff] hover:bg-[#00f0ff]/30"
          >
            +
          </button>
        </form>

        <div className="nova-scroll mt-3 flex-1 space-y-2 overflow-y-auto pr-1">
          {missions.length === 0 ? (
            <p className="py-4 text-xs text-[#6e8bad]">
              No active missions. N.O.V.A. auto-extracts tasks from decoded speech and vision scans.
            </p>
          ) : (
            missions.map((m) => (
              <div
                key={m.id}
                className={`flex items-start gap-2 rounded border border-[#00f0ff]/12 border-l-2 bg-[#071226]/90 p-2.5 ${
                  PRIO_BORDER[m.priority] ?? "border-l-[#00f0ff]"
                } ${m.status === "completed" ? "opacity-50 line-through" : ""}`}
              >
                <input
                  type="checkbox"
                  checked={m.status === "completed"}
                  onChange={() => void onToggleMission(m)}
                  className="mt-1 accent-[#00f0ff]"
                />
                <div className="min-w-0 flex-1">
                  <div className="break-words text-sm font-semibold text-[#e8f4ff]">{m.title}</div>
                  <div className="font-mono text-[10px] text-[#6e8bad]">
                    {m.priority.toUpperCase()}
                    {m.due_hint ? ` · ${m.due_hint}` : ""}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => void onDeleteMission(m.id)}
                  className="rounded border border-white/10 px-1.5 py-0.5 font-mono text-[10px] text-[#98b4d4] hover:border-[#ff2a5f] hover:text-[#ff2a5f]"
                  aria-label="Delete mission"
                >
                  ×
                </button>
              </div>
            ))
          )}
        </div>

        <div className="mt-3 border-t border-[#00f0ff]/15 pt-3">
          <div className="mb-2 flex items-center justify-between">
            <span className="font-display text-[10px] font-bold tracking-[0.14em] text-[#00f0ff]">
              NEURAL EVENT STREAM
            </span>
            <span className="font-mono text-[9px] text-[#6e8bad]">LIVE BUS</span>
          </div>
          <div className="nova-scroll max-h-40 space-y-1.5 overflow-y-auto font-mono text-[10px] leading-snug">
            {events.map((ev) => (
              <div
                key={ev.id}
                className={`border-l-2 pl-2 ${
                  ev.level === "alert"
                    ? "border-[#ff2a5f] text-[#ffc7d6]"
                    : ev.level === "warn"
                    ? "border-[#ffb020] text-[#ffe1a8]"
                    : ev.level === "ok"
                    ? "border-[#10e89b] text-[#b7fce0]"
                    : "border-[#00f0ff]/30 text-[#98b4d4]"
                }`}
              >
                <span className="tabular-nums text-[#6e8bad]">[{ev.ts}]</span> {ev.msg}
              </div>
            ))}
          </div>
        </div>
      </aside>
    </>
  );
}
