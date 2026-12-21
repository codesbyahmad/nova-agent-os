"use client";

import { useEffect, useRef } from "react";
import type { CoreState } from "@/lib/types";

const MONO_WHITE: [number, number, number] = [255, 255, 255];
const MONO_SILVER: [number, number, number] = [115, 115, 115];
const MONO_DARK: [number, number, number] = [64, 64, 64];
const HAZARD_RED: [number, number, number] = [239, 68, 68];

const PALETTES: Record<CoreState, { p: [number, number, number]; s: [number, number, number]; t: [number, number, number]; speed: number }> = {
  idle:      { p: MONO_WHITE, s: MONO_SILVER, t: MONO_DARK, speed: 0.6 },
  listening: { p: MONO_WHITE, s: MONO_SILVER, t: MONO_DARK, speed: 1.4 },
  thinking:  { p: MONO_WHITE, s: MONO_SILVER, t: MONO_DARK, speed: 2.2 },
  happy:     { p: MONO_WHITE, s: MONO_SILVER, t: MONO_DARK, speed: 0.9 },
  calm:      { p: MONO_WHITE, s: MONO_SILVER, t: MONO_DARK, speed: 0.5 },
  excited:   { p: MONO_WHITE, s: MONO_SILVER, t: MONO_DARK, speed: 1.6 },
  neutral:   { p: MONO_WHITE, s: MONO_SILVER, t: MONO_DARK, speed: 0.65 },
  alert:     { p: MONO_WHITE, s: MONO_SILVER, t: MONO_DARK, speed: 1.8 },
  urgent:    { p: HAZARD_RED, s: HAZARD_RED,  t: MONO_DARK, speed: 2.9 },
};

const rgba = (rgb: [number, number, number], a: number) => `rgba(${rgb[0]},${rgb[1]},${rgb[2]},${a})`;

interface Props {
  state: CoreState;
  audioLevel: number;
}

export default function NeuralCoreCanvas({ state, audioLevel }: Props) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const stateRef = useRef<CoreState>(state);
  const levelRef = useRef<number>(audioLevel);

  useEffect(() => {
    stateRef.current = state;
  }, [state]);

  useEffect(() => {
    levelRef.current = audioLevel;
  }, [audioLevel]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const count = 96;
    const pts = Array.from({ length: count }, (_, i) => ({
      phi: Math.acos(1 - (2 * (i + 0.5)) / count),
      theta: Math.PI * (1 + Math.sqrt(5)) * i,
      size: 1.2 + (i % 3) * 0.55,
    }));

    let t = 0;
    let raf = 0;

    const render = () => {
      const w = canvas.width;
      const h = canvas.height;
      const cx = w / 2;
      const cy = h / 2;
      const pal = PALETTES[stateRef.current] ?? PALETTES.idle;
      const lvl = Math.max(0, Math.min(1, levelRef.current));

      t += 0.016 * pal.speed;
      ctx.fillStyle = "#000000";
      ctx.fillRect(0, 0, w, h);

      const haloR = 102 + lvl * 28 + Math.sin(t * 2) * 4;
      const grad = ctx.createRadialGradient(cx, cy, 10, cx, cy, haloR);
      grad.addColorStop(0, rgba(pal.p, stateRef.current === "urgent" ? 0.22 : 0.1));
      grad.addColorStop(0.65, rgba(pal.t, 0.08));
      grad.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.arc(cx, cy, haloR, 0, Math.PI * 2);
      ctx.fill();

      // Rotating monochrome gyro arcs
      const drawArc = (r: number, ang: number, span: number, lw: number, rgb: [number, number, number], a: number) => {
        ctx.save();
        ctx.translate(cx, cy);
        ctx.rotate(ang);
        ctx.strokeStyle = rgba(rgb, a);
        ctx.lineWidth = lw;
        ctx.beginPath();
        ctx.arc(0, 0, r, 0, span);
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(0, 0, r, Math.PI, Math.PI + span * 0.8);
        ctx.stroke();
        ctx.restore();
      };
      drawArc(118, t * 0.7, 1.4, 1.8, pal.s, 0.75);
      drawArc(90, -t * 1.1, 1.9, 1.2, pal.t, 0.85);

      // 3D Fibonacci geodesic sphere
      const baseR = 62 + lvl * 14;
      const rotY = t * 0.85;
      const rotX = Math.sin(t * 0.4) * 0.5;
      for (let i = 0; i < pts.length; i++) {
        const pt = pts[i];
        const x = baseR * Math.sin(pt.phi) * Math.cos(pt.theta + rotY);
        const y = baseR * Math.cos(pt.phi);
        const z = baseR * Math.sin(pt.phi) * Math.sin(pt.theta + rotY);
        const y2 = y * Math.cos(rotX) - z * Math.sin(rotX);
        const z2 = y * Math.sin(rotX) + z * Math.cos(rotX);
        const persp = 240 / (240 - z2);
        const depth = (z2 + baseR) / (2 * baseR);
        const alpha = Math.max(0.18, Math.min(0.96, depth));
        const rgb = depth > 0.55 ? pal.p : depth > 0.25 ? pal.s : pal.t;
        ctx.fillStyle = rgba(rgb, alpha);
        ctx.beginPath();
        ctx.arc(cx + x * persp, cy + y2 * persp, pt.size * persp, 0, Math.PI * 2);
        ctx.fill();
      }

      raf = requestAnimationFrame(render);
    };

    raf = requestAnimationFrame(render);
    return () => cancelAnimationFrame(raf);
  }, []);

  return (
    <canvas
      ref={canvasRef}
      width={280}
      height={280}
      className="h-[240px] w-[240px] shrink-0 rounded-full bg-[#000000]"
      aria-label="N.O.V.A. Quantum Neural Core"
    />
  );
}
