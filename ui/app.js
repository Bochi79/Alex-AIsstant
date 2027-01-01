/* ALEX Liquid-Glass Interactive HUD + 60 FPS Reactive Neural Orb */

const $ = (id) => document.getElementById(id);

let api = null;
let settings = {
  mode: "auto",
  action_mode: "live",
  voice_gender: "male",
  voice_male: "Charon",
  voice_female: "Aoede",
  tts_enabled: true,
  stealth: true,
  hands_free: true,
};
let historyItems = [];
let logLines = [];
let currentDrawerTab = "";
let lastWhatsApp = null;
let lastNetwork = null;

let isRecording = false;
let mediaRecorder = null;
let audioChunks = [];
let mediaStream = null;   // kept alive so WebView2 NEVER re-prompts for mic permission!
let audioCtx = null;
let analyser = null;
let vadTimer = null;
let micPending = false;
let isRunning = false;
let isThinking = false;
let isSpeaking = false;
let shouldSendOnStop = true;
let speechWasDetected = false;

// Live orb visual state
let orbLevel = 0;
let smoothLevel = 0;
let orbFreq = new Float32Array(48);
let pointerX = 0;
let pointerY = 0;
let hoverOrb = false;

// Neural particles circling the sphere
const particles = Array.from({ length: 42 }, (_, i) => ({
  angle: (Math.PI * 2 * i) / 42,
  radius: 76 + Math.random() * 68,
  speed: (0.004 + Math.random() * 0.01) * (Math.random() > 0.5 ? 1 : -1),
  size: 1.2 + Math.random() * 2.2,
  phase: Math.random() * Math.PI * 2,
}));

function getPalette() {
  const state = document.body.dataset.state || "idle";
  const gender = document.body.dataset.gender || "male";
  if (state === "confirm") return { rgb: "251,113,133", hex: "#fb7185", hi: "#ffe4e6" };
  if (state === "acting") return { rgb: "251,191,36", hex: "#fbbf24", hi: "#fef3c7" };
  if (state === "listening") return { rgb: "45,212,191", hex: "#2dd4bf", hi: "#ccfbf1" };
  if (gender === "female") return { rgb: "192,132,252", hex: "#c084fc", hi: "#fae8ff" };
  return { rgb: "0,229,255", hex: "#00e5ff", hi: "#e0faff" };
}

// Dense 3D drone-swarm point-cloud forming the mask silhouette (~650+ drones!)
const MASK_DOTS = (() => {
  const dots = [];
  function inMask(x, y) {
    const rx = y < 0 ? 82 - Math.pow((-y) / 96, 1.8) * 18 : 82 - Math.pow(y / 98, 1.6) * 28;
    const ny = y < 0 ? y / 96 : y / 98;
    return (x / rx) ** 2 + ny * ny <= 1.0;
  }
  function maskDepth(x, y) {
    const rx = y < 0 ? 82 - Math.pow((-y) / 96, 1.8) * 18 : 82 - Math.pow(y / 98, 1.6) * 28;
    const ny = y < 0 ? y / 96 : y / 98;
    const r2 = Math.min(1, (x / rx) ** 2 + ny * ny);
    return Math.sqrt(Math.max(0, 1 - r2));
  }
  // 1. Dense staggered honeycomb lattice of drones forming 3D curvature
  const step = 5.4;
  for (let y = -95; y <= 96; y += step) {
    const rowShift = (Math.round(y / step) % 2) * (step * 0.5);
    for (let x = -84; x <= 84; x += step) {
      const px = x + rowShift;
      if (inMask(px, y)) {
        const z = maskDepth(px, y);
        const isEdge = !inMask(px + 5.8, y) || !inMask(px - 5.8, y) || !inMask(px, y + 5.8) || !inMask(px, y - 5.8);
        dots.push({
          x: px, y, z,
          isEdge,
          phase: Math.random() * Math.PI * 2,
          driftFreq: 1.4 + Math.random() * 2.2,
          baseSize: isEdge ? 1.55 : 0.9 + z * 0.78,
        });
      }
    }
  }
  // 2. Ultra-sharp double outer silhouette contour of drones
  const count = 108;
  for (let i = 0; i < count; i++) {
    const ang = (Math.PI * 2 * i) / count;
    const sy = Math.sin(ang);
    const y = sy < 0 ? sy * 96 : sy * 98;
    const rx = y < 0 ? 82 - Math.pow((-y) / 96, 1.8) * 18 : 82 - Math.pow(y / 98, 1.6) * 28;
    const x = Math.cos(ang) * rx;
    dots.push({ x, y, z: 0.2, isEdge: true, phase: ang * 4, driftFreq: 2.0, baseSize: 1.72 });
  }
  // 3. Side-strap drone clusters
  for (const sx of [-1, 1]) {
    for (let ry = -13; ry <= 11; ry += 4.6) {
      for (let rxOff = 3; rxOff <= 17; rxOff += 4.6) {
        dots.push({ x: sx * (80 + rxOff), y: ry, z: 0.06, isEdge: true, phase: ry + rxOff, driftFreq: 1.8, baseSize: 1.15 });
      }
    }
  }
  return dots;
})();

function drawAlexMask(ctx, ox, oy, scale, opts) {
  const { t, state, gender, lvl, blink, lookX, lookY, drawRings } = opts;

  // Continuously flowing drone-show chromatic wave hue
  const baseHue = state === "confirm" ? 350 : (state === "acting" ? 36 : (gender === "female" ? 280 : 190));
  const hueSweep = state === "confirm" ? 22 : (state === "acting" ? 38 : 360);
  const flowSpeed = state === "thinking" ? 68 : (state === "listening" || isSpeaking ? 52 : 30);

  function droneHue(dx, dy, extra = 0) {
    if (hueSweep >= 360) {
      return (t * flowSpeed + dx * 1.15 + dy * 0.95 + extra) % 360;
    }
    return (baseHue + Math.sin(t * 3.5 + dx * 0.05 + dy * 0.04) * hueSweep + extra) % 360;
  }

  // Outer synchronized ring of drones orbiting the mask
  if (drawRings) {
    const baseR = 122 * scale + lvl * 16;
    ctx.save();
    ctx.translate(ox, oy);
    const orbitCount = 72;
    for (let i = 0; i < orbitCount; i++) {
      const ang = (Math.PI * 2 * i) / orbitCount + t * (state === "thinking" || state === "acting" ? 0.85 : 0.16);
      let wave = Math.sin(t * 3.5 + i * 0.35) * 0.22 + 0.26;
      const fIdx = Math.floor((i / orbitCount) * 48);
      if (isRecording) wave = Math.max(wave * 0.2, orbFreq[fIdx] || 0);
      else if (isSpeaking) wave = 0.22 + 0.65 * Math.abs(Math.sin(t * 6.5 + i * 0.25));
      const dR = baseR + 4 + wave * (10 + lvl * 34);
      const px = Math.cos(ang) * dR;
      const py = Math.sin(ang) * dR;
      const h = droneHue(px, py, 40);
      const sz = 1.2 + wave * 1.9;
      ctx.fillStyle = `hsla(${h}, 95%, ${62 + wave * 24}%, ${0.32 + wave * 0.6})`;
      ctx.beginPath();
      ctx.arc(px, py, sz, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();

    // Distant ambient drone swarm motes
    const speedMul = state === "thinking" ? 2.4 : state === "acting" ? 3.0 : 1;
    particles.forEach((p, idx) => {
      p.angle += p.speed * speedMul;
      const pr = p.radius * 1.2 + Math.sin(t * 2.2 + p.phase) * 7 + lvl * 16;
      const px = ox + Math.cos(p.angle) * pr;
      const py = oy + Math.sin(p.angle) * pr;
      const h = droneHue(px - ox, py - oy, idx * 8);
      ctx.fillStyle = `hsla(${h}, 95%, 68%, ${0.28 + 0.42 * Math.abs(Math.sin(t * 2 + p.phase))})`;
      ctx.beginPath();
      ctx.arc(px, py, p.size * 0.85, 0, Math.PI * 2);
      ctx.fill();
    });
  }

  ctx.save();
  ctx.translate(ox, oy);
  ctx.scale(scale, scale);

  // Dynamic eye & mouth cutouts (cursor tracking, blinking, lip-sync)
  const exOff = lookX * 5.5;
  const eyOff = lookY * 4.5;
  const eyeRy = blink ? 5.2 : (state === "thinking" ? 31 : state === "confirm" ? 41 : 38);
  const eyeRx = 23;
  const mouthRx = isSpeaking ? 11 + (0.5 + 0.5 * Math.sin(t * 14)) * 6 : (isRecording ? 11 + lvl * 5 : 11.5);
  const mouthRy = isSpeaking ? 8 + (0.5 + 0.5 * Math.sin(t * 14)) * 10 : (isRecording ? 10 + lvl * 7 : 10.5);

  function inEye(dx, dy, cxEye, tilt) {
    const lx = dx - cxEye - exOff;
    const ly = dy + 14 - eyOff;
    const cos = Math.cos(-tilt), sin = Math.sin(-tilt);
    return ((lx * cos - ly * sin) / eyeRx) ** 2 + ((lx * sin + ly * cos) / eyeRy) ** 2 < 1.0;
  }
  function inMouth(dx, dy) {
    return ((dx - exOff * 0.45) / mouthRx) ** 2 + ((dy - (58 + eyOff * 0.35)) / mouthRy) ** 2 < 1.0;
  }

  const tiltX = lookX * 0.24;
  const tiltY = lookY * 0.18;
  const useGlow = drawRings; // lightweight on tiny mini-mask
  const stride = drawRings ? 1 : 2; // subsample slightly on tiny 66px icon

  for (let i = 0; i < MASK_DOTS.length; i += stride) {
    const d = MASK_DOTS[i];
    if (inEye(d.x, d.y, -32, -0.08) || inEye(d.x, d.y, 32, 0.08) || inMouth(d.x, d.y)) {
      continue;
    }
    // Organic individual drone hover micro-jitter + 3D depth parallax
    const jitterX = Math.sin(t * d.driftFreq + d.phase) * 0.95;
    const jitterY = Math.cos(t * d.driftFreq * 1.13 + d.phase) * 0.95;
    const px = d.x + d.z * tiltX * 26 + jitterX;
    const py = d.y + d.z * tiltY * 22 + jitterY;

    const shimmer = 0.72 + 0.28 * Math.sin(t * 3.4 + d.phase);
    const r = d.baseSize * (0.86 + 0.22 * shimmer) * (1 + lvl * 0.18 * d.z);
    const hue = droneHue(px, py);
    const light = d.isEdge ? 66 + shimmer * 16 : 62 + d.z * 26;
    const alpha = d.isEdge ? Math.min(1, 0.72 + 0.28 * shimmer + lvl * 0.2) : Math.min(0.95, 0.4 + d.z * 0.52 * shimmer);

    if (useGlow && d.isEdge) {
      ctx.fillStyle = `hsla(${hue}, 100%, 64%, ${alpha * 0.26})`;
      ctx.beginPath();
      ctx.arc(px, py, r * 2.1, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.fillStyle = `hsla(${hue}, 96%, ${light}%, ${alpha})`;
    ctx.beginPath();
    ctx.arc(px, py, Math.max(0.75, r), 0, Math.PI * 2);
    ctx.fill();
  }

  // Dense drone rims outlining eyes & mouth
  [-32, 32].forEach((cxEye, idx) => {
    const isRight = idx === 1;
    const tilt = isRight ? 0.08 : -0.08;
    ctx.save();
    ctx.translate(cxEye + exOff, -14 + eyOff);
    ctx.rotate(tilt);

    const eyeDots = 34;
    for (let k = 0; k < eyeDots; k++) {
      const a = (Math.PI * 2 * k) / eyeDots;
      const ex = Math.cos(a) * eyeRx;
      const ey = Math.sin(a) * eyeRy;
      const h = droneHue(cxEye + ex, ey - 14, 90);
      ctx.fillStyle = `hsla(${h}, 100%, 74%, ${0.72 + lvl * 0.28})`;
      ctx.beginPath();
      ctx.arc(ex, ey, 1.35 + lvl * 0.45, 0, Math.PI * 2);
      ctx.fill();
    }

    // Dotted eyelashes for female voice preset (matches reference bottom-right!)
    if (gender === "female") {
      const s = isRight ? 1 : -1;
      for (const [lx, ly] of [
        [s * 20, -22], [s * 25, -26], [s * 30, -30], [s * 35, -35],
        [s * 16, -28], [s * 20, -34], [s * 24, -39], [s * 27, -44],
      ]) {
        const h = droneHue(cxEye + lx, ly, 120);
        ctx.fillStyle = `hsla(${h}, 100%, 82%, 0.96)`;
        ctx.beginPath();
        ctx.arc(lx, ly, 1.9, 0, Math.PI * 2);
        ctx.fill();
      }
    }
    ctx.restore();
  });

  // Dense drone mouth contour (pulses brightly when speaking or listening!)
  const mouthDots = 20;
  ctx.save();
  ctx.translate(exOff * 0.45, 58 + eyOff * 0.35);
  for (let k = 0; k < mouthDots; k++) {
    const a = (Math.PI * 2 * k) / mouthDots;
    const mx = Math.cos(a) * mouthRx;
    const my = Math.sin(a) * mouthRy;
    const h = droneHue(mx, 58 + my, 150);
    ctx.fillStyle = `hsla(${h}, 100%, ${isSpeaking || isRecording ? 80 : 70}%, ${isSpeaking || isRecording ? 0.98 : 0.72})`;
    ctx.beginPath();
    ctx.arc(mx, my, 1.35 + (isSpeaking ? 0.55 : 0), 0, Math.PI * 2);
    ctx.fill();
  }
  ctx.restore();

  ctx.restore();
}

function startOrbCanvas() {
  const canvas = $("orbCanvas");
  const ctx = canvas.getContext("2d");
  const miniCanvas = $("miniMaskCanvas");
  const miniCtx = miniCanvas ? miniCanvas.getContext("2d") : null;
  const w = canvas.width;
  const h = canvas.height;
  const cx = w / 2;
  const cy = h / 2;
  let t = 0;
  let nextBlink = 3.2;
  let blinkUntil = 0;

  function draw() {
    t += 0.016;
    const state = document.body.dataset.state || "idle";
    const gender = document.body.dataset.gender || "male";
    const pal = getPalette();

    // Natural random blinking
    if (t >= nextBlink) {
      blinkUntil = t + 0.14;
      nextBlink = t + 2.8 + Math.random() * 3.8;
    }
    const blink = t < blinkUntil;

    let targetLvl = 0.04;
    if (isRecording) targetLvl = Math.max(0.08, orbLevel);
    else if (isSpeaking) targetLvl = 0.34 + 0.22 * Math.abs(Math.sin(t * 7.2));
    else if (state === "thinking") targetLvl = 0.24 + 0.1 * Math.sin(t * 6);
    else if (state === "acting") targetLvl = 0.32 + 0.1 * Math.sin(t * 8);
    else if (state === "confirm") targetLvl = 0.4 + 0.18 * Math.sin(t * 9);
    else if (hoverOrb) targetLvl = 0.14;

    smoothLevel += (targetLvl - smoothLevel) * 0.18;

    ctx.clearRect(0, 0, w, h);

    // Subtle floating levitation + mouse parallax
    const floatY = Math.sin(t * 2.1) * 5;
    const ox = cx + pointerX * 10;
    const oy = cy + floatY + pointerY * 8;

    // Soft atmospheric halo behind mask
    const halo = ctx.createRadialGradient(ox, oy, 28, ox, oy, 232 + smoothLevel * 44);
    halo.addColorStop(0, `rgba(${pal.rgb}, ${0.32 + smoothLevel * 0.24})`);
    halo.addColorStop(0.55, `rgba(${pal.rgb}, ${0.1 + smoothLevel * 0.1})`);
    halo.addColorStop(1, `rgba(${pal.rgb}, 0)`);
    ctx.fillStyle = halo;
    ctx.beginPath();
    ctx.arc(ox, oy, 232 + smoothLevel * 44, 0, Math.PI * 2);
    ctx.fill();

    drawAlexMask(ctx, ox, oy, 1.88 + smoothLevel * 0.06, {
      t, state, gender, pal, lvl: smoothLevel, blink,
      lookX: pointerX, lookY: pointerY, drawRings: true,
    });

    // Update miniature mask inside compact floating orb too!
    if (miniCtx) {
      miniCtx.clearRect(0, 0, miniCanvas.width, miniCanvas.height);
      drawAlexMask(miniCtx, 60, 60 + Math.sin(t * 2.1) * 2, 0.54, {
        t, state, gender, pal, lvl: smoothLevel, blink,
        lookX: 0, lookY: 0, drawRings: false,
      });
    }

    requestAnimationFrame(draw);
  }
  requestAnimationFrame(draw);
}

function setState(state, label) {
  document.body.dataset.state = state || "idle";
  if (label) $("statusLabel").textContent = label;
  const hint = $("orbHint");
  if (hint) {
    if (state === "listening") hint.textContent = "ESCUCHANDO...";
    else if (state === "thinking") hint.textContent = "PENSANDO...";
    else if (state === "speaking") hint.textContent = "HABLANDO...";
    else if (state === "acting") hint.textContent = "FREEFALL ACTIVO";
    else if (state === "confirm") hint.textContent = "CONFIRMAR";
    else hint.textContent = settings.hands_free ? "MANOS LIBRES" : "EN REPOSO";
  }
}

function appendLog(text, kind = "info") {
  logLines.push({ text, kind, time: new Date().toLocaleTimeString().slice(0, 8) });
  if (logLines.length > 120) logLines.shift();
  if (currentDrawerTab === "log" && !$("drawer").classList.contains("hidden")) {
    renderLogDrawer();
  }
}

function setReply(text, badge = "ALEX") {
  $("replyText").textContent = text || "";
  $("replyBadge").textContent = badge;
}

function renderSettings() {
  const gender = settings.voice_gender === "female" ? "female" : "male";
  document.body.dataset.gender = gender;
  const voice = gender === "female" ? (settings.voice_female || "Aoede") : (settings.voice_male || "Charon");
  $("genderBtn").textContent = `${gender === "female" ? "♀" : "♂"} ${voice}`;
  document.querySelectorAll(".mode-chip").forEach((b) => b.classList.toggle("active", b.dataset.mode === settings.mode));
  const sub = $("autoActionToggle");
  sub.textContent = settings.action_mode === "live" ? "Auto→Live" : "Auto→Sim";
  sub.classList.toggle("hidden", settings.mode !== "auto");
  $("ttsBtn").classList.toggle("active", !!settings.tts_enabled);
  $("stealthBtn").classList.toggle("active", !!settings.stealth);
  const hf = $("handsFreePill");
  hf.classList.toggle("active", !!settings.hands_free);
  hf.classList.toggle("off", !settings.hands_free);
}

function setRunningUI(running) {
  isRunning = running;
  $("stopBtn").classList.toggle("hidden", !running);
  $("sendBtn").classList.toggle("hidden", running);
}

function maybeResumeHandsFree(delayMs = 350) {
  if (!settings.hands_free || isRecording || isThinking || isRunning || isSpeaking) return;
  setTimeout(() => {
    if (settings.hands_free && !isRecording && !isThinking && !isRunning && !isSpeaking) {
      startRecording(true);
    }
  }, delayMs);
}

function handleEvent(evt) {
  const { type, data } = evt;
  if (type === "state") {
    isThinking = data.state === "thinking";
    setRunningUI(data.state === "acting" || data.state === "confirm");
    if (!isSpeaking) setState(data.state, data.label);
    if (data.state === "idle" && !isSpeaking) maybeResumeHandsFree(450);
  } else if (type === "tts_state") {
    isSpeaking = !!data.playing;
    if (isSpeaking) {
      if (isRecording) cancelRecording();
      setState("speaking", "HABLANDO");
    } else {
      setState("idle", settings.hands_free ? "MANOS LIBRES" : "EN REPOSO");
      maybeResumeHandsFree(220);
    }
  } else if (type === "hands_free_changed") {
    settings.hands_free = !!data.enabled;
    renderSettings();
    if (!settings.hands_free) {
      if (isRecording) cancelRecording();
      releaseMicStream();
    } else {
      maybeResumeHandsFree(260);
    }
    if (!isRecording && !isSpeaking && !isRunning) {
      setState("idle", settings.hands_free ? "MANOS LIBRES" : "EN REPOSO");
    }
  } else if (type === "whatsapp_result") {
    lastWhatsApp = data;
    openDrawer("whatsapp");
  } else if (type === "network_result") {
    lastNetwork = data;
    openDrawer("network");
  } else if (type === "log") {
    appendLog(data.text, data.kind);
  } else if (type === "assistant_reply") {
    setReply(data.text, data.badge || "ALEX");
  } else if (type === "transcript") {
    appendLog(`🎤 "${data.text}"`, "meta");
    setReply(`“${data.text}”`, "TÚ");
  } else if (type === "confirm_request") {
    $("confirmText").textContent = data.prompt || "¿Permitir acción?";
    $("confirmCard").classList.remove("hidden");
    setRunningUI(true);
  } else if (type === "confirm_clear") {
    $("confirmCard").classList.add("hidden");
  } else if (type === "freefall_done") {
    setReply(data.summary, data.ok ? "LISTO" : "DETENIDO");
    appendLog(`${data.ok ? "✓" : "■"} ${data.summary}`, data.ok ? "ok" : "warn");
    setRunningUI(false);
    if (settings.tts_enabled && data.summary) api.speak_text(data.summary);
  } else if (type === "tts_audio") {
    const a = $("ttsAudio");
    a.src = `data:${data.mime_type || "audio/wav"};base64,${data.audio_b64}`;
    a.play().catch((err) => appendLog(`Audio bloqueado: ${err.message || err}`, "warn"));
  } else if (type === "history_add") {
    historyItems.push(data);
    if (historyItems.length > 100) historyItems.shift();
    if (currentDrawerTab === "history" && !$("drawer").classList.contains("hidden")) openDrawer("history");
  } else if (type === "voice_changed") {
    appendLog(`Voz → ${data.gender === "female" ? "Femenina" : "Masculina"} (${data.voice})`, "meta");
  } else if (type === "hotkey_status") {
    $("hotkeyPill").textContent = (data.label || "Ctrl + Espacio").replace(" 🎤", "");
  } else if (type === "hotkey_activate") {
    $("cmdInput").focus();
  } else if (type === "hotkey_voice") {
    toggleRecording();
  } else if (type === "compact_changed") {
    document.body.dataset.compact = data.compact ? "true" : "false";
  }
}

async function pollLoop() {
  if (!api) return;
  try {
    const events = await api.poll_events();
    if (Array.isArray(events)) events.forEach(handleEvent);
  } catch (_) {}
  setTimeout(pollLoop, 70);
}

async function submitText() {
  const input = $("cmdInput");
  const text = input.value.trim();
  if (!text || !api) return;
  input.value = "";
  const res = await api.submit_command(text);
  if (res && !res.ok) setReply(res.error || "Error", "ERROR");
}

async function toggleRecording() {
  if (isRecording) stopRecording(true);
  else await startRecording(false);
}

async function ensureMicStream() {
  if (mediaStream && mediaStream.active && mediaStream.getAudioTracks().some((t) => t.readyState === "live")) {
    return true;
  }
  if (micPending) return false;
  micPending = true;
  try {
    mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    if (!audioCtx || audioCtx.state === "closed") {
      audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      const src = audioCtx.createMediaStreamSource(mediaStream);
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 128;
      src.connect(analyser);
    } else if (audioCtx.state === "suspended") {
      await audioCtx.resume();
    }
    return true;
  } catch (err) {
    settings.hands_free = false;
    renderSettings();
    setReply("Sin acceso al micrófono. Revisa permisos en Windows 11.", "MIC");
    appendLog(`Micrófono: ${err.message || err}`, "error");
    return false;
  } finally {
    micPending = false;
  }
}

function releaseMicStream() {
  if (vadTimer) { clearInterval(vadTimer); vadTimer = null; }
  if (audioCtx) { audioCtx.close().catch(() => {}); audioCtx = null; }
  analyser = null;
  orbLevel = 0;
  orbFreq.fill(0);
  if (mediaStream) {
    mediaStream.getTracks().forEach((t) => t.stop());
    mediaStream = null;
  }
}

async function startRecording(autoLoop = false) {
  if (isRecording || isSpeaking || isRunning || isThinking) return;
  const ok = await ensureMicStream();
  if (!ok || !mediaStream) return;
  if (audioCtx && audioCtx.state === "suspended") {
    audioCtx.resume().catch(() => {});
  }

  audioChunks = [];
  shouldSendOnStop = true;
  speechWasDetected = false;
  const mime = MediaRecorder.isTypeSupported("audio/webm;codecs=opus") ? "audio/webm;codecs=opus" : "";
  mediaRecorder = mime ? new MediaRecorder(mediaStream, { mimeType: mime }) : new MediaRecorder(mediaStream);
  mediaRecorder.ondataavailable = (e) => { if (e.data && e.data.size > 0) audioChunks.push(e.data); };
  mediaRecorder.onstop = async () => {
    const send = shouldSendOnStop;
    const hadSpeech = speechWasDetected;
    const blob = new Blob(audioChunks, { type: mediaRecorder.mimeType || "audio/webm" });
    if (vadTimer) { clearInterval(vadTimer); vadTimer = null; }
    orbLevel = 0;
    orbFreq.fill(0);
    if (!send || (!hadSpeech && autoLoop) || blob.size < 900) {
      if (!isSpeaking && !isRunning) setState("idle", settings.hands_free ? "MANOS LIBRES" : "EN REPOSO");
      maybeResumeHandsFree(220);
      return;
    }
    const reader = new FileReader();
    reader.onloadend = async () => {
      const url = String(reader.result || "");
      const b64 = url.includes(",") ? url.split(",")[1] : url;
      isThinking = true;
      await api.voice_command(b64, blob.type || "audio/webm");
    };
    reader.readAsDataURL(blob);
  };

  const freq = new Uint8Array(analyser ? analyser.frequencyBinCount : 64);
  const startTs = Date.now();
  let sustainedMs = 0;
  let silenceTs = 0;

  vadTimer = setInterval(() => {
    if (!analyser || !isRecording) return;
    analyser.getByteFrequencyData(freq);
    let sum = 0;
    for (let i = 0; i < 48; i++) {
      const v = freq[i] || 0;
      orbFreq[i] = v / 255;
      sum += v;
    }
    const avg = sum / 48;
    orbLevel = Math.min(1, avg / 95);

    if (avg > 17) {
      sustainedMs += 50;
      if (sustainedMs >= 140) speechWasDetected = true;
      silenceTs = 0;
    } else if (speechWasDetected) {
      if (!silenceTs) silenceTs = Date.now();
      if (Date.now() - silenceTs > 750) stopRecording(true);
    } else {
      sustainedMs = 0;
    }

    if (!speechWasDetected && Date.now() - startTs > 12000 && autoLoop) cancelRecording();
    else if (Date.now() - startTs > 20000) stopRecording(speechWasDetected);
  }, 50);

  mediaRecorder.start();
  isRecording = true;
  setState("listening", autoLoop ? "ESCUCHANDO" : "HABLA AHORA");
}

function stopRecording(send = true) {
  shouldSendOnStop = send;
  if (mediaRecorder && mediaRecorder.state !== "inactive") mediaRecorder.stop();
  isRecording = false;
  orbLevel = 0;
}

function cancelRecording() { stopRecording(false); }

function renderLogDrawer() {
  const body = $("drawerBody");
  body.innerHTML = "";
  if (!logLines.length) body.innerHTML = '<div class="log-line">Sin actividad aún.</div>';
  logLines.forEach((l) => {
    const el = document.createElement("div");
    el.className = `log-line ${l.kind}`;
    el.textContent = `[${l.time}] ${l.text}`;
    body.appendChild(el);
  });
  body.scrollTop = body.scrollHeight;
}

async function openDrawer(tab) {
  currentDrawerTab = tab;
  const d = $("drawer");
  const body = $("drawerBody");
  const form = $("drawerForm");
  body.innerHTML = "";
  form.innerHTML = "";
  form.classList.add("hidden");
  $("tabLog").classList.toggle("active", tab === "log");
  $("tabHist").classList.toggle("active", tab === "history");
  d.classList.remove("hidden");

  if (tab === "log") {
    $("drawerTitle").textContent = "TELEMETRÍA";
    renderLogDrawer();
  } else if (tab === "network") {
    const ssid = lastNetwork && lastNetwork.ssid ? ` · ${lastNetwork.ssid}` : "";
    $("drawerTitle").textContent = `RED WI-FI${ssid}`;
    if (!lastNetwork || !lastNetwork.devices) {
      body.innerHTML = '<div class="log-line">Pulsa Wi-Fi para escanear los dispositivos de tu red.</div>';
    } else {
      lastNetwork.devices.forEach((d) => {
        const el = document.createElement("div");
        el.className = "card-item";
        el.style.flexDirection = "column";
        const label = d.alias || d.hostname || (d.is_gateway ? "Router / Gateway" : (d.vendor || "Dispositivo"));
        const meta = document.createElement("div");
        meta.className = "card-meta";
        meta.textContent = `${d.ip} · ${d.mac || ""}${d.vendor ? " · " + d.vendor : ""}`;
        const nameRow = document.createElement("div");
        nameRow.style.cssText = "display:flex;justify-content:space-between;align-items:center;gap:6px;";
        const title = document.createElement("span");
        title.textContent = label;
        const rename = document.createElement("button");
        rename.className = "tab-btn";
        rename.textContent = "Nombrar";
        rename.onclick = async () => {
          const val = prompt(`Nombre para ${d.ip} (${d.mac}):`, d.alias || d.hostname || "");
          if (val !== null) {
            await api.save_device_alias(d.mac !== "local" ? d.mac : d.ip, val);
            d.alias = val.trim();
            openDrawer("network");
          }
        };
        nameRow.append(title, rename);
        el.append(meta, nameRow);
        body.appendChild(el);
      });
    }
    form.classList.remove("hidden");
    form.innerHTML = '<button type="button" id="netRescan">Volver a escanear red</button>';
    $("netRescan").onclick = () => api.quick_network();
  } else if (tab === "whatsapp") {
    $("drawerTitle").textContent = lastWhatsApp && lastWhatsApp.sender ? `WHATSAPP · ${lastWhatsApp.sender}` : "WHATSAPP";
    if (!lastWhatsApp) {
      body.innerHTML = '<div class="log-line">Pulsa WA para leer tu chat visible.</div>';
    } else {
      const sum = document.createElement("div");
      sum.className = "card-item";
      sum.textContent = lastWhatsApp.summary || "";
      body.appendChild(sum);
      const sugs = lastWhatsApp.suggestions || [];
      if (!sugs.length) {
        const empty = document.createElement("div");
        empty.className = "log-line";
        empty.textContent = "No hay sugerencias (abre una conversación en WhatsApp Desktop).";
        body.appendChild(empty);
      } else {
        sugs.forEach((sg) => {
          const el = document.createElement("div");
          el.className = "card-item";
          el.style.flexDirection = "column";
          const meta = document.createElement("div");
          meta.className = "card-meta";
          meta.textContent = `SUGERENCIA · ${sg.label || "Opción"}`;
          const txt = document.createElement("div");
          txt.textContent = sg.text || "";
          const row = document.createElement("div");
          row.style.cssText = "display:flex;gap:6px;margin-top:6px;";
          const btnCopy = document.createElement("button");
          btnCopy.className = "tab-btn";
          btnCopy.textContent = "Copiar";
          btnCopy.onclick = async () => {
            await api.copy_whatsapp_reply(sg.text || "");
            btnCopy.textContent = "✓ Copiado";
          };
          const btnWrite = document.createElement("button");
          btnWrite.className = "tab-btn active";
          btnWrite.textContent = "Escribir (sin enviar)";
          btnWrite.onclick = async () => {
            const res = await api.draft_whatsapp_reply(sg.text || "");
            appendLog(res.note || "Listo en WhatsApp.", "ok");
            setReply(res.note || "Texto escrito en WhatsApp.", "WHATSAPP");
          };
          row.append(btnCopy, btnWrite);
          el.append(meta, txt, row);
          body.appendChild(el);
        });
      }
    }
    form.classList.remove("hidden");
    form.innerHTML = '<button type="button" id="waRefresh">Volver a leer WhatsApp</button>';
    $("waRefresh").onclick = () => api.quick_whatsapp();
  } else if (tab === "history") {
    $("drawerTitle").textContent = "HISTORIAL";
    if (!historyItems.length) body.innerHTML = '<div class="log-line">Sin registros.</div>';
    [...historyItems].reverse().forEach((h) => {
      const el = document.createElement("div");
      el.className = `card-item ${h.role === "user" ? "user" : ""}`;
      el.innerHTML = `<div><div class="card-meta">${h.time || ""} · ${h.role === "user" ? "TÚ" : "ALEX"} · ${h.mode || ""}</div><div></div></div>`;
      el.querySelector("div > div:last-child").textContent = h.text || "";
      body.appendChild(el);
    });
    form.classList.remove("hidden");
    form.innerHTML = '<button type="button" id="clrHist">Limpiar historial</button>';
    $("clrHist").onclick = async () => { await api.clear_history(); historyItems = []; openDrawer("history"); };
  } else if (tab === "alerts") {
    $("drawerTitle").textContent = "ALERTAS";
    const sched = await api.get_schedule();
    const tasks = sched.tasks || [];
    if (!tasks.length) body.innerHTML = '<div class="log-line">Sin alertas programadas.</div>';
    tasks.forEach((t) => {
      const el = document.createElement("div");
      el.className = "card-item";
      const left = document.createElement("div");
      left.innerHTML = `<div class="card-meta">${t.due} · ${t.recurrence}</div><div></div>`;
      left.querySelector("div:last-child").textContent = t.title;
      const del = document.createElement("button");
      del.className = "link-btn";
      del.textContent = "✕";
      del.onclick = async () => { await api.remove_task_ui(t.id); openDrawer("alerts"); };
      el.append(left, del);
      body.appendChild(el);
    });
    form.classList.remove("hidden");
    form.innerHTML = '<input id="tTitle" placeholder="Recordatorio" style="flex:1"><input id="tDue" placeholder="HH:MM" style="width:62px"><select id="tRec"><option value="daily">Diaria</option><option value="once">Una</option></select><button id="tAdd">+</button>';
    $("tAdd").onclick = async () => {
      const title = $("tTitle").value.trim();
      const due = $("tDue").value.trim();
      const rec = $("tRec").value;
      if (title && due) { await api.add_task_ui(title, due, rec); openDrawer("alerts"); }
    };
  } else if (tab === "memory") {
    $("drawerTitle").textContent = "MEMORIA";
    const notes = await api.get_memory_notes();
    if (!notes.length) body.innerHTML = '<div class="log-line">Sin notas aún.</div>';
    notes.forEach((n) => {
      const el = document.createElement("div");
      el.className = "card-item";
      el.textContent = n;
      body.appendChild(el);
    });
    form.classList.remove("hidden");
    form.innerHTML = '<input id="mNote" placeholder="Dato a recordar..." style="flex:1"><button id="mAdd">+</button><button id="mClr" style="background:#e11d48;color:#fff">✕</button>';
    $("mAdd").onclick = async () => { const v = $("mNote").value.trim(); if (v) { await api.add_memory_note(v); openDrawer("memory"); } };
    $("mClr").onclick = async () => { await api.clear_memory_notes(); openDrawer("memory"); };
  }
}

function wireUI() {
  // Interactive orb hover parallax & click-to-toggle hands-free
  const orb = $("orbContainer");
  orb.addEventListener("mousemove", (e) => {
    const r = orb.getBoundingClientRect();
    pointerX = ((e.clientX - r.left) / r.width - 0.5) * 2;
    pointerY = ((e.clientY - r.top) / r.height - 0.5) * 2;
    hoverOrb = true;
  });
  orb.addEventListener("mouseleave", () => { pointerX = 0; pointerY = 0; hoverOrb = false; });
  orb.addEventListener("click", async () => {
    if (isRecording) {
      stopRecording(true);
    } else {
      settings.hands_free = !settings.hands_free;
      renderSettings();
      await api.update_settings({ hands_free: settings.hands_free });
    }
  });

  $("sendBtn").onclick = submitText;
  $("cmdInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); submitText(); }
    else if (e.key === "Escape") { if (isRecording) stopRecording(true); else if (isRunning) api.stop_action(); }
  });
  document.addEventListener("keydown", (e) => {
    const tag = (document.activeElement && document.activeElement.tagName) || "";
    if (e.code === "Space" && tag !== "INPUT" && tag !== "TEXTAREA") { e.preventDefault(); toggleRecording(); }
  });

  $("stopBtn").onclick = () => api.stop_action();
  $("allowBtn").onclick = () => api.confirm_action(true);
  $("denyBtn").onclick = () => api.confirm_action(false);

  $("genderBtn").onclick = async () => {
    const next = settings.voice_gender === "female" ? "male" : "female";
    settings.voice_gender = next;
    renderSettings();
    await api.update_settings({ voice_gender: next });
  };
  $("ttsBtn").onclick = async () => {
    settings.tts_enabled = !settings.tts_enabled;
    renderSettings();
    await api.update_settings({ tts_enabled: settings.tts_enabled });
  };
  $("stealthBtn").onclick = async () => {
    settings.stealth = !settings.stealth;
    renderSettings();
    await api.update_settings({ stealth: settings.stealth });
  };
  $("handsFreePill").onclick = async () => {
    settings.hands_free = !settings.hands_free;
    renderSettings();
    await api.update_settings({ hands_free: settings.hands_free });
  };

  document.querySelectorAll(".mode-chip").forEach((b) => {
    b.onclick = async () => {
      settings.mode = b.dataset.mode;
      renderSettings();
      await api.update_settings({ mode: settings.mode });
    };
  });
  $("autoActionToggle").onclick = async () => {
    settings.action_mode = settings.action_mode === "live" ? "dry-run" : "live";
    renderSettings();
    await api.update_settings({ action_mode: settings.action_mode });
  };

  $("qStatus").onclick = () => api.quick_status();
  $("qProjects").onclick = () => api.quick_projects();
  $("qWhatsApp").onclick = () => api.quick_whatsapp();
  $("qNetwork").onclick = () => api.quick_network();
  $("qAlerts").onclick = () => openDrawer("alerts");
  $("qMemory").onclick = () => openDrawer("memory");
  $("qLog").onclick = () => openDrawer("log");
  $("tabLog").onclick = () => openDrawer("log");
  $("tabHist").onclick = () => openDrawer("history");
  $("closeDrawerBtn").onclick = () => { $("drawer").classList.add("hidden"); currentDrawerTab = ""; };

  $("compactBtn").onclick = () => api.set_compact(true);
  $("expandBtn").onclick = () => api.set_compact(false);
  $("compactView").ondblclick = () => api.set_compact(false);
  $("closeBtn").onclick = () => api.close_app();
}

async function init() {
  api = window.pywebview.api;
  startOrbCanvas();
  wireUI();
  const s = await api.get_init_state();
  settings = { ...settings, ...(s.settings || {}) };
  historyItems = s.history || [];
  renderSettings();
  setRunningUI(!!s.running);
  const kp = $("keyPill");
  kp.textContent = s.has_key ? "GEMINI OK" : "SIN KEY";
  kp.className = s.has_key ? "pill-ok" : "pill-warn";
  $("hotkeyPill").textContent = (s.hotkey || "Ctrl + Espacio").replace(" 🎤", "");
  setState("idle", settings.hands_free ? "MANOS LIBRES" : "EN LÍNEA");
  appendLog(`ALEX HUD v2 · Freefall: ${s.has_freefall ? "OK" : "No"}`, s.has_freefall ? "ok" : "warn");
  pollLoop();
  if (s.has_key && settings.hands_free) maybeResumeHandsFree(650);
}

window.addEventListener("pywebviewready", init);
