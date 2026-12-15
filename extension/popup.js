// Popup : commandes et réglages. Elle n'héberge aucun traitement : la fermer
// n'interrompt pas la traduction.

import { loadSettings, saveSettings } from './lib/settings.js';
import * as store from './lib/store.js';
import { buildExport, formatTime, languageChoices, saveFile } from './lib/transcript.js';
import { videoIdentity } from './lib/videoid.js';

const $ = (id) => document.getElementById(id);

const STATUS_LABELS = {
  pret: 'Prêt',
  connexion: 'Connexion au serveur local…',
  chargement: 'Chargement des modèles…',
  capture: 'Écoute de l\'onglet',
  transcription: 'Transcription…',
  traduction: 'Traduction…',
  lecture: 'Lecture de la voix française',
  pause: 'En pause',
  erreur: 'Erreur',
};

const COMPONENT_LABELS = {
  attente: 'en attente',
  telechargement: 'téléchargement',
  chargement: 'chargement en mémoire',
  pret: 'prêt',
  erreur: 'erreur',
};

const UDEMY_ORIGINS = { origins: ['https://www.udemy.com/*'] };

let settings = null;
let state = null;
let currentTab = null;
let busy = false;
let localError = null;
let detectedMode = 'auto';

const MODE_LABELS = {
  film: 'film ou série', formation: 'formation', documentaire: 'documentaire',
  conversation: 'conversation',
};

function sw(type, payload = {}) {
  return chrome.runtime.sendMessage({ target: 'sw', type, ...payload });
}

// ------------------------------------------------------------------- rendu

function render() {
  if (!state || !settings) return;
  const s = state;
  $('status').dataset.status = s.status;
  $('statusText').textContent = STATUS_LABELS[s.status] || s.status;

  const err = localError || (s.error && s.error.message);
  $('alert').hidden = !err;
  $('alert').textContent = err || '';
  $('warning').hidden = !s.warning || !!err;
  $('warning').textContent = s.warning || '';

  const elsewhere = s.running && currentTab && s.tabId !== currentTab.id;
  $('otherTab').hidden = !elsewhere;

  $('start').disabled = busy || (s.running && !elsewhere);
  $('start').textContent = elsewhere ? 'Démarrer sur cet onglet' : 'Démarrer';
  $('pause').disabled = busy || !s.running;
  $('pause').textContent = s.paused ? 'Reprendre' : 'Pause';
  $('pause').setAttribute('aria-pressed', String(!!s.paused));
  $('stop').disabled = busy || !s.running;

  // Progression des modèles (affichée tant que tout n'est pas prêt).
  const comp = s.server.components;
  const showModels = s.server.connected && comp && !s.server.ready;
  $('models').hidden = !showModels;
  if (comp) {
    for (const [key, bar, label] of [['asr', 'pAsr', 'lAsr'], ['mt', 'pMt', 'lMt'], ['tts', 'pTts', 'lTts']]) {
      const c = comp[key] || {};
      const pct = c.state === 'pret' ? 1 : (c.state === 'telechargement' ? c.progress || 0 : (c.state === 'chargement' ? 1 : 0));
      $(bar).value = pct;
      let txt = COMPONENT_LABELS[c.state] || '';
      if (c.state === 'telechargement') txt += ` ${Math.round((c.progress || 0) * 100)} %${c.detail ? ` de ${c.detail}` : ''}`;
      $(label).textContent = txt;
    }
  }

  // Mesures.
  const m = s.metrics;
  const active = s.running && !s.paused;
  $('mLag').textContent = active && m.lag !== null ? `${fmt(m.lag)} s` : '—';
  $('mQueue').textContent = active ? `${fmt(m.queue)} s` : '—';
  $('mLoad').textContent = active && m.rtf ? `${Math.round(m.rtf * 100)} %` : '—';
  $('mLevel').value = active ? Math.min(1, (m.level || 0) * 6) : 0;
  const extra = [];
  if (m.skipped) extra.push(`${m.skipped} passage(s) sauté(s) à la lecture`);
  if (m.dropped) extra.push(`${m.dropped} passage(s) ignoré(s) par manque de puissance`);
  if (m.uncertain) extra.push(`${m.uncertain} passage(s) trop incertain(s) non traduit(s)`);
  if (s.media.autoPaused) extra.push('vidéo en pause automatique : la traduction rattrape son retard');
  $('mExtra').textContent = extra.join(' · ');
  $('mExtra').hidden = !extra.length;

  // Voix proposées par le serveur.
  const voices = s.server.voices || [];
  const sel = $('voice');
  const wanted = voices.length ? voices : [{ id: settings.voice, label: 'Voix du serveur (serveur non connecté)', installed: true }];
  const sig = JSON.stringify(wanted.map((v) => [v.id, v.installed]));
  if (sel.dataset.sig !== sig) {
    sel.dataset.sig = sig;
    sel.textContent = '';
    for (const v of wanted) {
      const o = document.createElement('option');
      o.value = v.id;
      o.textContent = v.installed ? v.label : `${v.label} — non installée`;
      o.disabled = !v.installed;
      sel.appendChild(o);
    }
  }
  sel.value = settings.voice;
  $('testVoice').disabled = !s.server.connected || !s.server.ready;
  $('testVoice').title = $('testVoice').disabled ? 'Le serveur local doit être démarré et prêt.' : '';

  // Synchronisation.
  let mediaInfo = '';
  if (s.running) {
    if (s.media.controllable) {
      mediaInfo = s.media.site === 'udemy'
        ? 'Lecteur Udemy détecté : pause, reprise, sauts et changements de leçon sont suivis.'
        : 'Lecteur vidéo détecté : pause, reprise et sauts sont suivis.';
    } else {
      mediaInfo = 'Aucun lecteur vidéo contrôlable sur cette page : mode générique (son de l\'onglet uniquement). '
        + 'La pause automatique est indisponible.';
    }
  }
  $('mediaInfo').textContent = mediaInfo;
  $('mediaInfo').hidden = !mediaInfo;

  const lib = s.library;
  let libText = '';
  if (s.running && lib && lib.enabled) {
    libText = lib.title ? `Bibliothèque : « ${lib.title} » — ${lib.saved} phrase(s) enregistrée(s)` : 'Bibliothèque : en attente de la vidéo…';
    if (lib.progress !== null && lib.progress !== undefined) libText += `, ${Math.round(lib.progress * 100)} % de la vidéo`;
    if (lib.duplicates) libText += ` (${lib.duplicates} passage(s) déjà connus, non dupliqués)`;
    if (lib.timeBase === 'session') libText += ' — pas de lecteur vidéo : datation depuis le début de la session';
    if (lib.error) libText = lib.error;
  } else if (s.running && lib && !lib.enabled) {
    libText = 'Bibliothèque désactivée : rien n\'est enregistré (voir les options).';
  }
  const sy = s.sync;
  if (s.running && sy && sy.enabled && sy.played) {
    libText += `${libText ? ' · ' : ''}Lecture synchronisée : ${sy.played} phrase(s) calée(s)`
      + (sy.avgError !== null ? `, écart moyen ${fmt(sy.avgError)} s` : '');
  }
  $('libInfo').textContent = libText;
  $('libInfo').hidden = !libText;

  const pr = s.prepare || {};
  $('prepare').hidden = !!pr.active;
  $('prepare').disabled = busy;
  $('cancelPrepare').hidden = !pr.active;
  $('prepBar').hidden = !pr.active;
  $('prepBar').value = pr.progress || 0;
  let prepText = 'Lit la vidéo en accéléré, son coupé, pour tout traduire à l\'avance : '
    + 'ensuite, chaque phrase est doublée pile au bon moment.';
  if (pr.active && pr.phase === 'preparation') {
    prepText = `Préparation : ${Math.round((pr.progress || 0) * 100)} %`
      + (pr.remaining !== null && pr.remaining !== undefined ? ` — environ ${Math.max(1, Math.ceil(pr.remaining / 60))} min restante(s)` : '')
      + (pr.rate === 0 ? ' — en pause, le temps que la traduction rattrape' : ` — lecture × ${String(pr.rate).replace('.', ',')}`);
  } else if (pr.active && pr.phase === 'finalisation') {
    prepText = 'Préparation : traitement des dernières phrases…';
  } else if (pr.phase === 'pret') {
    prepText = `Doublage prêt (${pr.elapsed} s de préparation) : lancez la lecture, chaque phrase sera doublée au bon moment.`;
  } else if (pr.phase === 'annulee') {
    prepText = 'Préparation annulée : les phrases déjà traduites sont conservées.';
  }
  if (pr.error) prepText = pr.error;
  $('prepInfo').textContent = prepText;

  $('lastFr').textContent = s.last.fr || '';
  $('lastEn').textContent = s.last.en || '';

  let info = 'Serveur local : non connecté';
  if (s.server.connected) {
    info = `Serveur local : ${s.server.ready ? 'prêt' : 'préparation'}`
      + (s.server.profile ? ` · profil ${s.server.profile}` : '');
  }
  $('serverInfo').textContent = info;
}

const fmt = (x) => (Math.round(x * 10) / 10).toLocaleString('fr-FR', { minimumFractionDigits: 1 });

function renderSettings() {
  for (const id of ['duck', 'subtitles', 'subtitlesEnglish', 'catchupPause', 'autoSpeedup', 'syncPlayback']) {
    $(id).checked = settings[id];
  }
  for (const id of ['rate', 'originalVolume', 'frenchVolume']) $(id).value = settings[id];
  $('source').value = settings.source;
  $('contentMode').value = settings.contentMode;
  $('modeInfo').textContent = settings.contentMode === 'auto'
    ? (detectedMode !== 'auto'
      ? `Détecté d'après le site : ${MODE_LABELS[detectedMode]}.`
      : 'Réglage général, adapté à tous les contenus.')
    : 'Choisi manuellement.';
  $('target').value = settings.target;
  $('subtitlesEnglish').disabled = !settings.subtitles;
  $('oRate').textContent = `× ${settings.rate.toFixed(2).replace('.', ',')}`;
  $('videoRate').value = settings.videoRate;
  $('oVideoRate').textContent = `× ${settings.videoRate.toFixed(2).replace('.', ',')}`;
  for (const b of document.querySelectorAll('.presets button')) {
    b.setAttribute('aria-pressed', String(Math.abs(Number(b.dataset.rate) - settings.videoRate) < 0.001));
  }
  $('oOrig').textContent = `${Math.round(settings.originalVolume * 100)} %`;
  $('oFr').textContent = `${Math.round(settings.frenchVolume * 100)} %`;
}

// ------------------------------------------------------------------ actions

async function update(patch) {
  settings = await saveSettings(patch);
  renderSettings();
  render();
}

async function withBusy(fn) {
  busy = true;
  localError = null;
  render();
  try {
    const res = await fn();
    if (res && res.ok === false && res.error) localError = res.error;
  } catch (err) {
    localError = String((err && err.message) || err);
  } finally {
    busy = false;
    await refresh();
  }
}

async function refresh() {
  const res = await sw('ui:getState');
  if (res && res.ok) {
    state = res.state;
    settings = res.settings;
    detectedMode = res.detectedMode || 'auto';
  }
  renderSettings();
  render();
}

// --------------------------------------------------- vitesse de la vidéo

let rateTimer = null;
let ratePending = null;

// Appliquée tout de suite à la vidéo de cet onglet (sans pause ni reprise),
// et mémorisée pour les vidéos suivantes.
function setVideoRate(rate) {
  settings = { ...settings, videoRate: rate };
  renderSettings();
  ratePending = rate;
  if (rateTimer) return; // le curseur envoie beaucoup d'événements : un envoi toutes les 80 ms suffit
  rateTimer = setTimeout(async () => {
    rateTimer = null;
    const r = ratePending;
    settings = await saveSettings({ videoRate: r });
    const res = currentTab ? await sw('ui:setVideoRate', { tabId: currentTab.id, rate: r }) : null;
    const info = $('videoRateInfo');
    info.hidden = !(res && res.ok === false);
    info.textContent = res && res.error ? `${res.error} La vitesse est retenue pour la prochaine vidéo doublée.` : '';
  }, 80);
}

// ---------------------------------------------- télécharger la transcription

let dlVideo = null;
let dlSegments = [];

function videoIdForTab() {
  if (state && state.running && currentTab && state.tabId === currentTab.id && state.library && state.library.videoId) {
    return state.library.videoId;
  }
  return currentTab && currentTab.url ? videoIdentity(currentTab.url).id : null;
}

async function loadDownload() {
  const id = videoIdForTab();
  dlVideo = id ? await store.getVideo(id).catch(() => null) : null;
  dlSegments = dlVideo ? await store.getSegments(dlVideo.id).catch(() => []) : [];
  const has = dlSegments.length > 0;
  const last = has ? dlSegments[dlSegments.length - 1].end : 0;
  $('dlInfo').textContent = has
    ? `« ${dlVideo.title} » — ${dlSegments.length} phrase(s), jusqu'à ${formatTime(last)}.`
    : 'Aucune transcription enregistrée pour cette page. Lancez le doublage : les phrases '
      + 's\'enregistrent au fil de la lecture (voir aussi « Ma bibliothèque »).';
  for (const b of document.querySelectorAll('.formats button')) b.disabled = !has;
  const box = $('dlLangs');
  box.querySelectorAll('label').forEach((l) => l.remove());
  const choices = languageChoices(dlVideo || { sourceLang: settings.source });
  let chosen = settings.exportLang;
  if (!choices.some((c) => c.value === chosen)) chosen = chosen === 'origine' || chosen === 'en' ? choices[1].value : 'bilingue';
  for (const c of choices) {
    const input = document.createElement('input');
    Object.assign(input, { type: 'radio', name: 'dlLang', value: c.value, checked: c.value === chosen });
    input.addEventListener('change', () => update({ exportLang: c.value }));
    const label = document.createElement('label');
    label.append(input, c.label);
    box.append(label);
  }
}

async function download(format) {
  const lang = (document.querySelector('input[name="dlLang"]:checked') || {}).value || 'bilingue';
  // Relu au moment du clic : les phrases arrivées entre-temps sont incluses.
  dlSegments = await store.getSegments(dlVideo.id);
  const file = buildExport(dlVideo, dlSegments, lang, format);
  saveFile(file);
  $('dlDone').textContent = `Enregistré dans vos téléchargements : ${file.name}`;
}

function bind() {
  $('start').addEventListener('click', () => withBusy(async () => {
    if (!currentTab) return { ok: false, error: 'Onglet actif introuvable.' };
    return sw('ui:start', { tabId: currentTab.id });
  }));
  $('pause').addEventListener('click', () => withBusy(() => sw(state.paused ? 'ui:resume' : 'ui:pause')));
  $('stop').addEventListener('click', () => withBusy(() => sw('ui:stop')));
  $('prepare').addEventListener('click', () => withBusy(async () => {
    if (!currentTab) return { ok: false, error: 'Onglet actif introuvable.' };
    return sw('ui:prepare', { tabId: currentTab.id });
  }));
  $('cancelPrepare').addEventListener('click', () => withBusy(() => sw('ui:cancelPrepare')));
  $('showTab').addEventListener('click', () => {
    if (state && state.tabId !== null) chrome.tabs.update(state.tabId, { active: true });
  });
  $('testVoice').addEventListener('click', () => sw('ui:testVoice', { voice: settings.voice, rate: settings.rate }));

  for (const id of ['duck', 'subtitles', 'subtitlesEnglish', 'catchupPause', 'autoSpeedup', 'syncPlayback']) {
    $(id).addEventListener('change', (e) => update({ [id]: e.target.checked }));
  }
  for (const id of ['rate', 'originalVolume', 'frenchVolume']) {
    $(id).addEventListener('input', (e) => update({ [id]: Number(e.target.value) }));
  }
  $('videoRate').addEventListener('input', (e) => setVideoRate(Number(e.target.value)));
  for (const b of document.querySelectorAll('.presets button')) {
    b.addEventListener('click', () => setVideoRate(Number(b.dataset.rate)));
  }
  $('dlBox').addEventListener('toggle', () => { if ($('dlBox').open) loadDownload(); });
  for (const b of document.querySelectorAll('.formats button')) {
    b.addEventListener('click', () => download(b.dataset.fmt).catch((err) => {
      $('dlDone').textContent = `Téléchargement impossible : ${err.message || err}`;
    }));
  }
  $('voice').addEventListener('change', (e) => update({ voice: e.target.value }));
  $('source').addEventListener('change', (e) => update({ source: e.target.value }));
  $('contentMode').addEventListener('change', (e) => update({ contentMode: e.target.value }));
  $('target').addEventListener('change', (e) => update({ target: e.target.value }));

  $('udemyGrant').addEventListener('click', async () => {
    // Demandée seulement ici, à l'initiative de l'utilisateur.
    const granted = await chrome.permissions.request(UDEMY_ORIGINS);
    $('udemyBox').hidden = granted;
    if (granted) await sw('ui:reinject');
  });

  chrome.runtime.onMessage.addListener((msg) => {
    if (!msg || msg.target !== 'ui') return;
    if (msg.type === 'state') {
      state = msg.state;
      render();
    }
  });
}

async function init() {
  bind();
  settings = await loadSettings();
  [currentTab] = await chrome.tabs.query({ active: true, currentWindow: true });
  await refresh();
  // Vérifie la présence du serveur local dès l'ouverture (sans rien capturer).
  sw('ui:probe').catch(() => {});
  setInterval(() => { if (!state || !state.running) sw('ui:probe').catch(() => {}); }, 15000);
  // Adaptateur Udemy : proposer l'autorisation durable seulement sur Udemy.
  const onUdemy = currentTab && /^https:\/\/([\w-]+\.)?udemy\.com\//.test(currentTab.url || '');
  if (onUdemy && !(await chrome.permissions.contains(UDEMY_ORIGINS))) $('udemyBox').hidden = false;
}

init();
