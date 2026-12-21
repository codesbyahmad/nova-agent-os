/* ============================================================================
   N.O.V.A. AGENT OS v5.0 — 60FPS HOLOGRAPHIC CANVAS ENGINES
   1) NeuralCoreRenderer: 3D-projected geodesic core + orbital rings + live FFT
   2) ConstellationGraphRenderer: Interactive semantic memory constellation
   3) TelemetrySparkline: Live inference latency wave plot
   ============================================================================ */

const STATE_PALETTES = {
  idle:      { primary: [0, 240, 255],   secondary: [109, 124, 255], speed: 0.55, turbulence: 0.15 },
  listening: { primary: [0, 248, 255],   secondary: [16, 232, 155],  speed: 1.35, turbulence: 0.55 },
  thinking:  { primary: [125, 134, 255], secondary: [0, 240, 255],   speed: 2.40, turbulence: 0.45 },
  happy:     { primary: [16, 232, 155],  secondary: [0, 240, 255],   speed: 0.90, turbulence: 0.25 },
  calm:      { primary: [16, 215, 175],  secondary: [90, 170, 255],  speed: 0.50, turbulence: 0.12 },
  excited:   { primary: [56, 189, 248],  secondary: [16, 232, 155],  speed: 1.65, turbulence: 0.40 },
  neutral:   { primary: [0, 220, 245],   secondary: [120, 150, 220], speed: 0.65, turbulence: 0.18 },
  alert:     { primary: [255, 176, 32],  secondary: [255, 95, 45],   speed: 1.85, turbulence: 0.60 },
  urgent:    { primary: [255, 42, 95],   secondary: [255, 140, 40],  speed: 2.90, turbulence: 0.90 },
};

function rgba(rgb, a) {
  return `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, ${a})`;
}

class NeuralCoreRenderer {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.state = "idle";
    this.time = 0;
    this.audioLevel = 0;
    this.fftBins = new Float32Array(64);
    this.particles = [];
    this.initParticles(110);
    this._raf = null;
    this.start();
  }

  initParticles(count) {
    this.particles = [];
    for (let i = 0; i < count; i++) {
      // Fibonacci sphere distribution for clean 3D holographic geodesic points
      const phi = Math.acos(1 - (2 * (i + 0.5)) / count);
      const theta = Math.PI * (1 + Math.sqrt(5)) * i;
      this.particles.push({
        phi,
        theta,
        radiusOffset: (Math.random() - 0.5) * 14,
        size: 1.2 + Math.random() * 1.9,
      });
    }
  }

  setState(state) {
    this.state = STATE_PALETTES[state] ? state : "idle";
  }

  setAudioSpectrum(level, bins) {
    this.audioLevel = Math.max(0, Math.min(1, level));
    if (bins && bins.length) {
      const step = Math.max(1, Math.floor(bins.length / this.fftBins.length));
      for (let i = 0; i < this.fftBins.length; i++) {
        this.fftBins[i] = this.fftBins[i] * 0.6 + (bins[i * step] / 255) * 0.4;
      }
    }
  }

  decayAudio() {
    this.audioLevel *= 0.92;
    for (let i = 0; i < this.fftBins.length; i++) {
      this.fftBins[i] *= 0.9;
    }
  }

  start() {
    const loop = () => {
      this.render();
      this._raf = requestAnimationFrame(loop);
    };
    this._raf = requestAnimationFrame(loop);
  }

  render() {
    const ctx = this.ctx;
    const w = this.canvas.width;
    const h = this.canvas.height;
    const cx = w / 2;
    const cy = h / 2;
    const pal = STATE_PALETTES[this.state] || STATE_PALETTES.idle;

    this.time += 0.016 * pal.speed;
    if (this.state !== "listening") this.decayAudio();

    ctx.clearRect(0, 0, w, h);

    // 1. Ambient Core Halo
    const haloRadius = 115 + this.audioLevel * 45 + Math.sin(this.time * 2) * 6;
    const grad = ctx.createRadialGradient(cx, cy, 12, cx, cy, haloRadius);
    grad.addColorStop(0, rgba(pal.primary, 0.28 + this.audioLevel * 0.25));
    grad.addColorStop(0.55, rgba(pal.secondary, 0.1));
    grad.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = grad;
    ctx.beginPath();
    ctx.arc(cx, cy, haloRadius, 0, Math.PI * 2);
    ctx.fill();

    // 2. Outer Calibration Compass Ring + Tick Marks
    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate(this.time * 0.18);
    ctx.strokeStyle = rgba(pal.primary, 0.2);
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.arc(0, 0, 152, 0, Math.PI * 2);
    ctx.stroke();

    for (let i = 0; i < 48; i++) {
      const ang = (i / 48) * Math.PI * 2;
      const len = i % 4 === 0 ? 9 : 4;
      ctx.beginPath();
      ctx.moveTo(Math.cos(ang) * 148, Math.sin(ang) * 148);
      ctx.lineTo(Math.cos(ang) * (148 + len), Math.sin(ang) * (148 + len));
      ctx.strokeStyle = rgba(pal.primary, i % 4 === 0 ? 0.55 : 0.22);
      ctx.stroke();
    }
    ctx.restore();

    // 3. Real-Time 64-Band Circular Acoustic FFT Spectrum
    const baseSpecR = 112;
    ctx.save();
    ctx.translate(cx, cy);
    for (let i = 0; i < this.fftBins.length; i++) {
      const ang = (i / this.fftBins.length) * Math.PI * 2 - Math.PI / 2;
      const idleWave = (Math.sin(this.time * 2.5 + i * 0.45) * 0.5 + 0.5) * 6 * pal.turbulence;
      const amp = this.fftBins[i] * 38 + idleWave;
      const x1 = Math.cos(ang) * baseSpecR;
      const y1 = Math.sin(ang) * baseSpecR;
      const x2 = Math.cos(ang) * (baseSpecR + amp + 2);
      const y2 = Math.sin(ang) * (baseSpecR + amp + 2);

      ctx.strokeStyle = rgba(i % 2 === 0 ? pal.primary : pal.secondary, 0.45 + this.fftBins[i] * 0.55);
      ctx.lineWidth = 2.4;
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
    }
    ctx.restore();

    // 4. Counter-Rotating Orbital Gyro Arcs
    const drawArcRing = (radius, angle, span, width, color, alpha) => {
      ctx.save();
      ctx.translate(cx, cy);
      ctx.rotate(angle);
      ctx.strokeStyle = rgba(color, alpha);
      ctx.lineWidth = width;
      ctx.beginPath();
      ctx.arc(0, 0, radius, 0, span);
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(0, 0, radius, Math.PI, Math.PI + span * 0.8);
      ctx.stroke();
      ctx.restore();
    };
    drawArcRing(134, this.time * 0.7, 1.4, 2, pal.primary, 0.65);
    drawArcRing(98, -this.time * 1.1, 1.9, 1.5, pal.secondary, 0.5);
    drawArcRing(76, this.time * 1.6, 1.1, 1.2, pal.primary, 0.45);

    // 5. 3D Projected Geodesic Quantum Sphere Particles
    const baseR = 68 + this.audioLevel * 18;
    const rotY = this.time * 0.85;
    const rotX = Math.sin(this.time * 0.4) * 0.55;
    const projected = [];

    for (let i = 0; i < this.particles.length; i++) {
      const p = this.particles[i];
      const wobble = Math.sin(this.time * 3 + i * 0.3) * 4 * (pal.turbulence + this.audioLevel);
      const r = baseR + p.radiusOffset * 0.35 + wobble;

      let x = r * Math.sin(p.phi) * Math.cos(p.theta + rotY);
      let y = r * Math.cos(p.phi);
      let z = r * Math.sin(p.phi) * Math.sin(p.theta + rotY);

      // Pitch rotation
      const y2 = y * Math.cos(rotX) - z * Math.sin(rotX);
      const z2 = y * Math.sin(rotX) + z * Math.cos(rotX);

      const perspective = 260 / (260 - z2);
      const sx = cx + x * perspective;
      const sy = cy + y2 * perspective;
      const depthAlpha = Math.max(0.12, Math.min(0.95, (z2 + r) / (2 * r)));
      projected.push({ sx, sy, depthAlpha, size: p.size * perspective });
    }

    // Subtle neural lattice connections between near sphere nodes
    ctx.lineWidth = 0.7;
    for (let i = 0; i < projected.length; i += 2) {
      const a = projected[i];
      const b = projected[(i + 5) % projected.length];
      const dist = Math.hypot(a.sx - b.sx, a.sy - b.sy);
      if (dist < 46) {
        ctx.strokeStyle = rgba(pal.primary, 0.18 * a.depthAlpha);
        ctx.beginPath();
        ctx.moveTo(a.sx, a.sy);
        ctx.lineTo(b.sx, b.sy);
        ctx.stroke();
      }
    }

    for (const pt of projected) {
      ctx.fillStyle = rgba(pal.primary, pt.depthAlpha);
      ctx.beginPath();
      ctx.arc(pt.sx, pt.sy, pt.size, 0, Math.PI * 2);
      ctx.fill();
    }
  }
}

class ConstellationGraphRenderer {
  constructor(canvas, onSelectNode) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.onSelectNode = onSelectNode;
    this.nodes = [];
    this.edges = [];
    this.selectedId = null;
    this.hoveredId = null;
    this.t = 0;

    this.resize();
    window.addEventListener("resize", () => this.resize());
    this.canvas.addEventListener("mousemove", (e) => this.handleMove(e));
    this.canvas.addEventListener("click", (e) => this.handleClick(e));
    this.loop();
  }

  resize() {
    const parent = this.canvas.parentElement;
    if (!parent) return;
    const rect = parent.getBoundingClientRect();
    this.canvas.width = Math.max(300, Math.floor(rect.width));
    this.canvas.height = Math.max(240, Math.floor(rect.height));
  }

  setData(graph) {
    const w = this.canvas.width || 600;
    const h = this.canvas.height || 380;
    const cx = w / 2;
    const cy = h / 2;

    const existingPos = new Map(this.nodes.map((n) => [n.id, { x: n.x, y: n.y }]));
    const count = Math.max(1, (graph.nodes || []).length);

    this.nodes = (graph.nodes || []).map((n, idx) => {
      const prev = existingPos.get(n.id);
      const angle = (idx / count) * Math.PI * 2;
      const ring = 65 + (idx % 3) * 52;
      return {
        ...n,
        x: prev ? prev.x : cx + Math.cos(angle) * ring + (Math.random() - 0.5) * 20,
        y: prev ? prev.y : cy + Math.sin(angle) * ring + (Math.random() - 0.5) * 20,
        vx: 0,
        vy: 0,
        r: n.pinned ? 10 : n.urgency_score >= 70 ? 9.5 : 7,
      };
    });
    this.edges = graph.edges || [];
  }

  getNodeAt(clientX, clientY) {
    const rect = this.canvas.getBoundingClientRect();
    const x = clientX - rect.left;
    const y = clientY - rect.top;
    for (let i = this.nodes.length - 1; i >= 0; i--) {
      const n = this.nodes[i];
      if (Math.hypot(n.x - x, n.y - y) <= n.r + 8) return n;
    }
    return null;
  }

  handleMove(e) {
    const hit = this.getNodeAt(e.clientX, e.clientY);
    this.hoveredId = hit ? hit.id : null;
    this.canvas.style.cursor = hit ? "pointer" : "default";
  }

  handleClick(e) {
    const hit = this.getNodeAt(e.clientX, e.clientY);
    if (hit) {
      this.selectedId = hit.id;
      if (this.onSelectNode) this.onSelectNode(hit);
    }
  }

  stepPhysics() {
    const w = this.canvas.width;
    const h = this.canvas.height;
    const cx = w / 2;
    const cy = h / 2;
    const map = new Map(this.nodes.map((n) => [n.id, n]));

    // Gentle center gravity & repulsion
    for (let i = 0; i < this.nodes.length; i++) {
      const a = this.nodes[i];
      a.vx += (cx - a.x) * 0.0012;
      a.vy += (cy - a.y) * 0.0012;

      for (let j = i + 1; j < this.nodes.length; j++) {
        const b = this.nodes[j];
        const dx = a.x - b.x;
        const dy = a.y - b.y;
        const dist = Math.max(18, Math.hypot(dx, dy));
        if (dist < 130) {
          const force = (130 - dist) * 0.014;
          const fx = (dx / dist) * force;
          const fy = (dy / dist) * force;
          a.vx += fx;
          a.vy += fy;
          b.vx -= fx;
          b.vy -= fy;
        }
      }
    }

    // Semantic edge springs
    for (const e of this.edges) {
      const a = map.get(e.source);
      const b = map.get(e.target);
      if (!a || !b) continue;
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const dist = Math.max(1, Math.hypot(dx, dy));
      const target = 95;
      const pull = (dist - target) * 0.003 * (e.weight || 0.3);
      a.vx += (dx / dist) * pull;
      a.vy += (dy / dist) * pull;
      b.vx -= (dx / dist) * pull;
      b.vy -= (dy / dist) * pull;
    }

    for (const n of this.nodes) {
      n.vx *= 0.86;
      n.vy *= 0.86;
      n.x = Math.max(26, Math.min(w - 26, n.x + n.vx));
      n.y = Math.max(26, Math.min(h - 26, n.y + n.vy));
    }
  }

  loop() {
    this.t += 0.02;
    this.stepPhysics();
    this.draw();
    requestAnimationFrame(() => this.loop());
  }

  draw() {
    const ctx = this.ctx;
    const w = this.canvas.width;
    const h = this.canvas.height;
    ctx.clearRect(0, 0, w, h);

    // Subtle radar circles
    ctx.strokeStyle = "rgba(0, 240, 255, 0.06)";
    ctx.lineWidth = 1;
    for (const r of [75, 145, 215]) {
      ctx.beginPath();
      ctx.arc(w / 2, h / 2, r, 0, Math.PI * 2);
      ctx.stroke();
    }

    const map = new Map(this.nodes.map((n) => [n.id, n]));

    // Semantic links
    for (const e of this.edges) {
      const a = map.get(e.source);
      const b = map.get(e.target);
      if (!a || !b) continue;
      ctx.strokeStyle = `rgba(0, 240, 255, ${Math.min(0.65, 0.14 + (e.weight || 0.2) * 0.7)})`;
      ctx.lineWidth = 1 + (e.weight || 0.2) * 1.4;
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.stroke();
    }

    // Memory nodes
    for (const n of this.nodes) {
      const pal = STATE_PALETTES[n.emotion_state] || STATE_PALETTES.idle;
      const isSelected = n.id === this.selectedId;
      const isHovered = n.id === this.hoveredId;
      const pulse = isSelected ? Math.sin(this.t * 4) * 3 : 0;

      // Glow
      ctx.fillStyle = rgba(pal.primary, isSelected || isHovered ? 0.35 : 0.14);
      ctx.beginPath();
      ctx.arc(n.x, n.y, n.r + 7 + pulse, 0, Math.PI * 2);
      ctx.fill();

      // Core node
      ctx.fillStyle = rgba(pal.primary, 0.95);
      ctx.beginPath();
      ctx.arc(n.x, n.y, n.r, 0, Math.PI * 2);
      ctx.fill();

      if (n.pinned) {
        ctx.strokeStyle = "#ffb020";
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.arc(n.x, n.y, n.r + 3.5, 0, Math.PI * 2);
        ctx.stroke();
      }

      if (isSelected || isHovered || this.nodes.length <= 16) {
        const text = n.label.slice(0, 22);
        ctx.font = "11px 'JetBrains Mono', monospace";
        ctx.fillStyle = isSelected || isHovered ? "#ffffff" : "rgba(200, 230, 255, 0.78)";
        const tw = ctx.measureText(text).width;
        const tx = n.x + n.r + 6 + tw > w - 8 ? Math.max(8, n.x - n.r - 6 - tw) : n.x + n.r + 6;
        ctx.fillText(text, tx, n.y + 4);
      }
    }
  }
}

function drawLatencySparkline(canvas, values) {
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;
  ctx.clearRect(0, 0, w, h);

  ctx.strokeStyle = "rgba(0, 240, 255, 0.1)";
  ctx.lineWidth = 1;
  for (let y = 20; y < h; y += 26) {
    ctx.beginPath();
    ctx.moveTo(0, y);
    ctx.lineTo(w, y);
    ctx.stroke();
  }

  if (!values || values.length < 2) {
    ctx.fillStyle = "#526b88";
    ctx.font = "11px 'JetBrains Mono', monospace";
    ctx.fillText("Awaiting neural inference samples...", 14, h / 2);
    return;
  }

  const maxV = Math.max(500, ...values) * 1.15;
  const stepX = (w - 20) / (values.length - 1);

  const grad = ctx.createLinearGradient(0, 0, 0, h);
  grad.addColorStop(0, "rgba(0, 240, 255, 0.35)");
  grad.addColorStop(1, "rgba(0, 240, 255, 0.0)");

  ctx.beginPath();
  values.forEach((v, i) => {
    const x = 10 + i * stepX;
    const y = h - 12 - (v / maxV) * (h - 24);
    if (i === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.strokeStyle = "#00f0ff";
  ctx.lineWidth = 2;
  ctx.stroke();

  ctx.lineTo(10 + (values.length - 1) * stepX, h - 10);
  ctx.lineTo(10, h - 10);
  ctx.closePath();
  ctx.fillStyle = grad;
  ctx.fill();
}

window.NovaCanvas = { NeuralCoreRenderer, ConstellationGraphRenderer, drawLatencySparkline };
