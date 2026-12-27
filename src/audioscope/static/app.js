(() => {
  const $ = (id) => document.getElementById(id);

  // DOM refs
  const connDot = $("connDot");
  const statusReason = $("statusReason");
  const mRms = $("mRms");
  const mPeak = $("mPeak");
  const mClip = $("mClip");
  const mVpp = $("mVpp");
  const mFreq = $("mFreq");
  const mNote = $("mNote");

  const btnDcBlock = $("btnDcBlock");
  const btnPause = $("btnPause");
  const chkAutoAttach = $("chkAutoAttach");
  const rngThreshold = $("rngThreshold");
  const lblThreshold = $("lblThreshold");
  const btnRefresh = $("btnRefresh");
  const physicalList = $("physicalList");
  const monitorList = $("monitorList");
  const btnToggleMonitors = $("btnToggleMonitors");
  const monitorCaret = $("monitorCaret");
  const monitorCount = $("monitorCount");

  const trigBadge = $("trigBadge");
  const scopeHover = $("scopeHover");
  const fftHover = $("fftHover");
  const selTimebase = $("selTimebase");
  const selGain = $("selGain");
  const selTrigMode = $("selTrigMode");
  const btnSlope = $("btnSlope");
  const rngTrigLevel = $("rngTrigLevel");
  const lblTrigLevel = $("lblTrigLevel");

  const selFftSize = $("selFftSize");
  const selWindow = $("selWindow");
  const btnFftScale = $("btnFftScale");
  const btnPeakHold = $("btnPeakHold");
  const btnResetPeaks = $("btnResetPeaks");
  const rngSmooth = $("rngSmooth");

  const scopeCanvas = $("scopeCanvas");
  const fftCanvas = $("fftCanvas");
  const scopeCtx = scopeCanvas.getContext("2d");
  const fftCtx = fftCanvas.getContext("2d");

  // App state
  let ws = null;
  let state = {
    active_input_id: null,
    auto_attach: true,
    auto_threshold_db: -45,
    status_reason: "Connecting...",
    inputs: [],
    settings: {
      timebase_ms: 20,
      trigger_mode: "auto",
      trigger_slope: "rising",
      trigger_level: 0,
      fft_size: 4096,
      window_type: "hann",
      fft_smoothing: 0.44,
      dc_block: true,
      paused: false,
    },
  };

  let lastFrame = null;
  let gainMode = "1";
  let fftLogScale = true;
  let showPeakHold = true;
  let showMonitors = false;

  let scopeMouse = null;
  let fftMouse = null;

  const NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];
  function freqToNote(freq) {
    if (freq < 16 || freq > 20000) return "";
    const midi = 69 + 12 * Math.log2(freq / 440);
    const nearest = Math.round(midi);
    const name = NOTE_NAMES[((nearest % 12) + 12) % 12];
    const oct = Math.floor(nearest / 12) - 1;
    return `${name}${oct}`;
  }

  function send(payload) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(payload));
    }
  }

  function connect() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    ws = new WebSocket(`${proto}//${location.host}/ws`);
    connDot.className = "brand-dot";

    ws.onopen = () => {
      connDot.className = "brand-dot connected";
    };

    ws.onclose = () => {
      connDot.className = "brand-dot error";
      statusReason.textContent = "Reconnecting...";
      setTimeout(connect, 1200);
    };

    ws.onerror = () => {
      connDot.className = "brand-dot error";
    };

    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.type === "state") {
        state = msg;
        syncControlsFromState();
        renderInputs();
      } else if (msg.type === "meters") {
        updateMeters(msg.levels || {});
      } else if (msg.type === "frame") {
        lastFrame = msg;
        updateMetrics(msg);
      }
    };
  }

  function syncControlsFromState() {
    statusReason.textContent = state.status_reason || "Ready";
    chkAutoAttach.checked = !!state.auto_attach;
    rngThreshold.value = String(state.auto_threshold_db);
    lblThreshold.textContent = `${Math.round(state.auto_threshold_db)} dBFS`;

    const s = state.settings;
    selTimebase.value = String(Math.round(s.timebase_ms));
    selTrigMode.value = s.trigger_mode;
    btnSlope.textContent = s.trigger_slope === "rising" ? "↗ Rise" : "↘ Fall";
    rngTrigLevel.value = String(s.trigger_level);
    lblTrigLevel.textContent = Number(s.trigger_level).toFixed(2);
    selFftSize.value = String(s.fft_size);
    selWindow.value = s.window_type;
    rngSmooth.value = String(s.fft_smoothing);

    btnDcBlock.classList.toggle("active", !!s.dc_block);
    btnPause.textContent = s.paused ? "HOLD" : "RUN";
    btnPause.classList.toggle("paused", !!s.paused);
  }

  function dbToPercent(db) {
    return Math.max(0, Math.min(100, ((db + 80) / 80) * 100));
  }

  function buildInputCard(inp) {
    const isActive = inp.id === state.active_input_id;
    const card = document.createElement("div");
    card.className = "input-card";
    card.dataset.id = inp.id;
    if (isActive) card.classList.add("active");
    if (inp.availability === "unavailable") card.classList.add("unavailable");

    let badgeHtml = "";
    if (isActive) {
      badgeHtml = `<span class="badge badge-active">ACTIVE</span>`;
    } else if (inp.availability === "available") {
      badgeHtml = `<span class="badge badge-plugged">PLUGGED</span>`;
    } else if (inp.availability === "unknown") {
      badgeHtml = `<span class="badge badge-ready">READY</span>`;
    } else {
      badgeHtml = `<span class="badge badge-unplugged">UNPLUGGED</span>`;
    }

    const db = typeof inp.rms_db === "number" ? inp.rms_db : -100;
    const pct = dbToPercent(db);
    const dbText = db <= -95 ? "— dB" : `${db.toFixed(0)} dB`;

    card.innerHTML = `
      <div class="input-card-top">
        <span class="input-name" title="${inp.label}">${inp.label}</span>
        ${badgeHtml}
      </div>
      <div class="input-sub" title="${inp.sublabel}">${inp.group} · ${inp.sublabel}</div>
      <div class="meter-row">
        <div class="meter-track"><div class="meter-fill" style="width:${pct.toFixed(1)}%"></div></div>
        <span class="meter-db ${inp.signal_present ? "hot" : ""}">${dbText}</span>
      </div>
    `;

    card.addEventListener("click", () => {
      send({ action: "select_input", input_id: inp.id });
    });
    return card;
  }

  function renderInputs() {
    const physical = state.inputs.filter((i) => !i.is_monitor);
    const monitors = state.inputs.filter((i) => i.is_monitor);

    physicalList.innerHTML = "";
    if (physical.length === 0) {
      physicalList.innerHTML = `<div class="empty-msg">No physical audio inputs found.</div>`;
    } else {
      for (const inp of physical) {
        physicalList.appendChild(buildInputCard(inp));
      }
    }

    monitorCount.textContent = String(monitors.length);
    monitorList.innerHTML = "";
    for (const inp of monitors) {
      monitorList.appendChild(buildInputCard(inp));
    }
  }

  function updateMeters(levels) {
    document.querySelectorAll(".input-card").forEach((card) => {
      const info = levels[card.dataset.id];
      if (!info) return;
      const fill = card.querySelector(".meter-fill");
      const label = card.querySelector(".meter-db");
      if (fill) fill.style.width = `${dbToPercent(info.rms_db).toFixed(1)}%`;
      if (label) {
        label.textContent = info.rms_db <= -95 ? "— dB" : `${info.rms_db.toFixed(0)} dB`;
        label.classList.toggle("hot", !!info.signal_present);
      }
    });
  }

  function updateMetrics(frame) {
    const m = frame.metrics;
    mRms.textContent = `${m.rms_db.toFixed(1)} dB`;
    mPeak.textContent = `${m.peak_db.toFixed(1)} dB`;
    mClip.hidden = !m.clipping;
    mVpp.textContent = m.vpp.toFixed(3);
    if (m.dominant_freq >= 18 && m.dominant_db > -70) {
      mFreq.textContent =
        m.dominant_freq >= 1000
          ? `${(m.dominant_freq / 1000).toFixed(3)} kHz`
          : `${m.dominant_freq.toFixed(1)} Hz`;
      mNote.textContent = m.dominant_note;
    } else {
      mFreq.textContent = "— Hz";
      mNote.textContent = "—";
    }

    if (state.settings.trigger_mode === "free") {
      trigBadge.textContent = "FREE";
      trigBadge.className = "trig-badge";
    } else if (frame.triggered) {
      trigBadge.textContent = "TRIG";
      trigBadge.className = "trig-badge locked";
    } else {
      trigBadge.textContent = state.settings.trigger_mode === "normal" ? "WAIT" : "AUTO";
      trigBadge.className = "trig-badge";
    }
  }

  // Canvas sizing for crisp Retina rendering
  function resizeCanvas(canvas) {
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(1, Math.floor(rect.width * dpr));
    const h = Math.max(1, Math.floor(rect.height * dpr));
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
    return { w, h, dpr };
  }

  function drawScope() {
    const { w, h, dpr } = resizeCanvas(scopeCanvas);
    const ctx = scopeCtx;
    ctx.save();
    ctx.scale(dpr, dpr);
    const W = w / dpr;
    const H = h / dpr;

    const padL = 44;
    const padR = 14;
    const padT = 12;
    const padB = 22;
    const pw = Math.max(10, W - padL - padR);
    const ph = Math.max(10, H - padT - padB);

    ctx.fillStyle = "#070b10";
    ctx.fillRect(0, 0, W, H);

    // Graticule grid (10x8 divisions)
    ctx.strokeStyle = "#15202e";
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let i = 0; i <= 10; i++) {
      const x = Math.round(padL + (pw * i) / 10) + 0.5;
      ctx.moveTo(x, padT);
      ctx.lineTo(x, padT + ph);
    }
    for (let j = 0; j <= 8; j++) {
      const y = Math.round(padT + (ph * j) / 8) + 0.5;
      ctx.moveTo(padL, y);
      ctx.lineTo(padL + pw, y);
    }
    ctx.stroke();

    // Zero center line
    const midY = padT + ph / 2;
    ctx.strokeStyle = "#263a52";
    ctx.beginPath();
    ctx.moveTo(padL, midY);
    ctx.lineTo(padL + pw, midY);
    ctx.stroke();

    // Compute vertical gain
    let gain = 1.0;
    const wave = lastFrame ? lastFrame.waveform : null;
    if (gainMode === "auto" && wave && wave.length > 0) {
      let maxAbs = 0.005;
      for (let i = 0; i < wave.length; i++) {
        const a = Math.abs(wave[i]);
        if (a > maxAbs) maxAbs = a;
      }
      gain = Math.min(32, Math.max(0.5, 0.82 / maxAbs));
    } else {
      gain = parseFloat(gainMode) || 1.0;
    }

    // Axis labels
    ctx.fillStyle = "#6c8097";
    ctx.font = "10px JetBrains Mono, monospace";
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    const fullScale = 1.0 / gain;
    for (let j = 0; j <= 4; j++) {
      const val = fullScale * (1 - j * 0.5);
      const y = padT + (ph * j) / 4;
      ctx.fillText(val.toFixed(val < 0.1 ? 3 : 2), padL - 6, y);
    }

    const spanMs = lastFrame ? lastFrame.timebase_ms : state.settings.timebase_ms;
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    for (let i = 0; i <= 5; i++) {
      const tMs = (spanMs * i) / 5;
      const x = padL + (pw * i) / 5;
      ctx.fillText(`${tMs.toFixed(spanMs < 15 ? 1 : 0)}ms`, x, padT + ph + 5);
    }

    // Trigger level line
    if (state.settings.trigger_mode !== "free") {
      const trigY = midY - state.settings.trigger_level * gain * (ph / 2);
      if (trigY >= padT && trigY <= padT + ph) {
        ctx.save();
        ctx.strokeStyle = "rgba(245, 158, 11, 0.55)";
        ctx.setLineDash([5, 5]);
        ctx.beginPath();
        ctx.moveTo(padL, trigY);
        ctx.lineTo(padL + pw, trigY);
        ctx.stroke();
        ctx.restore();
      }
    }

    // Waveform trace
    if (wave && wave.length > 1) {
      ctx.save();
      ctx.beginPath();
      ctx.rect(padL, padT, pw, ph);
      ctx.clip();

      ctx.strokeStyle = "#22d3ee";
      ctx.lineWidth = 1.7;
      ctx.shadowColor = "rgba(34, 211, 238, 0.5)";
      ctx.shadowBlur = 6;
      ctx.beginPath();
      const step = pw / (wave.length - 1);
      for (let i = 0; i < wave.length; i++) {
        const x = padL + i * step;
        const y = midY - wave[i] * gain * (ph / 2);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.stroke();
      ctx.restore();
    }

    // Hover crosshair
    if (scopeMouse && scopeMouse.x >= padL && scopeMouse.x <= padL + pw && scopeMouse.y >= padT && scopeMouse.y <= padT + ph) {
      ctx.strokeStyle = "rgba(228, 236, 245, 0.28)";
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(scopeMouse.x, padT);
      ctx.lineTo(scopeMouse.x, padT + ph);
      ctx.moveTo(padL, scopeMouse.y);
      ctx.lineTo(padL + pw, scopeMouse.y);
      ctx.stroke();
      ctx.setLineDash([]);

      const t = ((scopeMouse.x - padL) / pw) * spanMs;
      const amp = ((midY - scopeMouse.y) / (ph / 2)) / gain;
      scopeHover.textContent = `t = ${t.toFixed(2)} ms  ·  amp = ${amp >= 0 ? "+" : ""}${amp.toFixed(4)}`;
    } else {
      scopeHover.textContent = gainMode === "auto" ? `Auto Gain (${gain.toFixed(1)}×)` : "";
    }

    ctx.restore();
  }

  function drawFft() {
    const { w, h, dpr } = resizeCanvas(fftCanvas);
    const ctx = fftCtx;
    ctx.save();
    ctx.scale(dpr, dpr);
    const W = w / dpr;
    const H = h / dpr;

    const padL = 44;
    const padR = 14;
    const padT = 12;
    const padB = 22;
    const pw = Math.max(10, W - padL - padR);
    const ph = Math.max(10, H - padT - padB);

    const minDb = -100;
    const maxDb = 0;
    const nyquist = lastFrame ? lastFrame.nyquist_hz : 24000;
    const minFreq = 20;

    const freqToX = (f) => {
      if (fftLogScale) {
        const clamped = Math.max(minFreq, Math.min(nyquist, f));
        const t = Math.log10(clamped / minFreq) / Math.log10(nyquist / minFreq);
        return padL + t * pw;
      }
      return padL + (Math.max(0, Math.min(nyquist, f)) / nyquist) * pw;
    };

    const xToFreq = (x) => {
      const t = Math.max(0, Math.min(1, (x - padL) / pw));
      if (fftLogScale) {
        return minFreq * Math.pow(nyquist / minFreq, t);
      }
      return t * nyquist;
    };

    const dbToY = (db) => {
      const t = (Math.max(minDb, Math.min(maxDb, db)) - minDb) / (maxDb - minDb);
      return padT + ph * (1 - t);
    };

    ctx.fillStyle = "#070b10";
    ctx.fillRect(0, 0, W, H);

    // Horizontal dB grid
    ctx.strokeStyle = "#15202e";
    ctx.lineWidth = 1;
    ctx.fillStyle = "#6c8097";
    ctx.font = "10px JetBrains Mono, monospace";
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    for (let db = 0; db >= minDb; db -= 20) {
      const y = Math.round(dbToY(db)) + 0.5;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(padL + pw, y);
      ctx.stroke();
      ctx.fillText(`${db}dB`, padL - 6, y);
    }

    // Vertical frequency grid
    const ticks = fftLogScale
      ? [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]
      : [0, 4000, 8000, 12000, 16000, 20000, 24000];
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    for (const f of ticks) {
      if (f > nyquist) continue;
      const x = Math.round(freqToX(f)) + 0.5;
      ctx.beginPath();
      ctx.moveTo(x, padT);
      ctx.lineTo(x, padT + ph);
      ctx.stroke();
      const label = f >= 1000 ? `${f / 1000}k` : `${f}`;
      ctx.fillText(label, x, padT + ph + 5);
    }

    // Draw FFT spectrum & peak hold
    if (lastFrame && lastFrame.fft_db && lastFrame.fft_db.length > 2) {
      const bins = lastFrame.fft_db;
      const peaks = lastFrame.fft_peak_db;
      const n = bins.length;

      ctx.save();
      ctx.beginPath();
      ctx.rect(padL, padT, pw, ph);
      ctx.clip();

      // Peak hold trace
      if (showPeakHold && peaks && peaks.length === n) {
        ctx.strokeStyle = "rgba(245, 158, 11, 0.45)";
        ctx.lineWidth = 1.1;
        ctx.beginPath();
        let started = false;
        for (let i = 1; i < n; i++) {
          const f = (i / (n - 1)) * nyquist;
          if (fftLogScale && f < minFreq) continue;
          const x = freqToX(f);
          const y = dbToY(peaks[i]);
          if (!started) {
            ctx.moveTo(x, y);
            started = true;
          } else {
            ctx.lineTo(x, y);
          }
        }
        ctx.stroke();
      }

      // Main spectrum curve + gradient fill
      const grad = ctx.createLinearGradient(0, padT, 0, padT + ph);
      grad.addColorStop(0, "rgba(52, 211, 153, 0.42)");
      grad.addColorStop(0.65, "rgba(34, 211, 238, 0.14)");
      grad.addColorStop(1, "rgba(34, 211, 238, 0.01)");

      ctx.beginPath();
      let firstX = padL;
      let lastX = padL + pw;
      let started = false;
      for (let i = 1; i < n; i++) {
        const f = (i / (n - 1)) * nyquist;
        if (fftLogScale && f < minFreq) continue;
        const x = freqToX(f);
        const y = dbToY(bins[i]);
        if (!started) {
          firstX = x;
          ctx.moveTo(x, y);
          started = true;
        } else {
          ctx.lineTo(x, y);
        }
        lastX = x;
      }

      // Stroke
      ctx.strokeStyle = "#34d399";
      ctx.lineWidth = 1.6;
      ctx.stroke();

      // Fill under curve
      ctx.lineTo(lastX, padT + ph);
      ctx.lineTo(firstX, padT + ph);
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();

      // Dominant peak marker
      const m = lastFrame.metrics;
      if (m && m.dominant_freq >= minFreq && m.dominant_db > -68) {
        const px = freqToX(m.dominant_freq);
        const py = dbToY(m.dominant_db);
        ctx.fillStyle = "#f59e0b";
        ctx.beginPath();
        ctx.arc(px, py, 3.5, 0, Math.PI * 2);
        ctx.fill();

        const txt =
          m.dominant_freq >= 1000
            ? `${(m.dominant_freq / 1000).toFixed(2)}kHz (${m.dominant_db.toFixed(0)}dB)`
            : `${m.dominant_freq.toFixed(1)}Hz (${m.dominant_db.toFixed(0)}dB)`;
        ctx.font = "10.5px JetBrains Mono, monospace";
        ctx.fillStyle = "#fcd34d";
        ctx.textAlign = px > padL + pw - 140 ? "right" : "left";
        ctx.textBaseline = "bottom";
        ctx.fillText(txt, px + (px > padL + pw - 140 ? -6 : 6), Math.max(padT + 14, py - 5));
      }

      ctx.restore();
    }

    // Hover crosshair
    if (fftMouse && fftMouse.x >= padL && fftMouse.x <= padL + pw && fftMouse.y >= padT && fftMouse.y <= padT + ph) {
      ctx.strokeStyle = "rgba(228, 236, 245, 0.28)";
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(fftMouse.x, padT);
      ctx.lineTo(fftMouse.x, padT + ph);
      ctx.moveTo(padL, fftMouse.y);
      ctx.lineTo(padL + pw, fftMouse.y);
      ctx.stroke();
      ctx.setLineDash([]);

      const f = xToFreq(fftMouse.x);
      const db = maxDb - ((fftMouse.y - padT) / ph) * (maxDb - minDb);
      const note = freqToNote(f);
      const fStr = f >= 1000 ? `${(f / 1000).toFixed(3)} kHz` : `${f.toFixed(1)} Hz`;
      fftHover.textContent = `${fStr}${note ? ` (${note})` : ""}  ·  ${db.toFixed(1)} dBFS`;
    } else {
      fftHover.textContent = "";
    }

    ctx.restore();
  }

  function renderLoop() {
    drawScope();
    drawFft();
    requestAnimationFrame(renderLoop);
  }

  // Event bindings
  chkAutoAttach.addEventListener("change", () => {
    send({ action: "set_auto_attach", enabled: chkAutoAttach.checked });
  });

  rngThreshold.addEventListener("input", () => {
    const val = Number(rngThreshold.value);
    lblThreshold.textContent = `${val} dBFS`;
    send({ action: "set_auto_threshold", db: val });
  });

  btnRefresh.addEventListener("click", () => {
    send({ action: "refresh_inputs" });
  });

  btnToggleMonitors.addEventListener("click", () => {
    showMonitors = !showMonitors;
    monitorList.hidden = !showMonitors;
    monitorCaret.textContent = showMonitors ? "▾" : "▸";
  });

  btnDcBlock.addEventListener("click", () => {
    send({ action: "update_settings", settings: { dc_block: !state.settings.dc_block } });
  });

  btnPause.addEventListener("click", () => {
    send({ action: "update_settings", settings: { paused: !state.settings.paused } });
  });

  selTimebase.addEventListener("change", () => {
    send({ action: "update_settings", settings: { timebase_ms: Number(selTimebase.value) } });
  });

  selGain.addEventListener("change", () => {
    gainMode = selGain.value;
  });

  selTrigMode.addEventListener("change", () => {
    send({ action: "update_settings", settings: { trigger_mode: selTrigMode.value } });
  });

  btnSlope.addEventListener("click", () => {
    const next = state.settings.trigger_slope === "rising" ? "falling" : "rising";
    send({ action: "update_settings", settings: { trigger_slope: next } });
  });

  rngTrigLevel.addEventListener("input", () => {
    const val = Number(rngTrigLevel.value);
    lblTrigLevel.textContent = val.toFixed(2);
    send({ action: "update_settings", settings: { trigger_level: val } });
  });

  selFftSize.addEventListener("change", () => {
    send({ action: "update_settings", settings: { fft_size: Number(selFftSize.value) } });
  });

  selWindow.addEventListener("change", () => {
    send({ action: "update_settings", settings: { window_type: selWindow.value } });
  });

  rngSmooth.addEventListener("input", () => {
    send({ action: "update_settings", settings: { fft_smoothing: Number(rngSmooth.value) } });
  });

  btnFftScale.addEventListener("click", () => {
    fftLogScale = !fftLogScale;
    btnFftScale.textContent = fftLogScale ? "Log Hz" : "Lin Hz";
    btnFftScale.classList.toggle("active", fftLogScale);
  });

  btnPeakHold.addEventListener("click", () => {
    showPeakHold = !showPeakHold;
    btnPeakHold.classList.toggle("active", showPeakHold);
  });

  btnResetPeaks.addEventListener("click", () => {
    send({ action: "reset_peaks" });
  });

  // Mouse hover crosshairs
  scopeCanvas.addEventListener("mousemove", (e) => {
    const r = scopeCanvas.getBoundingClientRect();
    scopeMouse = { x: e.clientX - r.left, y: e.clientY - r.top };
  });
  scopeCanvas.addEventListener("mouseleave", () => {
    scopeMouse = null;
  });

  fftCanvas.addEventListener("mousemove", (e) => {
    const r = fftCanvas.getBoundingClientRect();
    fftMouse = { x: e.clientX - r.left, y: e.clientY - r.top };
  });
  fftCanvas.addEventListener("mouseleave", () => {
    fftMouse = null;
  });

  // Start
  connect();
  requestAnimationFrame(renderLoop);
})();
