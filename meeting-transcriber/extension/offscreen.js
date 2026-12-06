// Document « offscreen » : capture audio et liaison avec le moteur local.
//
//   onglet de la réunion ──tabCapture──┬─► [contexte 16 kHz] ─► worklet (entrée 1 « others »)
//                                      └─► [contexte de lecture] ─► haut-parleurs
//   micro ──getUserMedia (annulation d'écho)─► [contexte 16 kHz] ─► worklet (entrée 0 « me »)
//   worklet ─► WebSocket ─► moteur local (127.0.0.1)
//
// Capturer un onglet coupe son son pour l'utilisateur : on le rejoue donc
// tel quel, sans aucune modification, pour ne pas perturber la réunion.
// Le micro est partagé avec l'application de réunion (Chrome le permet) :
// rien n'est retiré à Teams, Meet ou Zoom.

const PROTOCOL = 1;
const RECONNECT_DELAYS = [500, 1000, 2000, 4000, 8000];

const state = {
  running: false,
  paused: false,
  tabId: null,
  meetingId: null,
  startedAt: null,
  engine: 'deconnecte', // deconnecte | connexion | pret | erreur
  error: null,
  warning: null,
  mic: { wanted: true, active: false, error: null },
  levels: { me: 0, others: 0 },
  metrics: null,
  lostSeconds: 0,
};

let settings = null;
let meetingInfo = null;
let ws = null;
let wsWanted = false;
let reconnectAttempt = 0;
let reconnectTimer = null;
let started = false; // la réunion a été créée côté moteur

let tabStream = null;
let micStream = null;
let capCtx = null;
let playCtx = null;
let worklet = null;
let micSource = null;

function publish() {
  chrome.runtime.sendMessage({ target: 'ui', type: 'state', state: snapshot() }).catch(() => {});
}

function snapshot() {
  return JSON.parse(JSON.stringify(state));
}

// ------------------------------------------------------------- moteur local

function connect() {
  if (!wsWanted) return;
  clearTimeout(reconnectTimer);
  state.engine = 'connexion';
  publish();
  let sock;
  try {
    sock = new WebSocket(`ws://127.0.0.1:${settings.enginePort}/ws`);
  } catch (e) {
    scheduleReconnect();
    return;
  }
  sock.binaryType = 'arraybuffer';
  ws = sock;
  sock.onopen = () => {
    sock.send(JSON.stringify({ type: 'hello', protocol: PROTOCOL, role: 'capture', token: settings.token || '' }));
  };
  sock.onmessage = (ev) => {
    if (typeof ev.data !== 'string') return;
    let m;
    try { m = JSON.parse(ev.data); } catch (_) { return; }
    if (m.type === 'welcome') {
      reconnectAttempt = 0;
      sock.send(JSON.stringify({
        type: 'start',
        wall: Date.now(),
        meeting: meetingInfo,
        resume_meeting_id: state.meetingId,
        settings: {
          langs: settings.langs,
          glossary: settings.glossary,
          me_name: settings.meName,
          transcription: settings.transcription,
          keep_audio: settings.keepAudio,
          diarization: settings.diarization,
          refine: settings.refine,
          mic: state.mic.wanted,
        },
      }));
    } else if (m.type === 'started') {
      state.meetingId = m.meeting_id;
      state.engine = 'pret';
      state.error = null;
      started = true;
      if (state.paused) sock.send(JSON.stringify({ type: 'pause' }));
      publish();
      resolveStart && resolveStart({ ok: true, meetingId: m.meeting_id });
    } else if (m.type === 'start_error') {
      state.engine = 'erreur';
      state.error = m.error;
      publish();
      resolveStart && resolveStart({ ok: false, error: m.error });
    } else if (m.type === 'metrics' && m.meeting_id === state.meetingId) {
      state.metrics = { backlog: m.backlog_s, refineBacklog: m.refine_backlog_s, rtf: m.rtf, speech: m.speech };
    } else if (m.type === 'stopped') {
      resolveStop && resolveStop(m);
    }
  };
  sock.onclose = (ev) => {
    if (ws === sock) ws = null;
    if (!wsWanted) return;
    state.engine = 'deconnecte';
    if (ev.code === 1008) {
      state.error = `Le moteur local a refusé la connexion : ${ev.reason || 'politique'}.`;
    } else if (!started) {
      state.error = 'Moteur local injoignable. Lancez « demarrer-moteur » puis réessayez.';
    } else {
      state.warning = 'Liaison avec le moteur perdue : reconnexion…';
    }
    publish();
    if (!started && resolveStart) {
      resolveStart({ ok: false, error: state.error });
      return;
    }
    scheduleReconnect();
  };
  sock.onerror = () => {};
}

function scheduleReconnect() {
  if (!wsWanted) return;
  const d = RECONNECT_DELAYS[Math.min(reconnectAttempt++, RECONNECT_DELAYS.length - 1)];
  reconnectTimer = setTimeout(connect, d);
}

function sendJson(obj) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(obj));
}

function sendAudio(channel, buffer) {
  if (!ws || ws.readyState !== WebSocket.OPEN || !started) {
    if (state.running && !state.paused) state.lostSeconds += channel === 1 ? 0.1 : 0;
    return;
  }
  const pcm = new Uint8Array(buffer);
  const out = new Uint8Array(pcm.length + 1);
  out[0] = channel;
  out.set(pcm, 1);
  ws.send(out.buffer);
}

// ------------------------------------------------------------------ audio

async function openMic() {
  state.mic.error = null;
  try {
    micStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
    });
  } catch (e) {
    micStream = null;
    state.mic.active = false;
    state.mic.error = (e && e.name === 'NotAllowedError')
      ? 'Micro non autorisé : ouvrez les réglages de l\'extension et cliquez sur « Autoriser le micro ».'
      : `Micro indisponible : ${e && e.message || e}`;
    publish();
    return false;
  }
  micSource = capCtx.createMediaStreamSource(micStream);
  micSource.connect(worklet, 0, 0);
  state.mic.active = true;
  publish();
  return true;
}

function closeMic() {
  if (micSource) { try { micSource.disconnect(); } catch (_) { /* déjà débranché */ } }
  micSource = null;
  if (micStream) micStream.getTracks().forEach((t) => t.stop());
  micStream = null;
  state.mic.active = false;
}

// Chaque étape est nommée : un échec indique laquelle (diagnostic).
async function step(label, fn) {
  try { return await fn(); } catch (e) {
    const err = new Error(`${label} : ${e && e.message || e}`);
    err.name = e && e.name;
    throw err;
  }
}

async function startCapture(streamId) {
  tabStream = await step('son de l\'onglet', () => navigator.mediaDevices.getUserMedia({
    audio: { mandatory: { chromeMediaSource: 'tab', chromeMediaSourceId: streamId } },
    video: false,
  }));
  // 1) Le son de la réunion reste audible, inchangé.
  playCtx = await step('relecture du son', () => {
    const c = new AudioContext();
    c.createMediaStreamSource(tabStream).connect(c.destination);
    return c;
  });
  // 2) Contexte de capture à 16 kHz (Chrome rééchantillonne lui-même).
  capCtx = await step('contexte audio 16 kHz', async () => {
    const c = new AudioContext({ sampleRate: 16000 });
    await c.audioWorklet.addModule('capture-worklet.js');
    return c;
  });
  worklet = new AudioWorkletNode(capCtx, 'dual-capture', {
    numberOfInputs: 2, numberOfOutputs: 1, outputChannelCount: [1],
    channelCount: 1, channelCountMode: 'explicit', channelInterpretation: 'speakers',
  });
  worklet.port.onmessage = (e) => {
    const { me, others, peak } = e.data;
    state.levels = { me: peak[0], others: peak[1] };
    if (state.paused) return;
    sendAudio(0, me);
    sendAudio(1, others);
  };
  capCtx.createMediaStreamSource(tabStream).connect(worklet, 0, 1);
  // Le worklet doit être relié à la sortie pour être exécuté ; gain nul.
  const mute = capCtx.createGain();
  mute.gain.value = 0;
  worklet.connect(mute).connect(capCtx.destination);
  if (state.mic.wanted) await openMic();
  // Fin de la capture côté Chrome (onglet fermé, capture interrompue).
  tabStream.getAudioTracks().forEach((t) => {
    t.onended = () => {
      if (state.running) {
        state.warning = 'La capture de l\'onglet s\'est arrêtée.';
        chrome.runtime.sendMessage({ target: 'bg', type: 'stop' }).catch(() => {});
      }
    };
  });
}

async function releaseAll() {
  closeMic();
  if (tabStream) tabStream.getTracks().forEach((t) => t.stop());
  tabStream = null;
  for (const ctx of [capCtx, playCtx]) {
    if (ctx) { try { await ctx.close(); } catch (_) { /* déjà fermé */ } }
  }
  capCtx = playCtx = worklet = null;
}

// --------------------------------------------------------------- commandes

let resolveStart = null;
let resolveStop = null;

async function start(msg) {
  if (state.running) return { ok: false, error: 'Déjà en cours.' };
  settings = msg.settings;
  meetingInfo = msg.meeting;
  Object.assign(state, {
    running: true, paused: false, tabId: msg.tabId, meetingId: null, startedAt: Date.now(),
    error: null, warning: null, lostSeconds: 0,
  });
  state.mic.wanted = !!settings.mic;
  try {
    await startCapture(msg.streamId);
  } catch (e) {
    await releaseAll();
    state.running = false;
    return { ok: false, error: `Capture impossible : ${e && e.message || e}` };
  }
  wsWanted = true;
  started = false;
  const res = await new Promise((resolve) => {
    resolveStart = resolve;
    connect();
    setTimeout(() => resolve({ ok: false, error: 'Le moteur local ne répond pas (délai dépassé).' }), 60000);
  });
  resolveStart = null;
  if (!res.ok) {
    wsWanted = false;
    if (ws) ws.close();
    await releaseAll();
    state.running = false;
    state.error = res.error;
    publish();
    return res;
  }
  publish();
  return { ok: true, meetingId: res.meetingId, mic: state.mic };
}

async function pause() {
  if (!state.running || state.paused) return { ok: true };
  state.paused = true;
  worklet && worklet.port.postMessage('flush');
  sendJson({ type: 'pause' });
  // Pendant la pause, le micro est réellement libéré (l'indicateur de Chrome
  // s'éteint) ; l'onglet reste capturé pour que son son continue d'être joué.
  closeMic();
  publish();
  return { ok: true };
}

async function resume() {
  if (!state.running || !state.paused) return { ok: true };
  if (state.mic.wanted) await openMic();
  state.paused = false;
  sendJson({ type: 'resume', wall: Date.now() });
  publish();
  return { ok: true };
}

async function setMic(msg) {
  state.mic.wanted = !!msg.enabled;
  if (state.running && !state.paused) {
    if (state.mic.wanted && !state.mic.active) await openMic();
    if (!state.mic.wanted) closeMic();
  }
  sendJson({ type: 'mic', enabled: state.mic.wanted });
  publish();
  return { ok: true, mic: state.mic };
}

async function stop() {
  if (!state.running) return { ok: true, meetingId: state.meetingId };
  worklet && worklet.port.postMessage('flush');
  // Laisser le dernier bloc partir, puis demander l'arrêt et attendre la fin
  // des derniers calculs (bornée).
  await new Promise((r) => setTimeout(r, 150));
  let summary = null;
  if (ws && ws.readyState === WebSocket.OPEN && started) {
    summary = await new Promise((resolve) => {
      resolveStop = resolve;
      sendJson({ type: 'stop' });
      setTimeout(() => resolve(null), 30000);
    });
    resolveStop = null;
  }
  wsWanted = false;
  clearTimeout(reconnectTimer);
  if (ws) ws.close();
  await releaseAll();
  const meetingId = state.meetingId;
  Object.assign(state, { running: false, paused: false, tabId: null, engine: 'deconnecte' });
  publish();
  return { ok: true, meetingId, summary };
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (sender.id !== chrome.runtime.id || !msg || msg.target !== 'offscreen') return false;
  const handlers = { start, stop, pause, resume, setMic, getState: async () => ({ ok: true, state: snapshot() }) };
  const h = handlers[msg.type];
  if (!h) return false;
  h(msg).then(sendResponse, (e) => sendResponse({ ok: false, error: String(e && e.message || e) }));
  return true;
});

// Niveaux sonores pour l'interface (indicateur d'activité), 4 fois par seconde.
setInterval(() => { if (state.running) publish(); }, 250);
