// Service worker : coordination entre la popup, le document « offscreen »
// (traitement audio) et le script injecté dans l'onglet (lecteur vidéo,
// sous-titres). Il peut être mis en veille par Chrome à tout moment sans
// interrompre la traduction : l'état vit dans le document offscreen.

import { detectContentMode, loadSettings, toServerSettings } from './lib/settings.js';

const OFFSCREEN_URL = 'offscreen.html';
const ADAPTER_FILE = 'content/adapter.js';

// ------------------------------------------------------- document offscreen

let creating = null;

async function hasOffscreen() {
  const contexts = await chrome.runtime.getContexts({
    contextTypes: ['OFFSCREEN_DOCUMENT'],
    documentUrls: [chrome.runtime.getURL(OFFSCREEN_URL)],
  });
  return contexts.length > 0;
}

async function ensureOffscreen() {
  if (await hasOffscreen()) return;
  if (!creating) {
    creating = chrome.offscreen.createDocument({
      url: OFFSCREEN_URL,
      reasons: ['USER_MEDIA', 'AUDIO_PLAYBACK'],
      justification: 'Capturer le son de l\'onglet choisi, l\'envoyer au serveur local de '
        + 'traduction et lire la voix française générée.',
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
  return chrome.runtime.sendMessage({ target: 'offscreen', type, ...payload });
}

async function connectionPayload() {
  const settings = await loadSettings();
  const session = await getSession();
  return {
    settings,
    serverSettings: await toServerSettings(settings, 1, session.detectedMode || 'auto'),
    port: settings.serverPort,
    token: settings.token,
  };
}

// --------------------------------------------------------------- état léger

async function getSession() {
  const { session } = await chrome.storage.session.get('session');
  return session || { tabId: null };
}

async function setSession(session) {
  await chrome.storage.session.set({ session });
}

const IDLE_STATE = {
  running: false, paused: false, tabId: null, status: 'pret', error: null, warning: null,
  server: { connected: false, ready: false, components: null, voices: [], pairs: [] },
  metrics: { lag: null, queue: 0, level: 0, speech: false, asrBacklog: 0, rtf: 0, dropped: 0, uncertain: 0, skipped: 0 },
  media: { found: false, controllable: false, site: 'generique', autoPaused: false, rate: 1 },
  last: { en: '', fr: '' },
};

async function currentState() {
  if (!(await hasOffscreen())) return IDLE_STATE;
  try {
    const res = await toOffscreen('getState');
    return res && res.ok ? res.state : IDLE_STATE;
  } catch (_) {
    return IDLE_STATE;
  }
}

// ----------------------------------------------------------------- pastille

async function setBadge(state) {
  const map = {
    marche: { text: 'FR', color: '#1a7f37', title: 'Doublage en cours' },
    pause: { text: 'II', color: '#9a6700', title: 'Doublage en pause' },
    erreur: { text: '!', color: '#cf222e', title: 'Doublage : erreur' },
    arret: { text: '', color: '#666666', title: 'Doublage vocal local' },
  };
  const b = map[state] || map.arret;
  await chrome.action.setBadgeText({ text: b.text });
  if (b.text) await chrome.action.setBadgeBackgroundColor({ color: b.color });
  await chrome.action.setTitle({ title: b.title });
}

// --------------------------------------------------- script du lecteur vidéo

async function injectAdapter(tabId) {
  try {
    await chrome.scripting.executeScript({
      target: { tabId, allFrames: true },
      files: [ADAPTER_FILE],
    });
    return true;
  } catch (err) {
    // Page protégée ou autorisation expirée : le mode générique reste utilisable.
    console.debug('[doublage] script du lecteur non injecté :', err && err.message);
    return false;
  }
}

function toTab(tabId, msg) {
  if (tabId === null || tabId === undefined) return;
  chrome.tabs.sendMessage(tabId, { target: 'adapter', ...msg }).catch(() => {});
}

// --------------------------------------------------- vitesse de la vidéo

// Exécutée DANS la page (tous les cadres) : change la vitesse des lecteurs
// sans les arrêter. Chrome conserve la hauteur de la voix.
function setPageMediaRate(rate) {
  let n = 0;
  for (const m of document.querySelectorAll('video, audio')) {
    m.playbackRate = rate;
    n += 1;
  }
  return n;
}

async function setVideoRate(tabId, rate) {
  if (!Number.isInteger(tabId) || !(rate >= 0.5 && rate <= 2)) return { ok: false, error: 'Vitesse invalide.' };
  const st = await currentState();
  // Doublage en cours sur cet onglet : le document offscreen s'en charge
  // (il tient compte d'une préparation en cours).
  if (st.running && st.tabId === tabId) return toOffscreen('setVideoRate', { rate });
  try {
    const res = await chrome.scripting.executeScript({
      target: { tabId, allFrames: true }, func: setPageMediaRate, args: [rate],
    });
    const found = res.reduce((n, r) => n + (r.result || 0), 0);
    return found ? { ok: true } : { ok: false, error: 'Aucune vidéo trouvée sur cette page.' };
  } catch (_) {
    return { ok: false, error: 'Chrome ne permet pas de changer la vitesse sur cette page.' };
  }
}

// ------------------------------------------------------------------ démarrage

function captureErrorMessage(err) {
  const m = String((err && err.message) || err);
  if (/Chrome pages cannot be captured|cannot be captured/i.test(m)) {
    return 'Chrome interdit la capture de cette page (pages internes chrome://, Chrome Web Store, '
      + 'nouvel onglet…). Ouvrez la vidéo dans un onglet normal.';
  }
  if (/has not been invoked|activeTab/i.test(m)) {
    return 'Chrome n\'a pas autorisé la capture de cet onglet. Affichez l\'onglet de la vidéo, '
      + 'cliquez sur l\'icône de l\'extension, puis sur « Démarrer ».';
  }
  if (/active stream/i.test(m)) {
    return 'Cet onglet est déjà capturé (par cette extension ou une autre). Arrêtez l\'autre '
      + 'capture puis réessayez.';
  }
  return `Capture impossible : ${m}`;
}

async function start(tabId) {
  if (!Number.isInteger(tabId)) return { ok: false, error: 'Onglet introuvable.' };
  await ensureOffscreen();
  const state = await currentState();
  if (state.running) await toOffscreen('stop');
  let streamId;
  try {
    // Autorisé parce que l'utilisateur vient d'ouvrir la popup sur cet onglet
    // (autorisation activeTab). L'identifiant n'est utilisable qu'une fois,
    // pendant quelques secondes, par cette extension.
    streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: tabId });
  } catch (err) {
    await closeIfIdle();
    return { ok: false, error: captureErrorMessage(err) };
  }
  // Type de contenu deviné d'après le site (seul le nom de domaine est lu ;
  // l'autorisation activeTab, accordée par le clic, le permet).
  let detectedMode = 'auto';
  try {
    const tab = await chrome.tabs.get(tabId);
    detectedMode = detectContentMode(tab.url || '');
  } catch (_) { /* onglet inaccessible : mode générique */ }
  await setSession({ tabId: null, detectedMode });
  const payload = await connectionPayload();
  const res = await toOffscreen('start', { streamId, tabId, ...payload });
  if (!res || !res.ok) {
    await closeIfIdle();
    return { ok: false, error: (res && res.error) || 'La capture n\'a pas pu démarrer.' };
  }
  await setSession({ tabId, detectedMode });
  const injected = await injectAdapter(tabId);
  return { ok: true, adapter: injected };
}

async function closeIfIdle() {
  const state = await currentState();
  if (!state.running) {
    await closeOffscreen();
    await setBadge('arret');
  }
}

async function stop() {
  if (await hasOffscreen()) {
    try { await toOffscreen('stop'); } catch (_) { /* document déjà fermé */ }
  }
  await afterStop();
  return { ok: true };
}

async function afterStop() {
  const session = await getSession();
  if (session.tabId !== null) toTab(session.tabId, { type: 'dispose' });
  await setSession({ tabId: null });
  // Fermer le document offscreen libère définitivement micro-services audio,
  // contextes et connexion : plus rien ne tourne après « Arrêter ».
  await closeOffscreen();
  await setBadge('arret');
}

// -------------------------------------------------------------------- messages

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || sender.id !== chrome.runtime.id || msg.target !== 'sw') return false;
  handle(msg, sender).then(sendResponse, (err) => {
    console.error('[doublage]', err);
    sendResponse({ ok: false, error: String((err && err.message) || err) });
  });
  return true;
});

async function handle(msg, sender) {
  // Les commandes de pilotage ne sont acceptées que des pages de l'extension
  // (popup, options, document offscreen). Un script de contenu a pour `url`
  // l'adresse de la page web, jamais une adresse chrome-extension:// de cette
  // extension ; une page web, elle, ne peut pas écrire sur ce canal
  // (`externally_connectable` n'est pas déclaré).
  const fromExtensionPage = typeof sender.url === 'string'
    && sender.url.startsWith(chrome.runtime.getURL(''));
  switch (msg.type) {
    // --- depuis la popup / les options
    case 'ui:getState': {
      if (!fromExtensionPage) return { ok: false };
      const session = await getSession();
      return { ok: true, state: await currentState(), settings: await loadSettings(),
        detectedMode: session.detectedMode || 'auto' };
    }
    case 'ui:start':
      if (!fromExtensionPage) return { ok: false };
      return start(msg.tabId);
    case 'ui:pause':
      if (!fromExtensionPage) return { ok: false };
      return (await hasOffscreen()) ? toOffscreen('pause') : { ok: true };
    case 'ui:resume':
      if (!fromExtensionPage) return { ok: false };
      return (await hasOffscreen()) ? toOffscreen('resume') : { ok: true };
    case 'ui:prepare': {
      // Démarre le doublage sur cet onglet si besoin, puis lance la préparation.
      if (!fromExtensionPage) return { ok: false };
      const st = await currentState();
      if (!st.running || st.tabId !== msg.tabId) {
        const res = await start(msg.tabId);
        if (!res.ok) return res;
      }
      return toOffscreen('prepare');
    }
    case 'ui:cancelPrepare':
      if (!fromExtensionPage) return { ok: false };
      return (await hasOffscreen()) ? toOffscreen('cancelPrepare') : { ok: true };
    case 'ui:seekVideo': {
      // Bibliothèque : « aller à ce moment de la vidéo ».
      if (!fromExtensionPage) return { ok: false };
      const st = await currentState();
      if (st.running && st.library && st.library.videoId === msg.videoId && st.tabId !== null) {
        toTab(st.tabId, { type: 'command', command: 'seek', time: msg.time });
        const tab = await chrome.tabs.update(st.tabId, { active: true });
        await chrome.windows.update(tab.windowId, { focused: true });
        return { ok: true, how: 'onglet' };
      }
      let url = '';
      try { url = new URL(msg.url).href; } catch (_) { return { ok: false, error: 'Adresse de la vidéo inconnue.' }; }
      if (!/^https?:/.test(url)) return { ok: false, error: 'Adresse de la vidéo invalide.' };
      if (msg.site === 'youtube') {
        const u = new URL(url);
        u.searchParams.set('t', `${Math.floor(msg.time)}s`);
        url = u.href;
      }
      await chrome.tabs.create({ url });
      return { ok: true, how: msg.site === 'youtube' ? 'adresse' : 'ouverture' };
    }
    case 'ui:stop':
      if (!fromExtensionPage) return { ok: false };
      return stop();
    case 'ui:setVideoRate':
      if (!fromExtensionPage) return { ok: false };
      return setVideoRate(msg.tabId, msg.rate);
    case 'ui:probe': // popup ouverte : vérifier la présence du serveur local
      if (!fromExtensionPage) return { ok: false };
      await ensureOffscreen();
      return toOffscreen('connect', await connectionPayload());
    case 'ui:testVoice': {
      if (!fromExtensionPage) return { ok: false };
      await ensureOffscreen();
      return toOffscreen('testVoice', { voice: msg.voice, rate: msg.rate, ...(await connectionPayload()) });
    }
    case 'ui:reinject': {
      if (!fromExtensionPage) return { ok: false };
      const session = await getSession();
      return { ok: session.tabId !== null && await injectAdapter(session.tabId) };
    }

    // --- depuis le document offscreen
    case 'offscreenReady':
      return { ok: true };
    case 'badge':
      await setBadge(msg.state);
      return { ok: true };
    case 'subtitle':
      toTab(msg.tabId, { type: 'subtitle', fr: msg.fr, en: msg.en, duration: msg.duration, clear: !!msg.clear });
      return { ok: true };
    case 'subtitleConfig':
      toTab(msg.tabId, { type: 'subtitleConfig', enabled: !!msg.enabled });
      return { ok: true };
    case 'mediaCommand':
      toTab(msg.tabId, { type: 'command', command: msg.command, rate: msg.rate, time: msg.time, muted: msg.muted });
      return { ok: true };
    case 'stopped': // arrêt décidé par le document offscreen (onglet fermé, etc.)
      await afterStop();
      return { ok: true };
    case 'idle': // test de voix terminé, aucune session en cours
      await closeIfIdle();
      return { ok: true };
    default:
      return { ok: false, error: 'message inconnu' };
  }
}

// ------------------------------------------------------- suivi des réglages

chrome.storage.onChanged.addListener(async (changes, area) => {
  if (area !== 'local' || !changes.settings) return;
  if (!(await hasOffscreen())) return;
  try {
    await toOffscreen('settings', await connectionPayload());
  } catch (_) { /* document fermé entre-temps */ }
});

// ---------------------------------------------------------- suivi de l'onglet

chrome.tabs.onRemoved.addListener(async (tabId) => {
  const session = await getSession();
  if (session.tabId !== tabId) return;
  if (await hasOffscreen()) {
    try { await toOffscreen('tabGone', { tabId }); } catch (_) { /* rien */ }
  }
  await afterStop();
});

chrome.tabs.onUpdated.addListener(async (tabId, changeInfo) => {
  if (changeInfo.status !== 'complete') return;
  const session = await getSession();
  if (session.tabId !== tabId || !(await hasOffscreen())) return;
  // Rechargement ou nouvelle page dans l'onglet capturé : la capture continue,
  // mais ce qui était en attente ne correspond plus à ce qui est affiché.
  try { await toOffscreen('navigated', { tabId }); } catch (_) { /* rien */ }
  await injectAdapter(tabId);
});

// ------------------------------------------------ raccourci démarrer / arrêter

// Certaines formations (Brainshark, SCORM…) s'ouvrent dans une fenêtre pop-up
// sans barre d'outils : l'icône de l'extension n'y existe pas. Ce raccourci
// lance ou arrête le doublage de l'onglet affiché sans passer par l'icône.
// Chrome accorde l'autorisation activeTab à l'onglet au moment de l'appui.
const TOGGLE_COMMAND = 'basculer-doublage';

// Exécutée DANS la page : petit message en haut à droite, isolé du site
// (Shadow DOM), qui disparaît tout seul.
function showToast(text, isError) {
  const id = 'doublage-vocal-toast';
  document.getElementById(id)?.remove();
  const host = document.createElement('div');
  host.id = id;
  host.style.cssText = 'position:fixed;top:16px;right:16px;z-index:2147483647;';
  const root = host.attachShadow({ mode: 'closed' });
  const box = document.createElement('div');
  box.textContent = text;
  box.setAttribute('role', 'status');
  box.style.cssText = `max-width:360px;padding:12px 16px;border-radius:8px;font:15px/1.4 system-ui,sans-serif;
    color:#fff;background:${isError ? '#b42318' : '#1a7f37'};box-shadow:0 4px 16px rgba(0,0,0,.3);`;
  root.append(box);
  document.documentElement.append(host);
  setTimeout(() => host.remove(), isError ? 9000 : 4000);
}

async function toast(tabId, text, isError = false) {
  try {
    await chrome.scripting.executeScript({ target: { tabId }, func: showToast, args: [text, isError] });
  } catch (_) { /* page protégée : la pastille de l'icône reste le seul signal */ }
}

const sleep = (ms) => new Promise((r) => { setTimeout(r, ms); });

async function toggleFromShortcut(tab) {
  if (!tab || !Number.isInteger(tab.id)) return;
  const st = await currentState();
  if (st.running && st.tabId === tab.id) {
    await stop();
    await toast(tab.id, 'Doublage arrêté.');
    return;
  }
  const res = await start(tab.id);
  if (!res.ok) {
    await toast(tab.id, res.error, true);
    return;
  }
  await toast(tab.id, 'Doublage démarré. Alt+Maj+D pour arrêter.');
  // Le serveur local répond en général en moins d'une seconde.
  for (let i = 0; i < 8; i++) {
    await sleep(500);
    const now = await currentState();
    if (!now.running) return;
    if (now.server.connected) return;
  }
  await toast(tab.id, 'Serveur local injoignable : lancez scripts\\demarrer-serveur.bat. '
    + 'Le doublage commencera dès qu\'il répondra.', true);
}

chrome.commands.onCommand.addListener((command, tab) => {
  if (command === TOGGLE_COMMAND) toggleFromShortcut(tab).catch((err) => console.error('[doublage]', err));
});

chrome.runtime.onStartup.addListener(() => setBadge('arret'));
chrome.runtime.onInstalled.addListener(() => setBadge('arret'));
