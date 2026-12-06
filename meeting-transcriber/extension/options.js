import { DEFAULTS, loadSettings, saveSettings } from './lib/settings.js';

const $ = (id) => document.getElementById(id);
const BOOLS = ['transcription', 'refine', 'summary', 'keepAudio', 'diarization', 'mic', 'askConsent'];
const TEXTS = ['token', 'meName', 'glossary', 'consentMessage'];

async function load() {
  const s = await loadSettings();
  $('enginePort').value = s.enginePort;
  for (const k of BOOLS) $(k).checked = !!s[k];
  for (const k of TEXTS) $(k).value = s[k] || '';
  for (const c of document.querySelectorAll('.lang')) c.checked = s.langs.includes(c.value);
}

$('save').addEventListener('click', async () => {
  const port = Number($('enginePort').value);
  const langs = [...document.querySelectorAll('.lang')].filter((c) => c.checked).map((c) => c.value);
  if (!Number.isInteger(port) || port < 1024 || port > 65535) {
    $('saved').className = 'komsg';
    $('saved').textContent = 'Port invalide.';
    return;
  }
  const patch = { enginePort: port, langs: langs.length ? langs : DEFAULTS.langs };
  for (const k of BOOLS) patch[k] = $(k).checked;
  for (const k of TEXTS) patch[k] = $(k).value;
  patch.meName = patch.meName.trim() || 'Moi';
  await saveSettings(patch);
  $('saved').className = 'okmsg';
  $('saved').textContent = 'Enregistré. S\'applique à la prochaine transcription.';
});

$('test').addEventListener('click', async () => {
  const out = $('testResult');
  out.textContent = '…';
  try {
    const r = await fetch(`http://127.0.0.1:${Number($('enginePort').value)}/health`, { cache: 'no-store' });
    const t = await r.text();
    out.className = r.ok ? 'okmsg' : 'komsg';
    out.textContent = r.ok ? `Moteur joignable (${t.trim()})` : `Réponse inattendue (${r.status})`;
  } catch (_) {
    out.className = 'komsg';
    out.textContent = 'Moteur injoignable : lancez « demarrer-moteur ».';
  }
});

$('micPerm').addEventListener('click', () => chrome.tabs.create({ url: chrome.runtime.getURL('permission.html') }));

load();
