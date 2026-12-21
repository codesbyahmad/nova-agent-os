"use client";

import { useEffect, useRef } from "react";
import type { CoreState } from "@/lib/types";

const PALETTES: Record<CoreState, { p: [number, number, number]; s: [number, number, number]; speed: number }> = {
  idle:      { p: [0, 240, 255],   s: [109, 124, 255], speed: 0.6 },
  listening: { p: [0, 248, 255],   s: [16, 232, 155],  speed: 1.4 },
  thinking:  { p: [125, 134, 255], s: [0, 240, 255],   speed: 2.3 },
  happy:     { p: [16, 232, 155],  s: [0, 240, 255],   speed: 0.9 },
  calm:      { p: [16, 215, 175],  s: [90, 170, 255],  speed: 0.5 },
  excited:   { p: [56, 189, 248],  s: [16, 232, 155],  speed: 1.6 },
  neutral:   { p: [0, 220, 245],   s: [120, 150, 220], speed: 0.65 },
  alert:     { p: [255, 176, 32],  s: [255, 95, 45],   speed: 1.85 },
  urgent:    { p: [255, 42, 95],   s: [255, 140, 40],  speed: 2.9 },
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
      ctx.clearRect(0, 0, w, h);

      const haloR = 102 + lvl * 30 + Math.sin(t * 2) * 5;
      const grad = ctx.createRadialGradient(cx, cy, 10, cx, cy, haloR);
      grad.addColorStop(0, rgba(pal.p, 0.28 + lvl * 0.2));
      grad.addColorStop(0.6, rgba(pal.s, 0.1));
      grad.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.arc(cx, cy, haloR, 0, Math.PI * 2);
      ctx.fill();

      // Rotating gyro arcs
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
      drawArc(118, t * 0.7, 1.4, 2, pal.p, 0.65);
      drawArc(88, -t * 1.1, 1.9, 1.4, pal.s, 0.45);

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
        const alpha = Math.max(0.14, Math.min(0.95, (z2 + baseR) / (2 * baseR)));
        ctx.fillStyle = rgba(pal.p, alpha);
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
      className="h-[240px] w-[240px] shrink-0"
      aria-label="N.O.V.A. Quantum Neural Core"
    />
  );
}
