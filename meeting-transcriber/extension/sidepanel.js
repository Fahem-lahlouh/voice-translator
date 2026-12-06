// Panneau latéral : commandes, indicateur de capture, transcription en direct.

import { EngineClient, fmtTime, renderSegmentText, speakerColor, speakerName } from './lib/engine.js';
import { loadSettings, saveSettings } from './lib/settings.js';

const $ = (id) => document.getElementById(id);

let settings = null;
let engine = null;
let state = { running: false, paused: false, meetingId: null };
let speakers = new Map(); // id -> interlocuteur
let shownMeeting = null;
const segEls = new Map(); // id d'intervention -> élément

// --------------------------------------------------------------- affichage

function setNotice(text, kind = 'warn') {
  const n = $('notice');
  n.hidden = !text;
  n.textContent = text || '';
  n.className = `notice ${kind === 'error' ? 'error' : ''}`;
}

function renderState() {
  const st = $('status');
  const live = state.running && !state.paused;
  st.dataset.state = state.running ? (state.paused ? 'paused' : 'live') : 'idle';
  $('statusText').textContent = state.running
    ? (state.paused ? 'En pause' : 'Transcription en cours') : 'Prêt';
  $('btnStart').disabled = state.running;
  $('btnPause').disabled = !state.running;
  $('btnPause').textContent = state.paused ? '▶ Reprendre' : '❚❚ Pause';
  $('btnStop').disabled = !state.running;
  const lv = state.levels || { me: 0, others: 0 };
  $('lvlMe').style.width = `${live ? Math.min(100, lv.me * 300) : 0}%`;
  $('lvlOthers').style.width = `${live ? Math.min(100, lv.others * 300) : 0}%`;
  if (state.error) setNotice(state.error, 'error');
  else if (state.mic && state.mic.error && state.running) setNotice(state.mic.error);
  else if (state.warning && state.running) setNotice(state.warning);
  else if (state.metrics && state.metrics.backlog > 20) {
    setNotice(`Le PC prend du retard : ${Math.round(state.metrics.backlog)} s de parole en attente de transcription.`);
  } else setNotice('');
}

function tickTimer() {
  if (!state.running || !state.startedAt) { $('timer').textContent = ''; return; }
  const s = Math.floor((Date.now() - state.startedAt) / 1000);
  $('timer').textContent = `${String(Math.floor(s / 3600)).padStart(2, '0')}:${String(Math.floor(s / 60) % 60).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
}
setInterval(tickTimer, 1000);

function confLabel(conf) {
  if (conf === 'probable') return 'probable';
  if (conf === 'incertaine') return 'incertain';
  if (conf === 'corrigee') return 'corrigé';
  return '';
}

function segmentEl(seg) {
  const sp = speakers.get(seg.speaker_id);
  const el = document.createElement('div');
  el.className = 'seg';
  el.dataset.id = seg.id;
  el.style.setProperty('--c', speakerColor(sp ? sp.color : 11));
  const meta = document.createElement('div');
  meta.className = 'meta';
  const t = document.createElement('span');
  t.textContent = fmtTime(seg.wall);
  const who = document.createElement('button');
  who.className = 'who';
  who.textContent = speakerName(sp);
  who.title = 'Cliquer pour nommer cet interlocuteur';
  who.addEventListener('click', () => renameSpeaker(seg.speaker_id));
  meta.append(t, who);
  const c = confLabel(seg.speaker_conf);
  if (c) {
    const b = document.createElement('span');
    b.className = 'conf';
    b.textContent = c;
    b.title = 'Identité de l\'interlocuteur pas certaine';
    meta.append(b);
  }
  if (seg.lang && seg.lang !== (settings.langs || ['fr'])[0]) {
    const l = document.createElement('span');
    l.className = 'lang';
    l.textContent = seg.lang;
    meta.append(l);
  }
  el.append(meta, renderSegmentText(seg));
  return el;
}

function addSegment(seg) {
  $('empty').hidden = true;
  const box = $('transcript');
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
  const el = segmentEl(seg);
  segEls.set(seg.id, { el, seg });
  // Insertion à sa place chronologique (les deux canaux sont traités en parallèle).
  let before = null;
  for (const child of box.querySelectorAll('.seg')) {
    const other = segEls.get(Number(child.dataset.id));
    if (other && other.seg.t0 > seg.t0) { before = child; break; }
  }
  box.insertBefore(el, before);
  if (atBottom) box.scrollTop = box.scrollHeight;
}

// Texte affiné par la seconde passe : remplacé sur place.
function updateSegment(seg) {
  const cur = segEls.get(seg.id);
  if (!cur) return;
  const fresh = segmentEl(seg);
  fresh.classList.add('refined');
  cur.el.replaceWith(fresh);
  segEls.set(seg.id, { el: fresh, seg });
}

function refreshSpeakers() {
  for (const { el, seg } of segEls.values()) {
    const fresh = segmentEl(seg);
    el.replaceWith(fresh);
    segEls.get(seg.id).el = fresh;
  }
}

async function loadMeeting(id) {
  if (!engine || !engine.ready || !id) return;
  try {
    const m = await engine.call('get_meeting', { id });
    shownMeeting = id;
    speakers = new Map(m.speakers.map((s) => [s.id, s]));
    $('meetingTitle').textContent = m.title;
    for (const el of document.querySelectorAll('.seg')) el.remove();
    segEls.clear();
    m.segments.forEach(addSegment);
    if (!m.segments.length) $('empty').hidden = false;
  } catch (e) {
    setNotice(`Lecture de la réunion impossible : ${e.message}`, 'error');
  }
}

async function renameSpeaker(id) {
  const sp = speakers.get(id);
  if (!sp) return;
  const current = sp.name || '';
  const name = prompt(sp.is_me ? 'Votre prénom :' : 'Prénom de cet interlocuteur (pour toute la réunion) :', current);
  if (name === null) return;
  try {
    await engine.call('rename_speaker', { speaker_id: id, name });
    sp.name = name.trim() || null;
    refreshSpeakers();
  } catch (e) {
    setNotice(`Renommage impossible : ${e.message}`, 'error');
  }
}

// --------------------------------------------------------------- moteur

function onEngineEvent(ev) {
  if (ev.type === 'segment' && ev.meeting_id === shownMeeting) {
    if (!speakers.has(ev.segment.speaker_id)) {
      // Nouvel interlocuteur : on relit la fiche pour avoir son étiquette et sa couleur.
      loadMeeting(shownMeeting);
      return;
    }
    addSegment(ev.segment);
  } else if (ev.type === 'segment_update' && ev.meeting_id === shownMeeting) {
    updateSegment(ev.segment);
  } else if (ev.type === 'speaker' && speakers.has(ev.speaker_id)) {
    speakers.get(ev.speaker_id).name = ev.name;
    refreshSpeakers();
  } else if (ev.type === 'relabeled' && ev.meeting_id === shownMeeting) {
    loadMeeting(shownMeeting);
  } else if (ev.type === 'state' && ev.state === 'live' && ev.meeting_id !== shownMeeting) {
    loadMeeting(ev.meeting_id);
  }
}

function onEngineStatus(s) {
  const e = $('engine');
  if (s.connected) {
    e.textContent = 'moteur local : connecté';
    e.className = 'engine ok';
    const meeting = state.meetingId || (s.status && s.status.meeting && s.status.meeting.id);
    if (meeting && meeting !== shownMeeting) loadMeeting(meeting);
  } else {
    e.textContent = s.refused ? `moteur : refus (${s.refused})` : 'moteur local : non démarré';
    e.className = 'engine ko';
  }
}

// -------------------------------------------------------------- commandes

function bg(type, extra = {}) {
  return chrome.runtime.sendMessage({ target: 'bg', type, ...extra });
}

async function askConsent() {
  if (!settings.askConsent) return true;
  const dlg = $('consentDlg');
  $('consentMsg').value = settings.consentMessage;
  $('consentCheck').checked = false;
  $('consentOk').disabled = true;
  dlg.showModal();
  return new Promise((resolve) => {
    dlg.onclose = () => resolve(dlg.returnValue === 'ok' && $('consentCheck').checked);
  });
}

$('consentCheck').addEventListener('change', () => { $('consentOk').disabled = !$('consentCheck').checked; });
$('copyConsent').addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText($('consentMsg').value);
    $('copyConsent').textContent = 'Copié ✓';
  } catch (_) {
    $('consentMsg').select();
  }
});

$('btnStart').addEventListener('click', async () => {
  settings = await loadSettings();
  if (settings.mic) {
    const perm = await navigator.permissions.query({ name: 'microphone' }).catch(() => null);
    if (perm && perm.state !== 'granted') {
      setNotice('Votre micro n\'est pas encore autorisé : une page va s\'ouvrir pour le permettre '
        + '(une seule fois). Vous pouvez aussi décocher « Mon micro ».');
      chrome.tabs.create({ url: chrome.runtime.getURL('permission.html') });
      return;
    }
  }
  const ok = await askConsent();
  if (!ok) return;
  $('btnStart').disabled = true;
  setNotice('Démarrage…');
  const res = await bg('start', { consentGiven: true });
  if (!res || !res.ok) {
    setNotice((res && res.error) || 'Démarrage impossible.', 'error');
    $('btnStart').disabled = false;
    return;
  }
  setNotice('');
  state.meetingId = res.meetingId;
  await loadMeeting(res.meetingId);
});

$('btnPause').addEventListener('click', () => bg(state.paused ? 'resume' : 'pause'));
$('btnStop').addEventListener('click', async () => {
  $('btnStop').disabled = true;
  setNotice('Arrêt : fin de la transcription des derniers passages…');
  const res = await bg('stop');
  setNotice(res && res.ok ? '' : ((res && res.error) || 'Arrêt incomplet.'), res && res.ok ? 'warn' : 'error');
});
$('micToggle').addEventListener('change', async () => {
  const enabled = $('micToggle').checked;
  settings = await saveSettings({ mic: enabled });
  if (state.running) await bg('setMic', { enabled });
});

chrome.runtime.onMessage.addListener((msg) => {
  if (msg && msg.target === 'ui' && msg.type === 'state' && msg.state) {
    const prev = state.meetingId;
    state = msg.state;
    if (!state.meetingId && prev && !state.running) state.meetingId = prev;
    renderState();
    tickTimer();
  }
});

// ------------------------------------------------------------- démarrage

(async () => {
  settings = await loadSettings();
  $('micToggle').checked = !!settings.mic;
  const r = await bg('getState').catch(() => null);
  if (r && r.state) { state = r.state; renderState(); }
  engine = new EngineClient({ port: settings.enginePort, token: settings.token, onEvent: onEngineEvent, onStatus: onEngineStatus });
  // Exposé pour les tests automatiques (lecture seule).
  window.__panel = { get state() { return state; }, get shown() { return shownMeeting; }, segments: () => [...segEls.values()].map((x) => x.seg), speakers: () => [...speakers.values()] };
})();
