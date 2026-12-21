/* ============================================================================
   N.O.V.A. AGENT OS v5.0 — HYPERION COMMAND DECK CLIENT CONTROLLER
   ============================================================================ */

(() => {
  const $ = (id) => document.getElementById(id);
  const qs = (sel) => document.querySelector(sel);
  const qsa = (sel) => Array.from(document.querySelectorAll(sel));

  const TOKEN_STORAGE_KEY = "nova_access_token";

  const state = {
    activeView: "acoustic",
    coreState: "idle",
    sfxEnabled: true,
    strobeEnabled: true,
    largeCaptions: false,
    recording: false,
    vadEnabled: false,
    vadSpeaking: false,
    vadSilenceTimer: null,
    camStream: null,
    camAutoTimer: null,
    lastTranscript: "",
    selectedNode: null,
    pendingConfirmCmd: null,
    chatHistory: [],
    wsTelemetry: null,
    wsReconnectTimer: null,
    wsReconnectAttempts: 0,
    wsAudio: null,
    audioCtx: null,
    mediaStream: null,
    processor: null,
    analyser: null,
    fftData: null,
    pcmChunks: [],
    authToken: "",
    authRequired: false,
    authModalOpen: false,
    modelsCatalog: [],
    policy: null,
    lastAlertId: null,
    purgeArmed: false,
  };

  // ── Access Token Plumbing (query/hash → localStorage → Bearer + WS token) ─
  function readInitialToken() {
    let token = "";
    try {
      const hashParams = new URLSearchParams(location.hash.replace(/^#/, ""));
      const queryParams = new URLSearchParams(location.search);
      token = (hashParams.get("token") || queryParams.get("token") || "").trim();
      const hadToken = hashParams.has("token") || queryParams.has("token");
      if (token) {
        try { localStorage.setItem(TOKEN_STORAGE_KEY, token); } catch {}
      }
      if (hadToken) {
        // Never leave the token visible in the address bar or browser history.
        hashParams.delete("token");
        queryParams.delete("token");
        const cleanHash = hashParams.toString();
        const cleanQuery = queryParams.toString();
        const cleanUrl = location.pathname + (cleanQuery ? `?${cleanQuery}` : "") + (cleanHash ? `#${cleanHash}` : "");
        try { history.replaceState(null, "", cleanUrl || "/"); } catch {}
      }
    } catch {}
    if (!token) {
      try { token = (localStorage.getItem(TOKEN_STORAGE_KEY) || "").trim(); } catch {}
    }
    return token;
  }

  function authHeaders(extra = {}) {
    const headers = Object.assign({}, extra);
    if (state.authToken) headers["Authorization"] = `Bearer ${state.authToken}`;
    return headers;
  }

  function withTokenQuery(url) {
    if (!state.authToken) return url;
    const sep = url.includes("?") ? "&" : "?";
    return `${url}${sep}token=${encodeURIComponent(state.authToken)}`;
  }

  state.authToken = readInitialToken();

  // ── Sci-Fi Procedural UI Sound Synthesizer (WebAudio) ─────────────────────
  let sfxCtx = null;
  function playTone(freq, dur = 0.08, type = "sine", vol = 0.04, delay = 0) {
    if (!state.sfxEnabled) return;
    try {
      sfxCtx = sfxCtx || new (window.AudioContext || window.webkitAudioContext)();
      const t0 = sfxCtx.currentTime + delay;
      const osc = sfxCtx.createOscillator();
      const gain = sfxCtx.createGain();
      osc.type = type;
      osc.frequency.setValueAtTime(freq, t0);
      gain.gain.setValueAtTime(0.0001, t0);
      gain.gain.exponentialRampToValueAtTime(vol, t0 + 0.01);
      gain.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
      osc.connect(gain);
      gain.connect(sfxCtx.destination);
      osc.start(t0);
      osc.stop(t0 + dur + 0.02);
    } catch {}
  }

  const sfx = {
    click: () => playTone(740, 0.045, "triangle", 0.025),
    micOn: () => { playTone(520, 0.07, "sine", 0.04); playTone(880, 0.09, "sine", 0.04, 0.06); },
    micOff: () => { playTone(760, 0.07, "sine", 0.035); playTone(440, 0.09, "sine", 0.035, 0.06); },
    decoded: () => { playTone(660, 0.07, "sine", 0.035); playTone(990, 0.11, "triangle", 0.035, 0.07); },
    alert: () => { playTone(880, 0.12, "sawtooth", 0.045); playTone(620, 0.14, "sawtooth", 0.045, 0.14); },
  };

  // ── Toast & Event Bus Logger ──────────────────────────────────────────────
  let toastTimer = null;
  function toast(msg, ms = 2600, kind = "info") {
    const el = $("hud-toast");
    if (!el) return;
    el.textContent = msg;
    const kindClass = kind === "error" ? "toast-error" : kind === "warn" ? "toast-warn" : kind === "ok" ? "toast-ok" : "";
    el.className = `hud-toast${kindClass ? " " + kindClass : ""}`;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), ms);
  }

  // ── Authenticated API Helper + Auth Modal ────────────────────────────────
  function setConnBadge(statusClass, text) {
    const badge = $("conn-indicator");
    const label = $("conn-text");
    if (badge) badge.className = `conn-badge ${statusClass}`;
    if (label) label.textContent = text;
  }

  function updateTokenButton() {
    const btn = $("btn-token");
    const label = $("token-btn-label");
    if (!btn || !label) return;
    btn.classList.remove("auth-required", "auth-set");
    const authEnabled = !!(state.policy && state.policy.auth_enabled);
    if (state.authRequired) {
      btn.classList.add("auth-required");
      label.textContent = "AUTH REQ";
      btn.title = "Authentication required — click to enter NOVA_ACCESS_TOKEN";
    } else if (state.authToken) {
      btn.classList.add("auth-set");
      label.textContent = "TOKEN SET";
      btn.title = "Access token stored in this browser — click to update or clear";
    } else {
      label.textContent = authEnabled ? "AUTH ON" : "AUTH OPEN";
      btn.title = "Set or clear NOVA_ACCESS_TOKEN for this browser";
    }
  }

  function openAuthModal(message = "") {
    const modal = $("auth-modal");
    if (!modal) return;
    state.authModalOpen = true;
    modal.classList.remove("hidden");
    const input = $("auth-token-input");
    if (input) input.value = state.authToken || "";
    const err = $("auth-error");
    if (err) {
      err.textContent = message || "";
      err.classList.toggle("hidden", !message);
    }
    setTimeout(() => { if (input) input.focus(); }, 20);
  }

  function closeAuthModal() {
    const modal = $("auth-modal");
    if (modal) modal.classList.add("hidden");
    state.authModalOpen = false;
  }

  function showAuthError(message) {
    const err = $("auth-error");
    if (!err) return;
    err.textContent = message || "Authentication failed";
    err.classList.remove("hidden");
  }

  function handleAuthRequired(message) {
    state.authRequired = true;
    setConnBadge("offline", "AUTH REQUIRED");
    updateTokenButton();
    if (!state.authModalOpen) {
      openAuthModal(message || "This Hub requires a valid NOVA_ACCESS_TOKEN.");
    }
    logEvent("Hub rejected request — missing or invalid NOVA_ACCESS_TOKEN", "alert");
  }

  async function verifyAndStoreToken(candidate) {
    const headers = {};
    if (candidate) headers["Authorization"] = `Bearer ${candidate}`;
    const res = await fetch("/api/policy/status", { headers });
    if (res.status === 401 || res.status === 403) {
      const err = new Error("Invalid token — Hub rejected it (401).");
      err.authFailure = true;
      throw err;
    }
    if (!res.ok) throw new Error(`Hub responded ${res.status}`);
    const policy = await res.json();
    state.authToken = candidate;
    try {
      if (candidate) localStorage.setItem(TOKEN_STORAGE_KEY, candidate);
      else localStorage.removeItem(TOKEN_STORAGE_KEY);
    } catch {}
    state.authRequired = false;
    state.policy = policy;
    updateTokenButton();
    return policy;
  }

  async function apiFetch(url, options = {}) {
    const opts = Object.assign({}, options);
    opts.headers = authHeaders(opts.headers || {});
    let res;
    try {
      res = await fetch(url, opts);
    } catch (netErr) {
      throw new Error(`Hub unreachable: ${netErr.message}`);
    }
    if (res.status === 401 || res.status === 403) {
      handleAuthRequired();
      const err = new Error("AUTH REQUIRED — enter NOVA_ACCESS_TOKEN");
      err.status = res.status;
      err.authFailure = true;
      throw err;
    }
    return res;
  }

  async function readErrorDetail(res) {
    try {
      const raw = await res.text();
      try {
        const parsed = JSON.parse(raw);
        return parsed.detail ? String(parsed.detail) : raw;
      } catch {
        return raw || `HTTP ${res.status}`;
      }
    } catch {
      return `HTTP ${res.status}`;
    }
  }

  function logEvent(msg, level = "info") {
    const log = $("event-log");
    const ts = new Date().toTimeString().slice(0, 8);
    const line = document.createElement("div");
    line.className = `ev-line ${level === "warn" ? "ev-warn" : level === "alert" ? "ev-alert" : level === "ok" ? "ev-ok" : ""}`;
    line.textContent = `[${ts}] ${msg}`;
    log.prepend(line);
    while (log.children.length > 60) log.removeChild(log.lastChild);
  }

  // ── Visual Hazard Strobe ──────────────────────────────────────────────────
  let strobeTimer = null;
  function triggerHazardStrobe(summaryText) {
    if (!state.strobeEnabled) return;
    sfx.alert();
    $("hazard-banner-text").textContent = summaryText || "HIGH-URGENCY ACOUSTIC HAZARD DETECTED";
    $("hazard-strobe").classList.add("active");
    clearTimeout(strobeTimer);
    strobeTimer = setTimeout(() => $("hazard-strobe").classList.remove("active"), 7000);
  }

  $("btn-dismiss-hazard").addEventListener("click", () => {
    $("hazard-strobe").classList.remove("active");
    sfx.click();
  });

  // ── Policy Confirmation Banner for High-Impact Commands ──────────────────
  function showPolicyConfirm(command, reasonText) {
    state.pendingConfirmCmd = command;
    $("policy-confirm-text").textContent =
      `POLICY GATE: CONFIRM "${String(command || "").toUpperCase()}"${reasonText ? ` (${reasonText})` : ""}`;
    $("policy-confirm-banner").classList.remove("hidden");
    sfx.alert();
  }

  function hidePolicyConfirm() {
    state.pendingConfirmCmd = null;
    $("policy-confirm-banner").classList.add("hidden");
  }

  $("btn-policy-cancel").addEventListener("click", () => {
    if (state.pendingConfirmCmd) {
      logEvent(`Cancelled gated command: ${state.pendingConfirmCmd.toUpperCase()}`, "warn");
    }
    hidePolicyConfirm();
    sfx.click();
  });

  $("btn-policy-approve").addEventListener("click", async () => {
    const cmd = state.pendingConfirmCmd;
    hidePolicyConfirm();
    if (!cmd) return;
    await dispatchSpokeCommand(cmd, true);
  });

  // ── Core State Management ─────────────────────────────────────────────────
  const coreRenderer = new window.NovaCanvas.NeuralCoreRenderer($("neural-core-canvas"));
  const constellationRenderer = new window.NovaCanvas.ConstellationGraphRenderer(
    $("constellation-canvas"),
    (node) => showNodeInspector(node)
  );

  function setCoreState(newState, subLabel) {
    state.coreState = newState;
    document.body.setAttribute("data-state", newState);
    coreRenderer.setState(newState);
    $("hdr-state").textContent = newState.toUpperCase();
    $("core-mode-label").textContent = newState.toUpperCase();
    if (subLabel) $("core-sub-label").textContent = subLabel;
  }

  // ── Navigation Views & Keyboard Shortcuts ─────────────────────────────────
  function switchView(viewName) {
    state.activeView = viewName;
    qsa(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.view === viewName));
    qsa(".deck-view").forEach((v) => v.classList.toggle("active", v.id === `view-${viewName}`));
    sfx.click();
    if (viewName === "memory") {
      setTimeout(() => {
        constellationRenderer.resize();
        loadMemoryVault();
      }, 40);
    }
    if (viewName === "mesh") loadTelemetrySnapshot();
    if (viewName === "learning") {
      loadLearning();
      loadPolicyStatus();
    }
  }

  qsa(".nav-btn").forEach((btn) => btn.addEventListener("click", () => switchView(btn.dataset.view)));

  function toggleRail(force) {
    const rail = qs(".right-rail");
    if (!rail) return;
    const open = typeof force === "boolean" ? force : !rail.classList.contains("open");
    rail.classList.toggle("open", open);
    const btn = $("btn-rail-toggle");
    if (btn) btn.setAttribute("aria-expanded", open ? "true" : "false");
  }
  const railToggleBtn = $("btn-rail-toggle");
  if (railToggleBtn) railToggleBtn.addEventListener("click", () => { toggleRail(); sfx.click(); });
  const railCloseBtn = $("btn-rail-close");
  if (railCloseBtn) railCloseBtn.addEventListener("click", () => toggleRail(false));

  document.addEventListener("keydown", (e) => {
    const tag = (e.target && e.target.tagName) || "";
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    if (e.key === "1") switchView("acoustic");
    else if (e.key === "2") switchView("vision");
    else if (e.key === "3") switchView("memory");
    else if (e.key === "4") switchView("terminal");
    else if (e.key === "5") switchView("mesh");
    else if (e.key === "6") switchView("learning");
    else if (e.key === "Escape") {
      if (state.authModalOpen) { closeAuthModal(); return; }
      toggleRail(false);
      $("hazard-strobe").classList.remove("active");
      hidePolicyConfirm();
    }
    else if (e.code === "Space" && state.activeView === "acoustic") {
      e.preventDefault();
      toggleManualMic();
    }
  });

  // ── Auth modal + top-bar token controls ───────────────────────────────────
  const tokenBtn = $("btn-token");
  if (tokenBtn) tokenBtn.addEventListener("click", () => {
    sfx.click();
    if (state.authModalOpen) closeAuthModal();
    else openAuthModal(state.authRequired ? "Token missing or rejected — enter NOVA_ACCESS_TOKEN." : "");
  });
  const authCloseBtn = $("btn-auth-close");
  if (authCloseBtn) authCloseBtn.addEventListener("click", closeAuthModal);
  const authModalEl = $("auth-modal");
  if (authModalEl) {
    authModalEl.addEventListener("mousedown", (ev) => {
      if (ev.target === authModalEl) closeAuthModal();
    });
  }
  const authForm = $("auth-form");
  if (authForm) {
    authForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const input = $("auth-token-input");
      const candidate = (input ? input.value : "").trim();
      if (!candidate) {
        showAuthError("Enter the NOVA_ACCESS_TOKEN value configured on the Hub.");
        return;
      }
      try {
        const policy = await verifyAndStoreToken(candidate);
        closeAuthModal();
        applyPolicy(policy);
        toast("Command Deck unlocked with access token", 2600, "ok");
        logEvent("Authenticated with NOVA_ACCESS_TOKEN", "ok");
        connectTelemetryWS();
        refreshDeckData();
      } catch (err) {
        showAuthError(err.message || "Authentication failed");
        if (err.authFailure) state.authRequired = true;
        updateTokenButton();
      }
    });
  }
  const authClearBtn = $("btn-auth-clear");
  if (authClearBtn) {
    authClearBtn.addEventListener("click", async () => {
      try {
        const policy = await verifyAndStoreToken("");
        applyPolicy(policy);
        toast("Stored access token cleared", 2200, "warn");
        closeAuthModal();
        connectTelemetryWS();
      } catch (err) {
        showAuthError("Cannot clear — this Hub still requires a token.");
      }
      const input = $("auth-token-input");
      if (input) input.value = state.authToken || "";
    });
  }

  updateTokenButton();

  // Top Bar Accessibility Toggles
  $("btn-large-text").addEventListener("click", (e) => {
    state.largeCaptions = !state.largeCaptions;
    document.body.classList.toggle("large-captions", state.largeCaptions);
    e.currentTarget.classList.toggle("active", state.largeCaptions);
    e.currentTarget.setAttribute("aria-pressed", state.largeCaptions ? "true" : "false");
    toast(state.largeCaptions ? "Large Accessibility Captions ON" : "Standard Caption Size");
  });

  $("btn-strobe-toggle").addEventListener("click", (e) => {
    state.strobeEnabled = !state.strobeEnabled;
    e.currentTarget.classList.toggle("active", state.strobeEnabled);
    e.currentTarget.setAttribute("aria-pressed", state.strobeEnabled ? "true" : "false");
    toast(state.strobeEnabled ? "Visual Hazard Strobe ARMED" : "Visual Hazard Strobe OFF");
  });

  $("btn-sfx-toggle").addEventListener("click", (e) => {
    state.sfxEnabled = !state.sfxEnabled;
    e.currentTarget.classList.toggle("active", state.sfxEnabled);
    e.currentTarget.setAttribute("aria-pressed", state.sfxEnabled ? "true" : "false");
  });

  // Model Switcher
  $("model-selector").addEventListener("change", async (e) => {
    const model = e.target.value;
    try {
      const res = await apiFetch("/api/config/model", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model }),
      });
      if (!res.ok) throw new Error(await readErrorDetail(res));
      const data = await res.json();
      toast(`Neural Core switched → ${data.model || model}`, 2600, "ok");
      logEvent(`Model switched to ${data.model || model} (${String(data.tier || "").toUpperCase()})`, "ok");
      sfx.click();
      loadPolicyStatus();
    } catch (err) {
      toast(`Model switch failed: ${err.message}`, 4200, "error");
      logEvent(`Model switch failed: ${err.message}`, "alert");
    }
  });

  // Clock
  setInterval(() => {
    $("hud-clock").textContent = new Date().toTimeString().slice(0, 8);
  }, 1000);

  // ── Provider Catalog, Policy Status & Adaptive Learning ───────────────────
  function renderModelSelector(activeModel, allowedModels) {
    const select = $("model-selector");
    if (!select) return;
    const catalog = Array.isArray(state.modelsCatalog) ? state.modelsCatalog : [];
    const allowed = Array.isArray(allowedModels) && allowedModels.length ? new Set(allowedModels) : null;
    let entries = catalog.filter((m) => !allowed || allowed.has(m.id));
    if (!entries.length && catalog.length) entries = catalog.slice();
    if (!entries.length) return;
    const current = activeModel || select.value;
    select.innerHTML = "";
    entries.forEach((m) => {
      const opt = document.createElement("option");
      opt.value = m.id;
      const provider = m.provider ? ` · ${String(m.provider).toUpperCase()}` : "";
      opt.textContent = `${String(m.label || m.id).toUpperCase()}${provider}`;
      opt.title = m.description || m.id;
      select.appendChild(opt);
    });
    if (entries.some((m) => m.id === current)) select.value = current;
    else select.value = entries[0].id;
  }

  function updateProviderBadge(policy = {}) {
    const badge = $("provider-badge");
    if (!badge) return;
    const provider = String(policy.active_provider || policy.default_provider || "").toLowerCase();
    badge.classList.remove("provider-deepseek", "provider-gemini", "provider-offline");
    if (provider === "deepseek") {
      badge.textContent = "DEEPSEEK";
      badge.classList.add("provider-deepseek");
    } else if (provider === "gemini") {
      badge.textContent = "GEMINI";
      badge.classList.add("provider-gemini");
    } else if (provider) {
      badge.textContent = provider.toUpperCase();
    } else {
      badge.textContent = "--";
      badge.classList.add("provider-offline");
    }
    const activeModel = policy.active_model || policy.default_model || "";
    badge.title = `${provider ? provider.toUpperCase() : "UNKNOWN"} route${activeModel ? " · " + activeModel : ""}`
      + (policy.preferred_provider ? ` (preference: ${String(policy.preferred_provider).toUpperCase()})` : "");
    renderProviderRouting(policy);
  }

  function renderProviderRouting(policy = {}) {
    if (!policy || !Object.keys(policy).length) return;
    const pref = String(policy.preferred_provider || "auto").toUpperCase();
    const defaultProvider = String(policy.default_provider || "--").toUpperCase();
    const activeProvider = String(policy.active_provider || "--").toUpperCase();
    const activeModel = policy.active_model || "--";
    const activeTier = String(policy.active_tier || "--").toUpperCase();
    const dot = $("provider-status-dot");
    if (dot) dot.textContent = `PREF: ${pref}`;
    const summary = $("provider-summary");
    if (summary) {
      summary.textContent =
        `PREFERENCE   : ${pref}\n` +
        `DEFAULT      : ${defaultProvider}\n` +
        `ACTIVE       : ${activeModel} (${activeProvider} // ${activeTier})\n` +
        `DEEPSEEK DEF : ${policy.deepseek_default ? "YES" : "NO"}  (fallback ${policy.default_deepseek_model || "deepseek-v4.1-flash-free"})\n` +
        `GEMINI DEF   : ${policy.default_model || "gemini-3.5-flash-lite"}\n` +
        `AUTH         : ${policy.auth_enabled ? "NOVA_ACCESS_TOKEN REQUIRED" : "LOCAL OPEN"}`;
    }
    const tierBox = $("tier-route-list");
    if (tierBox) {
      const routes = policy.tier_routes || {};
      const tiers = Object.keys(routes);
      if (!tiers.length) {
        tierBox.innerHTML = `<div class="muted" style="font-size:12px;">No tier routes reported.</div>`;
      } else {
        tierBox.innerHTML = tiers.map((tier) => {
          const providers = routes[tier] || {};
          const entries = Object.entries(providers);
          return entries.map(([prov, model]) => `
            <div class="tier-route-row">
              <span class="tier-name">${escapeHtml(tier.toUpperCase())}</span>
              <span class="tier-model">${escapeHtml(model)}</span>
              <span class="tier-provider">${escapeHtml(prov.toUpperCase())}</span>
            </div>
          `).join("");
        }).join("");
      }
    }
  }

  function applyPolicy(policy) {
    if (!policy) return;
    state.policy = policy;
    updateProviderBadge(policy);
    renderModelSelector(policy.active_model, policy.allowed_models);
    const authBadge = $("compliance-auth-badge");
    if (authBadge) authBadge.textContent = policy.auth_enabled ? "AUTH: TOKEN REQUIRED" : "AUTH: LOCAL OPEN";
    updateTokenButton();
  }

  async function loadComplianceStats(policy) {
    const statsEl = $("compliance-stats");
    if (!statsEl) return;
    try {
      const [memRes, misRes] = await Promise.all([
        apiFetch("/api/memory/stats"),
        apiFetch("/api/missions?status=all"),
      ]);
      const mem = memRes.ok ? await memRes.json() : {};
      const mis = misRes.ok ? await misRes.json() : {};
      const missions = mis.missions || [];
      const activeCount = missions.filter((m) => m.status === "active").length;
      statsEl.textContent =
        `EPISODIC MEMORIES : ${mem.total_episodes ?? 0} (pinned ${mem.pinned_episodes ?? 0}, high urgency ${mem.high_urgency_events ?? 0})\n` +
        `MISSIONS ACTIVE   : ${activeCount} / ${missions.length} total\n` +
        `MEMORY ENGINE     : ${String(mem.engine || "--").toUpperCase()}\n` +
        `PURGE TARGETS     : memory vault, missions, learning state, legacy JSON`;
      if (policy) {
        statsEl.textContent += `\nAUTH MODE         : ${policy.auth_enabled ? "NOVA_ACCESS_TOKEN" : "OPEN (localhost)"}`;
      }
    } catch (err) {
      if (!err.authFailure) statsEl.textContent = `Stats unavailable: ${err.message}`;
    }
  }

  async function loadPolicyStatus() {
    try {
      const res = await apiFetch("/api/policy/status");
      if (!res.ok) throw new Error(await readErrorDetail(res));
      const policy = await res.json();
      applyPolicy(policy);
      await loadComplianceStats(policy);
    } catch (err) {
      if (!err.authFailure) logEvent(`Policy status unavailable: ${err.message}`, "warn");
    }
  }

  function renderLearningSnapshot(snap) {
    const data = snap || {};
    const corrections = data.corrections && typeof data.corrections === "object" ? data.corrections : {};
    const feedback = data.feedback && typeof data.feedback === "object" ? data.feedback : {};
    const useful = Number(feedback.useful || 0);
    const dismissed = Number(feedback.dismissed || 0);
    const badge = $("learning-feedback-badge");
    if (badge) badge.textContent = `FEEDBACK ${useful}/${dismissed}`;
    const counts = $("learning-feedback-counts");
    if (counts) counts.textContent = `USEFUL ${useful} • DISMISSED ${dismissed}`;

    const corrBox = $("corrections-list");
    if (corrBox) {
      const entries = Object.entries(corrections);
      corrBox.innerHTML = entries.length
        ? entries.map(([wrong, correct]) => `
            <div class="lexicon-row">
              <span><span class="lex-wrong">${escapeHtml(wrong)}</span> <span class="lex-arrow">→</span> <span class="lex-correct">${escapeHtml(correct)}</span></span>
            </div>
          `).join("")
        : `<div class="muted">No corrections taught yet.</div>`;
    }

    const priorityBox = $("alert-priority-list");
    if (priorityBox) {
      const priorities = data.alert_priority && typeof data.alert_priority === "object" ? data.alert_priority : {};
      const entries = Object.entries(priorities);
      priorityBox.innerHTML = entries.length
        ? entries.map(([key, value]) => {
            const rendered = value && typeof value === "object" ? JSON.stringify(value) : String(value);
            return `<div class="lexicon-row"><span>${escapeHtml(key)}</span><span class="mono" style="color:#cffaff;">${escapeHtml(rendered)}</span></div>`;
          }).join("")
        : `<div class="muted">No alert feedback recorded yet.</div>`;
    }
  }

  async function loadLearning() {
    try {
      const res = await apiFetch("/api/learn/snapshot");
      if (!res.ok) throw new Error(await readErrorDetail(res));
      renderLearningSnapshot(await res.json());
    } catch (err) {
      if (!err.authFailure) {
        logEvent(`Learning sync failed: ${err.message}`, "warn");
      }
    }
  }

  function refreshDeckData() {
    loadPolicyStatus();
    loadMissions();
    loadTelemetrySnapshot();
    loadLearning();
    if (state.activeView === "memory") loadMemoryVault();
  }

  // Learning view controls
  const correctionForm = $("correction-form");
  if (correctionForm) {
    correctionForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const wrong = ($("correction-wrong").value || "").trim();
      const correct = ($("correction-correct").value || "").trim();
      if (!wrong || !correct) {
        toast("Enter both the heard term and the preferred term", 2600, "warn");
        return;
      }
      const saveBtn = $("btn-save-correction");
      if (saveBtn) saveBtn.disabled = true;
      try {
        const res = await apiFetch("/api/learn/correction", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ wrong, correct }),
        });
        if (!res.ok) throw new Error(await readErrorDetail(res));
        $("correction-wrong").value = "";
        $("correction-correct").value = "";
        toast(`Learned correction: ${wrong} → ${correct}`, 2800, "ok");
        logEvent(`Learned personal lexicon correction: ${wrong} → ${correct}`, "ok");
        sfx.decoded();
        loadLearning();
      } catch (err) {
        if (!err.authFailure) {
          toast(`Correction failed: ${err.message}`, 4200, "error");
          logEvent(`Correction failed: ${err.message}`, "alert");
        }
      } finally {
        if (saveBtn) saveBtn.disabled = false;
      }
    });
  }

  async function sendAlertFeedback(signal) {
    const payload = { signal };
    if (state.lastAlertId) payload.alert_id = state.lastAlertId;
    try {
      const res = await apiFetch("/api/learn/feedback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) throw new Error(await readErrorDetail(res));
      toast(`Feedback recorded: ${signal.toUpperCase()}`, 2200, "ok");
      logEvent(`Alert feedback recorded: ${signal.toUpperCase()}${state.lastAlertId ? " (" + state.lastAlertId + ")" : ""}`, "ok");
      loadLearning();
    } catch (err) {
      if (!err.authFailure) toast(`Feedback failed: ${err.message}`, 4200, "error");
    }
  }
  const fbUseful = $("btn-feedback-useful");
  if (fbUseful) fbUseful.addEventListener("click", () => sendAlertFeedback("useful"));
  const fbDismissed = $("btn-feedback-dismissed");
  if (fbDismissed) fbDismissed.addEventListener("click", () => sendAlertFeedback("dismissed"));
  const refreshLearningBtn = $("btn-refresh-learning");
  if (refreshLearningBtn) refreshLearningBtn.addEventListener("click", () => { loadLearning(); loadPolicyStatus(); });

  // Privacy purge (two-step confirmation; POST body uses literal confirm:true)
  function setPurgeArmed(armed) {
    state.purgeArmed = !!armed;
    const row = $("purge-confirm-row");
    const armBtn = $("btn-purge-arm");
    if (row) row.classList.toggle("hidden", !state.purgeArmed);
    if (armBtn) armBtn.classList.toggle("hidden", state.purgeArmed);
  }
  const purgeArmBtn = $("btn-purge-arm");
  if (purgeArmBtn) purgeArmBtn.addEventListener("click", () => {
    setPurgeArmed(true);
    logEvent("Privacy purge armed — awaiting confirmation", "warn");
    sfx.alert();
  });
  const purgeCancelBtn = $("btn-purge-cancel");
  if (purgeCancelBtn) purgeCancelBtn.addEventListener("click", () => {
    setPurgeArmed(false);
    logEvent("Privacy purge cancelled", "info");
  });
  const purgeConfirmBtn = $("btn-purge-confirm");
  if (purgeConfirmBtn) {
    purgeConfirmBtn.addEventListener("click", async () => {
      purgeConfirmBtn.disabled = true;
      try {
        const res = await apiFetch("/api/compliance/purge", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ confirm: true }),
        });
        if (!res.ok) throw new Error(await readErrorDetail(res));
        const data = await res.json();
        setPurgeArmed(false);
        toast(`Privacy purge complete — ${data.episodes_deleted || 0} memories, ${data.missions_deleted || 0} missions wiped`, 3600, "ok");
        logEvent(`Privacy purge complete: ${data.episodes_deleted || 0} episodes, ${data.missions_deleted || 0} missions deleted`, "ok");
        if (state.selectedNode) { state.selectedNode = null; $("graph-inspector").classList.add("hidden"); }
        refreshDeckData();
        if (state.activeView === "memory") loadMemoryVault();
      } catch (err) {
        if (!err.authFailure) {
          toast(`Purge failed: ${err.message}`, 4200, "error");
          logEvent(`Purge failed: ${err.message}`, "alert");
        }
      } finally {
        purgeConfirmBtn.disabled = false;
      }
    });
  }

  // ── WebSocket 1: Live Telemetry & Cross-Spoke Event Bus ───────────────────
  function connectTelemetryWS() {
    if (state.wsReconnectTimer) {
      clearTimeout(state.wsReconnectTimer);
      state.wsReconnectTimer = null;
    }
    if (state.wsTelemetry) {
      const old = state.wsTelemetry;
      state.wsTelemetry = null;
      try { old.onclose = null; old.onerror = null; old.close(); } catch {}
    }
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const wsUrl = withTokenQuery(`${proto}://${location.host}/ws/telemetry?name=HOLODECK+COMMAND`);
    let ws;
    try {
      ws = new WebSocket(wsUrl);
    } catch (err) {
      setConnBadge("offline", "RECONNECTING");
      state.wsReconnectTimer = setTimeout(connectTelemetryWS, 2500);
      return;
    }
    state.wsTelemetry = ws;
    setConnBadge("connecting", "LINKING");

    ws.onopen = () => {
      if (state.wsTelemetry !== ws) return;
      state.wsReconnectAttempts = 0;
      state.authRequired = false;
      setConnBadge("", "NEURAL LINK ONLINE");
      updateTokenButton();
      logEvent("Connected to N.O.V.A. Hyperion Telemetry Bus", "ok");
      loadPolicyStatus();
    };

    ws.onmessage = (ev) => {
      if (state.wsTelemetry !== ws) return;
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "telemetry") {
          updateTelemetryUI(msg.data, msg.spokes || []);
        } else if (msg.type === "mesh_update") {
          renderSpokes(msg.spokes || []);
        } else if (msg.type === "core_state") {
          setCoreState(msg.state, `SPOKE ${msg.source || ""} ${msg.state.toUpperCase()}`);
        } else if (msg.type === "decode_broadcast") {
          renderDecodeResult(msg.payload);
          loadMissions();
        } else if (msg.type === "vision_broadcast") {
          renderVisionResult(msg.payload);
          loadMissions();
        } else if (msg.type === "hazard_alert") {
          if (msg.alert_id) state.lastAlertId = msg.alert_id;
          const tags = (msg.hazards || []).join(", ").toUpperCase();
          triggerHazardStrobe(`ALERT [${msg.urgency_score}/100] ${tags}: ${msg.summary || ""}`);
          logEvent(`HAZARD ALERT (${msg.urgency_score}): ${tags}`, "alert");
        } else if (msg.type === "spoke_command") {
          logEvent(`Spoke command dispatched: ${msg.command.toUpperCase()}`, "warn");
          if (msg.command === "flash_alert") {
            triggerHazardStrobe("VISUAL ALERT SIGNAL RECEIVED FROM MESH");
          }
        } else if (msg.type === "command_confirmation_request") {
          showPolicyConfirm(msg.command, "HIGH-IMPACT VOICE COMMAND");
          logEvent(`Policy gate held command: ${(msg.command || "").toUpperCase()}`, "warn");
        } else if (msg.type === "model_changed") {
          $("model-selector").value = msg.model;
          loadPolicyStatus();
        } else if (msg.type === "mission_added" || msg.type === "mission_updated") {
          loadMissions();
        } else if (msg.type === "vault_purged") {
          logEvent("Vault purge broadcast received", "warn");
          loadMissions();
          loadLearning();
        }
      } catch {}
    };

    ws.onerror = () => {};

    ws.onclose = (ev) => {
      if (state.wsTelemetry !== ws) return;
      state.wsTelemetry = null;
      if (ev && ev.code === 1008) {
        // Unauthorized WebSocket close: prompt for token instead of hammering.
        handleAuthRequired("WebSocket rejected — enter a valid NOVA_ACCESS_TOKEN.");
        return;
      }
      setConnBadge("offline", "RECONNECTING");
      logEvent("Telemetry link lost — reconnecting", "warn");
      const delay = Math.min(12000, 1500 * Math.pow(1.6, state.wsReconnectAttempts++));
      state.wsReconnectTimer = setTimeout(connectTelemetryWS, delay);
    };
  }

  function updateTelemetryUI(data, spokes) {
    if (!data) return;
    $("hdr-sys").textContent = `${data.cpu_percent}% / ${data.ram_percent}%`;
    $("hdr-latency").textContent = data.avg_latency_ms ? `${data.avg_latency_ms} ms` : "-- ms";
    $("hdr-spokes").textContent = `${spokes.length || data.connected_spokes} ONLINE`;

    $("stat-cpu").textContent = `${data.cpu_percent}%`;
    $("stat-ram").textContent = `${data.ram_percent}%`;
    $("stat-decodes").textContent = data.total_decodes;
    $("stat-vision").textContent = data.total_vision_scans;
    $("stat-avg-lat").textContent = data.avg_latency_ms ? `${data.avg_latency_ms} ms` : "-- ms";
    $("stat-mem-engine").textContent = (data.memory_engine || "SQLITE-VECTOR").toUpperCase();
    $("host-os-badge").textContent = (data.host_os || "HUB").toUpperCase();

    window.NovaCanvas.drawLatencySparkline($("latency-sparkline"), data.latency_history || []);
    if (spokes.length) renderSpokes(spokes);
  }

  function renderSpokes(spokes) {
    $("mesh-node-count").textContent = `${spokes.length} ACTIVE`;
    $("hdr-spokes").textContent = `${spokes.length} ONLINE`;
    const list = $("spoke-list");
    list.innerHTML = "";
    if (!spokes.length) {
      list.innerHTML = `<div class="muted" style="padding:12px;">No external spokes connected yet.</div>`;
      return;
    }
    spokes.forEach((s) => {
      const el = document.createElement("div");
      el.className = "spoke-card";
      el.innerHTML = `
        <div>
          <div class="spoke-name">${escapeHtml(s.name)} <span class="pill-tag" style="margin-left:6px;">${escapeHtml(s.platform.toUpperCase())}</span></div>
          <div class="spoke-meta mono">${escapeHtml(s.spoke_id)} • CAPS: ${(s.capabilities || []).join(", ")}</div>
        </div>
        <span class="pill-tag mono">${escapeHtml((s.state || "online").toUpperCase())}</span>
      `;
      list.appendChild(el);
    });
  }

  // ── Audio Capture Engine (16kHz PCM + Real-Time FFT + Auto-VAD) ───────────
  function downsampleTo16kPCM(float32Buffer, inputRate) {
    const ratio = inputRate / 16000;
    const outLen = Math.floor(float32Buffer.length / ratio);
    const pcm = new Int16Array(outLen);
    for (let i = 0; i < outLen; i++) {
      const s = Math.max(-1, Math.min(1, float32Buffer[Math.floor(i * ratio)]));
      pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    return pcm;
  }

  function encodeWavFromInt16(chunks, sampleRate = 16000) {
    const totalSamples = chunks.reduce((acc, c) => acc + c.length, 0);
    const buffer = new ArrayBuffer(44 + totalSamples * 2);
    const view = new DataView(buffer);
    const writeStr = (off, str) => { for (let i = 0; i < str.length; i++) view.setUint8(off + i, str.charCodeAt(i)); };

    writeStr(0, "RIFF");
    view.setUint32(4, 36 + totalSamples * 2, true);
    writeStr(8, "WAVE");
    writeStr(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, sampleRate, true);
    view.setUint32(28, sampleRate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, "data");
    view.setUint32(40, totalSamples * 2, true);

    let offset = 44;
    for (const chunk of chunks) {
      for (let i = 0; i < chunk.length; i++, offset += 2) {
        view.setInt16(offset, chunk[i], true);
      }
    }
    return new Blob([buffer], { type: "audio/wav" });
  }

  async function ensureAudioPipeline() {
    if (state.mediaStream && state.audioCtx) return;
    state.mediaStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    state.audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    const src = state.audioCtx.createMediaStreamSource(state.mediaStream);
    state.analyser = state.audioCtx.createAnalyser();
    state.analyser.fftSize = 256;
    state.fftData = new Uint8Array(state.analyser.frequencyBinCount);

    state.processor = state.audioCtx.createScriptProcessor(4096, 1, 1);
    src.connect(state.analyser);
    state.analyser.connect(state.processor);
    state.processor.connect(state.audioCtx.destination);

    state.processor.onaudioprocess = (ev) => {
      const input = ev.inputBuffer.getChannelData(0);
      // Compute RMS dB
      let sumSq = 0;
      for (let i = 0; i < input.length; i++) sumSq += input[i] * input[i];
      const rms = Math.sqrt(sumSq / input.length);
      const db = Math.max(-60, Math.round(20 * Math.log10(rms + 1e-6)));
      $("audio-db-readout").textContent = `${db} dB`;

      if (state.recording || state.vadEnabled) {
        state.analyser.getByteFrequencyData(state.fftData);
        coreRenderer.setAudioSpectrum(Math.min(1, rms * 6.5), state.fftData);
      }

      if (state.recording) {
        state.pcmChunks.push(downsampleTo16kPCM(input, state.audioCtx.sampleRate));
      } else if (state.vadEnabled) {
        const SPEECH_THRESH = 0.022;
        if (rms > SPEECH_THRESH) {
          if (!state.vadSpeaking) {
            state.vadSpeaking = true;
            state.pcmChunks = [];
            setCoreState("listening", "AUTO-VAD DETECTED SPEECH");
          }
          state.pcmChunks.push(downsampleTo16kPCM(input, state.audioCtx.sampleRate));
          clearTimeout(state.vadSilenceTimer);
          state.vadSilenceTimer = setTimeout(() => {
            if (state.vadSpeaking && state.pcmChunks.length >= 3) {
              const captured = state.pcmChunks.slice();
              state.pcmChunks = [];
              state.vadSpeaking = false;
              const wav = encodeWavFromInt16(captured, 16000);
              submitAudioBlob(wav, "vad-sentry.wav", "web-vad");
            } else {
              state.vadSpeaking = false;
              state.pcmChunks = [];
            }
          }, 1250);
        } else if (state.vadSpeaking) {
          state.pcmChunks.push(downsampleTo16kPCM(input, state.audioCtx.sampleRate));
        }
      }
    };
  }

  async function toggleManualMic() {
    if (!state.recording) {
      try {
        await ensureAudioPipeline();
        if (state.audioCtx.state === "suspended") await state.audioCtx.resume();
        state.pcmChunks = [];
        state.recording = true;
        sfx.micOn();
        $("btn-mic-toggle").classList.add("recording");
        $("mic-btn-label").textContent = "STOP & DECODE";
        setCoreState("listening", "CAPTURING 16KHZ ACOUSTIC STREAM");
        logEvent("Neural microphone engaged");
      } catch (err) {
        toast(`Microphone error: ${err.message}`, 4200, "error");
        logEvent(`Mic permission denied: ${err.message}`, "alert");
      }
    } else {
      state.recording = false;
      sfx.micOff();
      $("btn-mic-toggle").classList.remove("recording");
      $("mic-btn-label").textContent = "ENGAGE NEURAL MIC";

      if (!state.pcmChunks.length) {
        setCoreState("idle", "NO AUDIO CAPTURED");
        return;
      }
      const wavBlob = encodeWavFromInt16(state.pcmChunks, 16000);
      state.pcmChunks = [];
      await submitAudioBlob(wavBlob, "neural_mic.wav", "web-hud");
    }
  }

  $("btn-mic-toggle").addEventListener("click", toggleManualMic);

  $("btn-vad-toggle").addEventListener("click", async (e) => {
    if (!state.vadEnabled) {
      try {
        await ensureAudioPipeline();
        if (state.audioCtx.state === "suspended") await state.audioCtx.resume();
        state.vadEnabled = true;
        e.currentTarget.classList.add("active");
        e.currentTarget.textContent = "AUTO-VAD: ARMED";
        setCoreState("calm", "AUTO-VAD HANDS-FREE SENTRY ACTIVE");
        logEvent("Auto-VAD continuous acoustic sentry armed", "ok");
        toast("Auto-VAD Armed — speak anytime!");
      } catch (err) {
        toast(`Mic access required for Auto-VAD: ${err.message}`, 4200, "error");
      }
    } else {
      state.vadEnabled = false;
      state.vadSpeaking = false;
      clearTimeout(state.vadSilenceTimer);
      e.currentTarget.classList.remove("active");
      e.currentTarget.textContent = "AUTO-VAD: OFF";
      setCoreState("idle", "READY FOR AUDIO STREAM");
      logEvent("Auto-VAD sentry disarmed");
    }
  });

  async function submitAudioBlob(blob, filename = "audio.wav", platform = "web-hud") {
    setCoreState("thinking", "NEURAL CORTEX DECODING...");
    const form = new FormData();
    form.append("file", blob, filename);
    form.append("platform", platform);
    form.append("model", $("model-selector").value);

    try {
      const res = await apiFetch("/api/decode?response_format=json", { method: "POST", body: form });
      if (!res.ok) throw new Error(await readErrorDetail(res));
      const data = await res.json();
      renderDecodeResult(data);
      sfx.decoded();
      loadMissions();
    } catch (err) {
      setCoreState("alert", "DECODE ERROR");
      toast(`Decode failed: ${err.message}`, 4200, "error");
      logEvent(`Audio decode error: ${err.message}`, "alert");
    }
  }

  // Audio File Upload & Drag-and-Drop
  $("audio-file-input").addEventListener("change", (e) => {
    const file = e.target.files[0];
    if (file) submitAudioBlob(file, file.name, "file-upload");
    e.target.value = "";
  });

  const dz = $("audio-dropzone");
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("dragover"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("dragover");
    const file = e.dataTransfer.files[0];
    if (file) submitAudioBlob(file, file.name, "file-drop");
  });

  // Render Enriched v5.0 Decode Output
  function renderDecodeResult(data) {
    if (!data) return;
    state.lastTranscript = data.roman_urdu_transcript || "";
    setCoreState(data.robot_state || "happy", `${(data.model_used || "").toUpperCase()} • ${data.latency_ms}ms`);

    $("live-transcript-box").textContent = data.roman_urdu_transcript || "(No speech detected)";
    $("hdr-latency").textContent = `${data.latency_ms} ms`;

    // English translation mirror
    const engBox = $("english-translation-box");
    if (data.english_translation) {
      $("english-translation-text").textContent = data.english_translation;
      engBox.classList.remove("hidden");
    } else {
      engBox.classList.add("hidden");
    }

    // Speaker profile & confidence
    const sp = data.speaker_profile || {};
    $("speaker-badge").textContent = `TONE: ${(sp.tone || "neutral").toUpperCase()} • ${(sp.intent || "speech").toUpperCase()}`;
    $("confidence-badge").textContent = `CONF: ${Math.round((data.confidence || 0.9) * 100)}%`;

    // Urgency bar
    const urg = Math.max(0, Math.min(100, Number(data.urgency_score || 0)));
    $("urgency-value").textContent = `${urg} / 100`;
    $("urgency-bar").style.width = `${urg}%`;

    // Environmental Sound Event Radar
    const hazardWords = new Set(["siren", "alarm", "fire_alarm", "smoke_alarm", "scream", "crash", "doorbell", "knocking", "crying"]);
    const soundBox = $("sound-event-chips");
    const sounds = data.sound_events && data.sound_events.length ? data.sound_events : ["speech"];
    soundBox.innerHTML = sounds
      .map((s) => {
        const isHaz = hazardWords.has(s.toLowerCase().replace(/\s+/g, "_"));
        return `<span class="chip ${isHaz ? "chip-hazard" : ""}">${escapeHtml(s.toUpperCase())}</span>`;
      })
      .join("");

    // Aasan Khulasa
    const kList = $("khulasa-list");
    kList.innerHTML = (data.aasan_khulasa || [])
      .map((b) => `<li>${escapeHtml(b)}</li>`)
      .join("") || `<li class="muted">No action bullets extracted.</li>`;

    // Entities
    const entBox = $("entity-chips");
    const ents = data.entities || [];
    entBox.innerHTML = ents.length
      ? ents.map((e) => `<span class="chip chip-entity">${escapeHtml((e.category || "ITEM").toUpperCase())}: ${escapeHtml(e.value)}</span>`).join("")
      : `<span class="chip chip-muted">NO NAMED ENTITIES</span>`;

    // Linked Memory
    const memBox = $("linked-memory-box");
    if (data.recalled_context && data.recalled_context.length) {
      const top = data.recalled_context[0];
      memBox.textContent = `LINKED MEMORY ↳ ${top.summary || (top.metadata && top.metadata.summary) || top.content}`;
      memBox.classList.remove("hidden");
    } else {
      memBox.classList.add("hidden");
    }

    // One-Tap Quick Replies
    if (data.suggested_replies && data.suggested_replies.length) {
      const row = $("quick-reply-chips");
      row.innerHTML = data.suggested_replies
        .map((r) => `<button class="reply-chip" data-text="${escapeAttr(r)}">${escapeHtml(r)}</button>`)
        .join("");
      row.querySelectorAll(".reply-chip").forEach((btn) =>
        btn.addEventListener("click", () => speakTextAloud(btn.dataset.text))
      );
    }

    logEvent(`Decoded [${data.latency_ms}ms | URG ${urg}]: "${(data.roman_urdu_transcript || "").slice(0, 56)}"`, urg >= 70 ? "alert" : "ok");
  }

  $("btn-copy-transcript").addEventListener("click", async () => {
    if (!state.lastTranscript) return;
    await navigator.clipboard.writeText(state.lastTranscript);
    toast("Roman Urdu transcript copied to clipboard");
    sfx.click();
  });

  // ── Two-Way Voice Synthesis (Gemini 3.8 TTS + Browser Fallback) ───────────
  async function speakTextAloud(text) {
    const clean = (text || "").trim();
    if (!clean) return;
    const voice = $("voice-selector").value;
    $("btn-speak").disabled = true;
    $("btn-speak").textContent = "SYNTHESIZING...";
    logEvent(`Synthesizing voice (${voice}): "${clean.slice(0, 48)}"`);

    try {
      const res = await apiFetch("/api/tts/speak", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: clean, voice, style: "clear, natural, and warm" }),
      });
      if (!res.ok) throw new Error(await readErrorDetail(res));
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const audio = new Audio(url);
      audio.onended = () => URL.revokeObjectURL(url);
      await audio.play();
      toast(`Spoken via Gemini 3.8 TTS (${voice})`);
      logEvent(`Voice broadcast completed (${voice})`, "ok");
    } catch {
      // Instant resilient browser Web Speech API fallback
      if ("speechSynthesis" in window) {
        const utt = new SpeechSynthesisUtterance(clean);
        utt.rate = 0.96;
        window.speechSynthesis.cancel();
        window.speechSynthesis.speak(utt);
        toast("Spoken via Local OS Voice Fallback");
        logEvent("Spoken via local WebSpeech fallback", "warn");
      } else {
        toast("TTS audio unavailable");
      }
    } finally {
      $("btn-speak").disabled = false;
      $("btn-speak").textContent = "SPEAK ALOUD";
    }
  }

  qsa(".reply-chip").forEach((b) => b.addEventListener("click", () => speakTextAloud(b.dataset.text)));

  $("tts-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const val = $("tts-input").value.trim();
    if (!val) return;
    speakTextAloud(val);
    $("tts-input").value = "";
  });

  // ── Optical Vision Cortex (Camera + Auto-Scan + File Upload) ──────────────
  $("btn-cam-toggle").addEventListener("click", async () => {
    const video = $("vision-video");
    const preview = $("vision-preview-img");
    if (!state.camStream) {
      try {
        state.camStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } });
        video.srcObject = state.camStream;
        video.classList.remove("hidden");
        preview.classList.add("hidden");
        $("btn-cam-toggle").textContent = "STOP CAMERA";
        $("btn-cam-toggle").classList.add("active");
        $("btn-cam-scan").disabled = false;
        $("btn-cam-auto").disabled = false;
        qs(".reticle-tag").textContent = "OPTICAL SENSOR // LIVE FEED LOCKED";
        logEvent("Optical Vision camera feed online", "ok");
      } catch (err) {
        toast(`Camera error: ${err.message}`, 4200, "error");
      }
    } else {
      state.camStream.getTracks().forEach((t) => t.stop());
      state.camStream = null;
      clearInterval(state.camAutoTimer);
      state.camAutoTimer = null;
      video.srcObject = null;
      $("btn-cam-toggle").textContent = "START CAMERA";
      $("btn-cam-toggle").classList.remove("active");
      $("btn-cam-scan").disabled = true;
      $("btn-cam-auto").disabled = true;
      $("btn-cam-auto").textContent = "AUTO: OFF";
      qs(".reticle-tag").textContent = "OPTICAL SENSOR // STANDBY";
    }
  });

  async function scanCameraFrame() {
    if (!state.camStream) return;
    const video = $("vision-video");
    const canvas = $("vision-capture-canvas");
    canvas.width = video.videoWidth || 640;
    canvas.height = video.videoHeight || 480;
    canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);
    canvas.toBlob((blob) => {
      if (blob) analyzeVisionBlob(blob, "camera_frame.jpg");
    }, "image/jpeg", 0.85);
  }

  $("btn-cam-scan").addEventListener("click", scanCameraFrame);

  $("btn-cam-auto").addEventListener("click", (e) => {
    if (state.camAutoTimer) {
      clearInterval(state.camAutoTimer);
      state.camAutoTimer = null;
      e.currentTarget.textContent = "AUTO: OFF";
      toast("Auto Optical Sentry stopped");
    } else {
      e.currentTarget.textContent = "AUTO: 8s";
      scanCameraFrame();
      state.camAutoTimer = setInterval(scanCameraFrame, 8000);
      toast("Auto Optical Sentry scanning every 8s");
    }
  });

  $("vision-file-input").addEventListener("change", (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const preview = $("vision-preview-img");
    preview.src = URL.createObjectURL(file);
    preview.classList.remove("hidden");
    $("vision-video").classList.add("hidden");
    qs(".reticle-tag").textContent = `OPTICAL TARGET // ${file.name.toUpperCase()}`;
    analyzeVisionBlob(file, file.name);
    e.target.value = "";
  });

  async function analyzeVisionBlob(blob, filename) {
    $("vision-scan-laser").classList.add("scanning");
    setCoreState("thinking", "OPTICAL CORTEX ANALYZING FRAME");
    const form = new FormData();
    form.append("file", blob, filename);
    form.append("prompt", $("vision-prompt-input").value.trim());
    form.append("model", $("model-selector").value);

    try {
      const res = await apiFetch("/api/vision/analyze", { method: "POST", body: form });
      if (!res.ok) throw new Error(await readErrorDetail(res));
      const data = await res.json();
      renderVisionResult(data);
      sfx.decoded();
      loadMissions();
    } catch (err) {
      toast(`Vision scan failed: ${err.message}`, 4200, "error");
      logEvent(`Vision scan error: ${err.message}`, "alert");
    } finally {
      $("vision-scan-laser").classList.remove("scanning");
      setCoreState("idle", "READY");
    }
  }

  function renderVisionResult(data) {
    if (!data) return;
    $("vision-latency").textContent = `${data.latency_ms} ms`;
    $("vision-summary-box").innerHTML = `
      <div>${escapeHtml(data.roman_urdu_summary || "")}</div>
      ${data.english_summary ? `<div style="margin-top:8px;font-size:13px;color:#9eb7e5;">${escapeHtml(data.english_summary)}</div>` : ""}
    `;
    $("vision-ocr-text").textContent = data.extracted_text || "No visible text detected.";
    $("vision-hazards").innerHTML = (data.hazards || [])
      .map((h) => `<span class="chip chip-hazard">HAZARD: ${escapeHtml(h)}</span>`)
      .join("");
    $("vision-objects").innerHTML = (data.detected_objects || []).length
      ? data.detected_objects.map((o) => `<span class="chip">${escapeHtml(o)}</span>`).join("")
      : `<span class="chip chip-muted">NO OBJECTS LISTED</span>`;
    $("vision-khulasa").innerHTML = (data.aasan_khulasa || [])
      .map((b) => `<li>${escapeHtml(b)}</li>`)
      .join("");
    logEvent(`Vision Cortex scan complete [${data.latency_ms}ms]`, "ok");
  }

  $("btn-copy-ocr").addEventListener("click", async () => {
    const txt = $("vision-ocr-text").textContent;
    await navigator.clipboard.writeText(txt);
    toast("OCR text copied");
  });

  // ── Neural Memory Constellation & Search ──────────────────────────────────
  async function loadMemoryVault(query = "") {
    try {
      const [graphRes, listRes] = await Promise.all([
        apiFetch("/api/memory/graph?limit=45"),
        query
          ? apiFetch(`/api/memory/search?q=${encodeURIComponent(query)}&limit=25`)
          : apiFetch("/api/memory/recent?limit=30"),
      ]);
      if (!graphRes.ok) throw new Error(await readErrorDetail(graphRes));
      if (!listRes.ok) throw new Error(await readErrorDetail(listRes));
      const graphData = await graphRes.json();
      const listData = await listRes.json();

      constellationRenderer.setData(graphData);
      $("graph-empty-hint").classList.toggle("hidden", (graphData.nodes || []).length > 0);

      const episodes = query ? listData.matches || [] : listData.episodes || [];
      $("memory-count-badge").textContent = `${episodes.length} NODES`;
      renderMemoryFeed(episodes);
    } catch (err) {
      logEvent(`Memory sync failed: ${err.message}`, "warn");
    }
  }

  function renderMemoryFeed(episodes) {
    const feed = $("memory-feed");
    if (!episodes.length) {
      feed.innerHTML = `<div class="muted" style="padding:14px;">No matching episodic memories found.</div>`;
      return;
    }
    feed.innerHTML = "";
    episodes.forEach((ep) => {
      const ts = ep.metadata && ep.metadata.timestamp ? new Date(ep.metadata.timestamp * 1000).toLocaleString() : "";
      const card = document.createElement("div");
      card.className = `mem-card ${ep.pinned ? "pinned" : ""}`;
      card.innerHTML = `
        <div class="mem-meta mono">
          <span>${escapeHtml((ep.source_type || "audio").toUpperCase())} • ${escapeHtml((ep.emotion_state || "neutral").toUpperCase())} • URG ${ep.urgency_score ?? 0}</span>
          <span>${escapeHtml(ts)}</span>
        </div>
        <div class="mem-text">${escapeHtml(ep.transcript || ep.content || "")}</div>
        ${ep.english_translation ? `<div class="mem-sub">${escapeHtml(ep.english_translation)}</div>` : ""}
        <div class="mem-actions">
          <button class="btn-mini act-speak">SPEAK</button>
          <button class="btn-mini act-pin">${ep.pinned ? "UNPIN" : "PIN"}</button>
          <button class="btn-mini btn-danger act-del">DELETE</button>
        </div>
      `;
      card.querySelector(".act-speak").addEventListener("click", () => speakTextAloud(ep.transcript || ep.summary));
      card.querySelector(".act-pin").addEventListener("click", () => togglePinEpisode(ep.id));
      card.querySelector(".act-del").addEventListener("click", () => deleteEpisode(ep.id));
      feed.appendChild(card);
    });
  }

  function showNodeInspector(node) {
    state.selectedNode = node;
    $("graph-inspector").classList.remove("hidden");
    $("inspector-title").textContent = `NODE // ${node.source_type.toUpperCase()} • URGENCY ${node.urgency_score}`;
    $("inspector-body").innerHTML = `
      <div style="font-weight:700;margin-bottom:4px;">${escapeHtml(node.transcript)}</div>
      ${node.english_translation ? `<div class="muted" style="margin-bottom:4px;">${escapeHtml(node.english_translation)}</div>` : ""}
      <div style="color:#00f0ff;font-size:12px;">${escapeHtml(node.summary)}</div>
    `;
    $("btn-inspector-pin").textContent = node.pinned ? "UNPIN" : "PIN";
  }

  async function togglePinEpisode(id) {
    try {
      const res = await apiFetch(`/api/memory/${id}/pin`, { method: "POST" });
      if (!res.ok) throw new Error(await readErrorDetail(res));
      loadMemoryVault($("memory-search-input").value.trim());
    } catch (err) {
      if (!err.authFailure) toast(`Pin failed: ${err.message}`, 3600, "error");
    }
  }
  async function deleteEpisode(id) {
    try {
      const res = await apiFetch(`/api/memory/${id}`, { method: "DELETE" });
      if (!res.ok) throw new Error(await readErrorDetail(res));
      if (state.selectedNode && state.selectedNode.id === id) {
        $("graph-inspector").classList.add("hidden");
        state.selectedNode = null;
      }
      loadMemoryVault($("memory-search-input").value.trim());
      toast("Memory episode purged", 2400, "ok");
    } catch (err) {
      if (!err.authFailure) toast(`Purge failed: ${err.message}`, 3600, "error");
    }
  }

  // Export vault via authenticated fetch → blob download (Bearer header works
  // even when NOVA_ACCESS_TOKEN is enabled; plain <a href> would 401).
  const exportBtn = $("btn-export-vault");
  if (exportBtn) {
    exportBtn.addEventListener("click", async () => {
      try {
        exportBtn.disabled = true;
        const res = await apiFetch("/api/memory/export");
        if (!res.ok) throw new Error(await readErrorDetail(res));
        const blob = await res.blob();
        const disposition = res.headers.get("Content-Disposition") || "";
        const match = /filename="([^"]+)"/.exec(disposition);
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = match ? match[1] : "nova_neural_vault_export.json";
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1500);
        toast("Vault export downloaded", 2400, "ok");
        logEvent("Neural memory vault exported", "ok");
      } catch (err) {
        if (!err.authFailure) {
          toast(`Export failed: ${err.message}`, 4200, "error");
          logEvent(`Export failed: ${err.message}`, "alert");
        }
      } finally {
        exportBtn.disabled = false;
      }
    });
  }

  $("btn-inspector-speak").addEventListener("click", () => state.selectedNode && speakTextAloud(state.selectedNode.transcript));
  $("btn-inspector-pin").addEventListener("click", () => state.selectedNode && togglePinEpisode(state.selectedNode.id));
  $("btn-inspector-delete").addEventListener("click", () => state.selectedNode && deleteEpisode(state.selectedNode.id));
  $("btn-refresh-graph").addEventListener("click", () => loadMemoryVault());
  $("btn-memory-clear").addEventListener("click", () => { $("memory-search-input").value = ""; loadMemoryVault(); });
  $("memory-search-form").addEventListener("submit", (e) => {
    e.preventDefault();
    loadMemoryVault($("memory-search-input").value.trim());
  });

  // ── Agent Command Terminal (SSE Streaming) ────────────────────────────────
  async function sendAgentCommand(promptText) {
    const clean = (promptText || "").trim();
    if (!clean) return;
    const streamEl = $("chat-stream");

    const userMsg = document.createElement("div");
    userMsg.className = "chat-msg user";
    userMsg.innerHTML = `<div class="chat-meta mono">OPERATOR // COMMAND</div><div class="chat-bubble">${escapeHtml(clean)}</div>`;
    streamEl.appendChild(userMsg);

    const botMsg = document.createElement("div");
    botMsg.className = "chat-msg assistant";
    botMsg.innerHTML = `<div class="chat-meta mono">N.O.V.A. HYPERION // PROCESSING...</div><div class="chat-bubble"></div>`;
    streamEl.appendChild(botMsg);
    streamEl.scrollTop = streamEl.scrollHeight;

    const bubble = botMsg.querySelector(".chat-bubble");
    const meta = botMsg.querySelector(".chat-meta");
    setCoreState("thinking", "AGENT REASONING...");
    $("btn-chat-send").disabled = true;

    let fullText = "";
    try {
      const res = await apiFetch("/api/agent/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message: clean,
          history: state.chatHistory,
          model: $("model-selector").value,
        }),
      });
      if (!res.ok) throw new Error(await readErrorDetail(res));
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const parts = buf.split("\n\n");
        buf = parts.pop() || "";
        for (const chunk of parts) {
          if (!chunk.startsWith("data:")) continue;
          const ev = JSON.parse(chunk.slice(5).trim());
          if (ev.type === "meta") {
            meta.textContent = `N.O.V.A. // RECALLED ${ev.recalled_count} MEMORIES • ${ev.active_missions} MISSIONS`;
          } else if (ev.type === "chunk") {
            fullText += ev.text;
            bubble.textContent = fullText;
            streamEl.scrollTop = streamEl.scrollHeight;
          } else if (ev.type === "done") {
            meta.textContent += ` • ${ev.latency_ms}ms`;
          } else if (ev.type === "error") {
            bubble.textContent = `Error: ${ev.detail}`;
          }
        }
      }
      state.chatHistory.push({ role: "user", text: clean }, { role: "assistant", text: fullText });
      if (state.chatHistory.length > 12) state.chatHistory = state.chatHistory.slice(-12);
      sfx.decoded();
    } catch (err) {
      bubble.textContent = `Transmission error: ${err.message}`;
    } finally {
      $("btn-chat-send").disabled = false;
      setCoreState("idle", "READY");
    }
  }

  $("chat-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const val = $("chat-input").value.trim();
    if (!val) return;
    $("chat-input").value = "";
    sendAgentCommand(val);
  });

  qsa(".preset-chip").forEach((c) => c.addEventListener("click", () => sendAgentCommand(c.dataset.prompt)));
  $("btn-clear-chat").addEventListener("click", () => {
    state.chatHistory = [];
    $("chat-stream").innerHTML = `
      <div class="chat-msg assistant">
        <div class="chat-meta mono">N.O.V.A. HYPERION // SESSION RESET</div>
        <div class="chat-bubble">Neural session reset. Ready for your next command!</div>
      </div>`;
  });

  // ── Tactical Mission Queue ────────────────────────────────────────────────
  async function loadMissions() {
    try {
      const res = await apiFetch("/api/missions?status=all");
      if (!res.ok) throw new Error(await readErrorDetail(res));
      const data = await res.json();
      const missions = data.missions || [];
      const activeCount = missions.filter((m) => m.status === "active").length;
      $("mission-active-count").textContent = activeCount;

      const list = $("mission-list");
      list.innerHTML = "";
      if (!missions.length) {
        list.innerHTML = `<div class="muted" style="font-size:12px;padding:8px;">No active missions. N.O.V.A. auto-extracts tasks from decoded speech!</div>`;
        return;
      }

      missions.slice(0, 25).forEach((m) => {
        const el = document.createElement("div");
        el.className = `mission-item prio-${m.priority} ${m.status === "completed" ? "completed" : ""}`;
        el.innerHTML = `
          <input type="checkbox" ${m.status === "completed" ? "checked" : ""} />
          <div class="mission-body">
            <div class="mission-title">${escapeHtml(m.title)}</div>
            <div class="mission-due mono">${escapeHtml(m.priority.toUpperCase())}${m.due_hint ? ` • ${escapeHtml(m.due_hint)}` : ""}</div>
          </div>
          <button class="btn-mini btn-danger" title="Remove">×</button>
        `;
        el.querySelector("input").addEventListener("change", async (ev) => {
          try {
            const res = await apiFetch(`/api/missions/${m.id}`, {
              method: "PATCH",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ status: ev.target.checked ? "completed" : "active" }),
            });
            if (!res.ok) throw new Error(await readErrorDetail(res));
            loadMissions();
          } catch (err) {
            if (!err.authFailure) toast(`Mission update failed: ${err.message}`, 3600, "error");
            loadMissions();
          }
        });
        el.querySelector("button").addEventListener("click", async () => {
          try {
            const res = await apiFetch(`/api/missions/${m.id}`, { method: "DELETE" });
            if (!res.ok) throw new Error(await readErrorDetail(res));
            loadMissions();
          } catch (err) {
            if (!err.authFailure) toast(`Mission delete failed: ${err.message}`, 3600, "error");
          }
        });
        list.appendChild(el);
      });
    } catch (err) {
      if (!err.authFailure) logEvent(`Mission sync failed: ${err.message}`, "warn");
    }
  }

  $("mission-add-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const title = $("mission-title-input").value.trim();
    if (!title) return;
    const priority = $("mission-priority-input").value;
    try {
      const res = await apiFetch("/api/missions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title, priority }),
      });
      if (!res.ok) throw new Error(await readErrorDetail(res));
      $("mission-title-input").value = "";
      loadMissions();
      toast("Mission added", 2000, "ok");
      sfx.click();
    } catch (err) {
      if (!err.authFailure) toast(`Mission add failed: ${err.message}`, 3600, "error");
    }
  });

  // ── Remote Spoke Command Dispatch ─────────────────────────────────────────
  async function dispatchSpokeCommand(cmd, confirmed = false) {
    try {
      const res = await apiFetch("/api/spokes/dispatch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ command: cmd, confirmed }),
      });
      if (!res.ok) {
        const errText = await readErrorDetail(res);
        toast(`Dispatch rejected: ${errText}`, 4200, "error");
        logEvent(`Dispatch rejected (${cmd}): ${errText}`, "alert");
        return;
      }
      const data = await res.json();
      if (data.status === "confirmation_required" && data.requires_confirmation) {
        showPolicyConfirm(cmd, "OPERATOR CONFIRMATION REQUIRED");
        logEvent(`Awaiting confirmation for gated command: ${cmd.toUpperCase()}`, "warn");
        return;
      }
      toast(`Dispatched ${cmd.toUpperCase()} → ${data.count} node(s)`, 2600, "ok");
      sfx.click();
      logEvent(`Dispatched ${cmd.toUpperCase()} to ${data.count} spoke(s)`, "ok");
    } catch (err) {
      if (!err.authFailure) toast(`Dispatch error: ${err.message}`, 4200, "error");
    }
  }

  qsa(".dispatch-btn").forEach((btn) => {
    btn.addEventListener("click", () => dispatchSpokeCommand(btn.dataset.cmd, false));
  });

  async function loadTelemetrySnapshot() {
    try {
      const res = await apiFetch("/api/telemetry");
      if (!res.ok) throw new Error(await readErrorDetail(res));
      const data = await res.json();
      updateTelemetryUI(data, data.spokes || []);
    } catch (err) {
      if (!err.authFailure) logEvent(`Telemetry snapshot failed: ${err.message}`, "warn");
    }
  }

  // ── Helpers ───────────────────────────────────────────────────────────────
  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }
  function escapeAttr(str) {
    return escapeHtml(str).replace(/'/g, "&#39;");
  }

  // ── Boot Sequence ─────────────────────────────────────────────────────────
  async function boot() {
    try {
      const res = await fetch("/health");
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const info = await res.json();
      state.modelsCatalog = Array.isArray(info.models) ? info.models : [];
      const pol = info.policy || {};
      applyPolicy(Object.assign({
        active_model: info.model,
        allowed_models: pol.allowed_models,
      }, pol));
      const provider = String(pol.active_provider || "unknown").toUpperCase();
      const authState = pol.auth_enabled ? "AUTH ON" : "AUTH OPEN";
      logEvent(
        `N.O.V.A. ${info.codename || "HYPERION"} v${info.version} initialized (${provider} · ${info.model} | ${authState})`,
        "ok"
      );
      if (pol.auth_enabled && !state.authToken) {
        state.authRequired = true;
        updateTokenButton();
        setConnBadge("offline", "AUTH REQUIRED");
        openAuthModal("This Hub has NOVA_ACCESS_TOKEN enabled. Enter your access token to unlock the Command Deck.");
        logEvent("Hub requires NOVA_ACCESS_TOKEN — authentication needed", "warn");
        return;
      }
    } catch (err) {
      logEvent(`Hub handshake pending: ${err.message}`, "warn");
      setConnBadge("offline", "HUB OFFLINE");
    }
    connectTelemetryWS();
    refreshDeckData();
  }

  boot();
})();
