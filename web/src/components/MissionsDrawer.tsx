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
  critical: "border-l-[#EF4444]",
  high: "border-l-[#FFFFFF]",
  medium: "border-l-[#A1A1AA]",
  low: "border-l-[#404040]",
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
          className="fixed inset-0 z-40 bg-black/75 backdrop-blur-[2px]"
          onClick={onClose}
          aria-hidden="true"
        />
      )}
      <aside
        aria-label="Tactical Missions Drawer"
        className={`fixed right-0 top-0 z-50 flex h-full w-[340px] max-w-[92vw] flex-col border-l border-[#262626] bg-[#0A0A0A] p-4 shadow-2xl transition-transform duration-200 ${
          open ? "translate-x-0" : "translate-x-full pointer-events-none"
        }`}
      >
        <div className="flex items-center justify-between border-b border-[#262626] pb-3">
          <div>
            <h2 className="font-display text-xs font-bold tracking-[0.16em] text-[#FAFAFA]">
              TACTICAL MISSIONS
            </h2>
            <p className="font-mono text-[10px] text-[#A1A1AA] tabular-nums">
              {missions.filter((m) => m.status === "active").length} ACTIVE · {missions.length} TOTAL
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded border border-[#262626] bg-[#0A0A0A] px-2.5 py-1 font-mono text-[11px] text-[#FAFAFA] hover:bg-[#141414]"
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
            className="min-w-0 flex-1 rounded border border-[#262626] bg-[#000000] px-2.5 py-1.5 text-sm text-[#FAFAFA] placeholder-[#737373] outline-none focus:border-[#FFFFFF]"
          />
          <select
            value={priority}
            onChange={(e) => setPriority(e.target.value as MissionItem["priority"])}
            className="rounded border border-[#262626] bg-[#000000] px-1.5 font-mono text-[10px] text-[#FAFAFA] outline-none focus:border-[#FFFFFF]"
          >
            <option value="low">LOW</option>
            <option value="medium">MED</option>
            <option value="high">HIGH</option>
            <option value="critical">CRIT</option>
          </select>
          <button
            type="submit"
            className="rounded bg-[#FFFFFF] px-2.5 font-mono text-xs font-bold text-[#000000] hover:bg-[#E5E5E5]"
          >
            +
          </button>
        </form>

        <div className="nova-scroll mt-3 flex-1 space-y-2 overflow-y-auto pr-1">
          {missions.length === 0 ? (
            <p className="py-4 text-xs text-[#A1A1AA]">
              No active missions. N.O.V.A. auto-extracts tasks from decoded speech and vision scans.
            </p>
          ) : (
            missions.map((m) => (
              <div
                key={m.id}
                className={`flex items-start gap-2 rounded border border-[#262626] border-l-2 bg-[#141414] p-2.5 ${
                  PRIO_BORDER[m.priority] ?? "border-l-[#FFFFFF]"
                } ${m.status === "completed" ? "opacity-45 line-through" : ""}`}
              >
                <input
                  type="checkbox"
                  checked={m.status === "completed"}
                  onChange={() => void onToggleMission(m)}
                  className="mt-1 accent-[#FFFFFF]"
                />
                <div className="min-w-0 flex-1">
                  <div className="break-words text-sm font-semibold text-[#FAFAFA]">{m.title}</div>
                  <div className="font-mono text-[10px] text-[#A1A1AA]">
                    {m.priority.toUpperCase()}
                    {m.due_hint ? ` · ${m.due_hint}` : ""}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => void onDeleteMission(m.id)}
                  className="rounded border border-[#262626] px-1.5 py-0.5 font-mono text-[10px] text-[#A1A1AA] hover:border-[#EF4444] hover:text-[#EF4444]"
                  aria-label="Delete mission"
                >
                  ×
                </button>
              </div>
            ))
          )}
        </div>

        <div className="mt-3 border-t border-[#262626] pt-3">
          <div className="mb-2 flex items-center justify-between">
            <span className="font-display text-[10px] font-bold tracking-[0.14em] text-[#FAFAFA]">
              NEURAL EVENT STREAM
            </span>
            <span className="font-mono text-[9px] text-[#A1A1AA]">LIVE BUS</span>
          </div>
          <div className="nova-scroll max-h-40 space-y-1.5 overflow-y-auto font-mono text-[10px] leading-snug">
            {events.map((ev) => (
              <div
                key={ev.id}
                className={`border-l-2 pl-2 ${
                  ev.level === "alert"
                    ? "border-[#EF4444] text-[#FCA5A5]"
                    : ev.level === "warn"
                    ? "border-[#A1A1AA] text-[#FAFAFA]"
                    : ev.level === "ok"
                    ? "border-[#FFFFFF] text-[#FAFAFA]"
                    : "border-[#404040] text-[#A1A1AA]"
                }`}
              >
                <span className="tabular-nums text-[#737373]">[{ev.ts}]</span> {ev.msg}
              </div>
            ))}
          </div>
        </div>
      </aside>
    </>
  );
}
