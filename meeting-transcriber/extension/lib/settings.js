// Réglages de l'extension (chrome.storage.local, sur ce PC uniquement).

export const DEFAULTS = {
  enginePort: 47900,
  token: '',
  meName: 'Moi',
  langs: ['fr', 'en'],
  glossary: '',
  // Fonctions activables indépendamment.
  transcription: true,
  refine: true,
  summary: true,
  keepAudio: false,
  mic: true,
  diarization: true,
  // Information des participants avant chaque capture.
  askConsent: true,
  consentMessage:
    'Pour information : je transcris cette réunion avec un outil qui fonctionne entièrement sur mon '
    + 'ordinateur (aucun envoi à un service externe), afin de ne rien oublier des décisions et des actions. '
    + 'Dites-le-moi si vous préférez que je ne le fasse pas.',
};

export async function loadSettings() {
  const stored = await chrome.storage.local.get('settings');
  return { ...DEFAULTS, ...(stored.settings || {}) };
}

export async function saveSettings(patch) {
  const cur = await loadSettings();
  const next = { ...cur, ...patch };
  await chrome.storage.local.set({ settings: next });
  return next;
}

// Plateforme devinée d'après l'adresse (pour le titre de la réunion).
export function detectPlatform(url) {
  let host = '';
  try { host = new URL(url).hostname; } catch (_) { return { id: 'inconnue', label: 'Réunion' }; }
  if (host === 'meet.google.com') return { id: 'meet', label: 'Google Meet' };
  if (/(^|\.)teams\.(microsoft|live)\.com$/.test(host) || host.endsWith('teams.cloud.microsoft')) {
    return { id: 'teams', label: 'Microsoft Teams' };
  }
  if (/(^|\.)zoom\.(us|com)$/.test(host) || /(^|\.)zoomgov\.com$/.test(host)) return { id: 'zoom', label: 'Zoom' };
  if (/(^|\.)webex\.com$/.test(host)) return { id: 'webex', label: 'Webex' };
  if (/(^|\.)whereby\.com$/.test(host)) return { id: 'whereby', label: 'Whereby' };
  if (/(^|\.)jit\.si$/.test(host) || host.startsWith('meet.jit')) return { id: 'jitsi', label: 'Jitsi' };
  return { id: 'autre', label: host || 'Réunion' };
}

export function defaultTitle(platformLabel, date = new Date()) {
  const d = date.toLocaleDateString('fr-FR', { weekday: 'long', day: 'numeric', month: 'long' });
  const h = date.toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' });
  return `${platformLabel} — ${d}, ${h}`;
}
