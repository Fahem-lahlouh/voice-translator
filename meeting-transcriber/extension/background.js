// Service worker : ouvre le panneau, obtient l'autorisation de capturer
// l'onglet de la réunion, pilote le document « offscreen » (qui fait tout le
// travail audio) et tient la pastille de l'icône à jour.
//
// Règle de confidentialité : aucune capture ne démarre sans un clic explicite
// sur « Démarrer » dans le panneau. Chrome affiche en plus ses propres
// indicateurs (onglet capturé, micro utilisé).

import { defaultTitle, detectPlatform, loadSettings } from './lib/settings.js';

const OFFSCREEN_URL = 'offscreen.html';

// --------------------------------------------- ouverture du panneau latéral

chrome.runtime.onInstalled.addListener(() => {
  // Clic sur l'icône : c'est nous qui ouvrons le panneau (voir ci-dessous),
  // pour que le clic accorde aussi l'autorisation « activeTab » sur l'onglet.
  chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: false }).catch(() => {});
});

chrome.action.onClicked.addListener((tab) => {
  // Appel synchrone : Chrome exige que l'ouverture suive le geste de l'utilisateur.
  chrome.sidePanel.open({ windowId: tab.windowId }).catch((e) => console.warn('[transcripteur] panneau :', e));
  chrome.storage.session.set({ invoked: { tabId: tab.id, windowId: tab.windowId, url: tab.url || '', title: tab.title || '', at: Date.now() } });
  broadcastUi({ type: 'invoked', tabId: tab.id });
});

// ----------------------------------------------------- document offscreen

let creating = null;

async function hasOffscreen() {
  const ctx = await chrome.runtime.getContexts({
    contextTypes: ['OFFSCREEN_DOCUMENT'], documentUrls: [chrome.runtime.getURL(OFFSCREEN_URL)],
  });
  return ctx.length > 0;
}

async function ensureOffscreen() {
  if (await hasOffscreen()) return;
  if (!creating) {
    creating = chrome.offscreen.createDocument({
      url: OFFSCREEN_URL,
      reasons: ['USER_MEDIA'],
      justification: 'Capturer le son de l\'onglet de la réunion et le micro, et les envoyer au moteur local de transcription.',
    }).finally(() => { creating = null; });
  }
  await creating;
}

async function closeOffscreen() {
  if (await hasOffscreen()) {
    try { await chrome.offscreen.closeDocument(); } catch (_) { /* déjà fermé */ }
  }
}

function toOffscreen(type, payload = {}) {
  // target et type en dernier : le message reçu du panneau (target « bg »)
  // ne doit pas les écraser.
  return chrome.runtime.sendMessage({ ...payload, target: 'offscreen', type });
}

function broadcastUi(msg) {
  chrome.runtime.sendMessage({ target: 'ui', ...msg }).catch(() => {});
}

const IDLE = { running: false, paused: false, meetingId: null, tabId: null, engine: 'deconnecte', error: null };

async function currentState() {
  if (!(await hasOffscreen())) return IDLE;
  try {
    const r = await toOffscreen('getState');
    return (r && r.state) || IDLE;
  } catch (_) {
    return IDLE;
  }
}

// ---------------------------------------------------------------- pastille

async function setBadge(state) {
  let text = '';
  let color = '#6e7781';
  let title = 'Transcripteur de réunions';
  if (state.running && !state.paused) { text = 'REC'; color = '#cf222e'; title = 'Transcription en cours'; }
  else if (state.running && state.paused) { text = 'II'; color = '#9a6700'; title = 'Transcription en pause'; }
  else if (state.error) { text = '!'; color = '#cf222e'; title = `Transcripteur : ${state.error}`; }
  await chrome.action.setBadgeText({ text });
  if (text) await chrome.action.setBadgeBackgroundColor({ color });
  await chrome.action.setTitle({ title });
}

// ------------------------------------------------------------- commandes

function captureError(err) {
  const m = String((err && err.message) || err);
  if (/cannot be captured/i.test(m)) {
    return 'Chrome interdit la capture de cette page (pages chrome://, nouvel onglet…).';
  }
  if (/has not been invoked|activeTab/i.test(m)) {
    return 'Chrome n\'a pas autorisé la capture de cet onglet. Affichez l\'onglet de la réunion, '
      + 'cliquez sur l\'icône de l\'extension (ou Ctrl+Maj+U), puis sur « Démarrer ».';
  }
  if (/active stream/i.test(m)) {
    return 'Cet onglet est déjà capturé (par cette extension ou une autre).';
  }
  return `Capture impossible : ${m}`;
}

async function start({ consentGiven }) {
  const { invoked } = await chrome.storage.session.get('invoked');
  if (!invoked || !Number.isInteger(invoked.tabId)) {
    return { ok: false, error: 'Affichez l\'onglet de la réunion puis cliquez sur l\'icône de l\'extension.' };
  }
  const settings = await loadSettings();
  if (settings.askConsent && !consentGiven) {
    return { ok: false, error: 'Confirmez d\'abord que les participants sont informés.' };
  }
  let tab;
  try { tab = await chrome.tabs.get(invoked.tabId); } catch (_) {
    return { ok: false, error: 'L\'onglet de la réunion a été fermé.' };
  }
  const state = await currentState();
  if (state.running) return { ok: false, error: 'Une transcription est déjà en cours.' };
  await ensureOffscreen();
  let streamId;
  try {
    streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: tab.id });
  } catch (err) {
    await closeIfIdle();
    return { ok: false, error: captureError(err) };
  }
  const platform = detectPlatform(tab.url || invoked.url);
  const res = await toOffscreen('start', {
    streamId,
    tabId: tab.id,
    settings,
    meeting: { title: defaultTitle(platform.label), platform: platform.id },
  });
  if (!res || !res.ok) {
    await closeIfIdle();
    return { ok: false, error: (res && res.error) || 'La capture n\'a pas pu démarrer.' };
  }
  return { ok: true, ...res };
}

async function closeIfIdle() {
  const s = await currentState();
  if (!s.running) {
    await closeOffscreen();
    await setBadge(IDLE);
  }
}

async function stop() {
  let res = { ok: true };
  if (await hasOffscreen()) {
    try { res = (await toOffscreen('stop')) || res; } catch (_) { /* document déjà fermé */ }
  }
  // Fermer le document libère micro, capture et connexion : plus rien ne tourne.
  await closeOffscreen();
  await setBadge(IDLE);
  broadcastUi({ type: 'state', state: { ...IDLE, lastMeetingId: res.meetingId || null } });
  return res;
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  // Seules les pages de l'extension pilotent la capture.
  if (sender.id !== chrome.runtime.id || (sender.url && !sender.url.startsWith(chrome.runtime.getURL('')))) return false;
  if (msg && msg.target === 'ui' && msg.type === 'state' && msg.state) {
    setBadge(msg.state);
    return false;
  }
  if (!msg || msg.target !== 'bg') return false;
  (async () => {
    switch (msg.type) {
      case 'start': return start(msg);
      case 'stop': return stop();
      case 'pause':
      case 'resume':
      case 'setMic':
        if (!(await hasOffscreen())) return { ok: false, error: 'Aucune transcription en cours.' };
        return toOffscreen(msg.type, msg);
      case 'getState': {
        const { invoked } = await chrome.storage.session.get('invoked');
        return { ok: true, state: await currentState(), invoked: invoked || null };
      }
      default: return { ok: false, error: 'commande inconnue' };
    }
  })().then(sendResponse, (e) => sendResponse({ ok: false, error: String(e && e.message || e) }));
  return true;
});

// La réunion se termine si son onglet est fermé.
chrome.tabs.onRemoved.addListener(async (tabId) => {
  const s = await currentState();
  if (s.running && s.tabId === tabId) await stop();
});
