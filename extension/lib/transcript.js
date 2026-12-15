// Téléchargement de la transcription : choix de la langue et du format
// (TXT, HTML, PDF, SRT). Fonctions pures (testées), sauf `saveFile`.
//
// Rien n'est écrit sur le disque sans un clic de l'utilisateur : le fichier
// est produit dans le navigateur et proposé au téléchargement.

import { buildPdf } from './pdf.js';

const LANG_NAMES = { en: 'anglais', fr: 'français', es: 'espagnol', de: 'allemand', it: 'italien' };

const sorted = (segs) => [...segs].sort((a, b) => a.start - b.start);

export function formatTime(s, withMs = false) {
  const t = Math.max(0, Number(s) || 0);
  const pad = (n, w = 2) => String(n).padStart(w, '0');
  const base = `${pad(Math.floor(t / 3600))}:${pad(Math.floor((t % 3600) / 60))}:${pad(Math.floor(t % 60))}`;
  return withMs ? `${base},${pad(Math.round((t % 1) * 1000) % 1000, 3)}` : base;
}

// Langues proposées. Quand la vidéo est en anglais, « anglais » et « langue
// d'origine » désignent le même texte : un seul choix est proposé.
export function languageChoices(video) {
  const src = (video && video.sourceLang) || 'en';
  const srcName = LANG_NAMES[src] || src;
  const choices = [{ value: 'fr', label: 'Français' }];
  if (src === 'en') {
    choices.push({ value: 'en', label: 'Anglais (langue d\'origine)' });
  } else {
    choices.push({ value: 'origine', label: `Langue d'origine (${srcName})` });
  }
  choices.push({ value: 'bilingue', label: src === 'en' ? 'Français et anglais' : `Français et ${srcName}` });
  return choices;
}

// Ce qui est affiché pour chaque phrase, selon la langue choisie.
function lines(seg, lang) {
  if (lang === 'fr') return [{ lang: 'fr', text: seg.fr || '' }];
  if (lang === 'en' || lang === 'origine') return [{ lang: 'src', text: seg.en || '' }];
  return [{ lang: 'src', text: seg.en || '' }, { lang: 'fr', text: seg.fr || '' }];
}

function langLabel(video, lang) {
  const src = (video && video.sourceLang) || 'en';
  if (lang === 'fr') return 'français';
  if (lang === 'bilingue') return `${LANG_NAMES[src] || src} et français`;
  return LANG_NAMES[src] || src;
}

const SRC_TAG = (video) => ((video && video.sourceLang) || 'en').toUpperCase();

// Nom de fichier : titre, langue et date, sans caractère gênant.
export function exportFileName(video, lang, ext, date = new Date()) {
  const base = String((video && video.title) || 'transcription')
    .normalize('NFD').replace(/[̀-ͯ]/g, '')
    .replace(/[^\w\s-]/g, ' ').trim().replace(/\s+/g, '-').slice(0, 70) || 'transcription';
  const tag = { fr: 'francais', en: 'anglais', origine: 'langue-origine', bilingue: 'bilingue' }[lang] || lang;
  const d = `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
  return `${base}_${tag}_${d}.${ext}`;
}

function header(video, lang, date) {
  return [
    ['Langue', langLabel(video, lang)],
    ['Adresse', (video && video.url) || ''],
    ['Durée de la vidéo', video && video.duration ? formatTime(video.duration) : 'inconnue'],
    ['Exporté le', date.toLocaleString('fr-FR')],
  ];
}

// ---------------------------------------------------------------- formats

export function toText(video, segs, lang, date = new Date()) {
  const out = [(video && video.title) || 'Transcription'];
  for (const [k, v] of header(video, lang, date)) out.push(`${k} : ${v}`);
  out.push('');
  for (const s of sorted(segs)) {
    const ls = lines(s, lang).filter((l) => l.text.trim());
    if (!ls.length) continue;
    if (ls.length === 1 && !s.note) {
      out.push(`[${formatTime(s.start)}] ${ls[0].text}`);
    } else {
      out.push(`[${formatTime(s.start)}]`);
      for (const l of ls) out.push(ls.length > 1 ? `${l.lang === 'fr' ? 'FR' : SRC_TAG(video)} : ${l.text}` : l.text);
      if (s.note) out.push(`Note : ${s.note}`);
      out.push('');
    }
  }
  return `${out.join('\r\n').trimEnd()}\r\n`; // fins de ligne Windows : lisible dans le Bloc-notes
}

export function toSubtitles(video, segs, lang) {
  const out = [];
  let n = 0;
  for (const s of sorted(segs)) {
    const text = lines(s, lang).map((l) => l.text.trim()).filter(Boolean).join('\n');
    if (!text) continue;
    n += 1;
    const end = Math.max(s.end, s.start + 0.8);
    out.push(String(n), `${formatTime(s.start, true)} --> ${formatTime(end, true)}`, text, '');
  }
  return out.join('\r\n');
}

const escHtml = (t) => String(t || '').replace(/[&<>"']/g, (c) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', '\'': '&#39;',
}[c]));

// Lien vers le bon moment de la vidéo, quand le site le permet.
function timeLink(video, t) {
  if (video && video.site === 'youtube' && video.url) {
    try {
      const u = new URL(video.url);
      u.searchParams.set('t', `${Math.floor(t)}s`);
      return u.href;
    } catch (_) { /* adresse invalide : pas de lien */ }
  }
  return '';
}

export function toHtml(video, segs, lang, date = new Date()) {
  const title = (video && video.title) || 'Transcription';
  const htmlLang = lang === 'fr' || lang === 'bilingue' ? 'fr' : ((video && video.sourceLang) || 'en');
  const rows = [];
  for (const s of sorted(segs)) {
    const ls = lines(s, lang).filter((l) => l.text.trim());
    if (!ls.length) continue;
    const href = timeLink(video, s.start);
    const time = href
      ? `<a class="t" href="${escHtml(href)}">${formatTime(s.start)}</a>`
      : `<span class="t">${formatTime(s.start)}</span>`;
    const texts = ls.map((l) => {
      const code = l.lang === 'fr' ? 'fr' : ((video && video.sourceLang) || 'en');
      const tag = ls.length > 1 ? `<span class="tag">${l.lang === 'fr' ? 'FR' : escHtml(code.toUpperCase())}</span>` : '';
      return `<p class="${l.lang === 'fr' ? 'fr' : 'src'}" lang="${escHtml(code)}">${tag}${escHtml(l.text)}</p>`;
    }).join('\n    ') + (s.note ? `\n    <p class="note">Note : ${escHtml(s.note)}</p>` : '');
    rows.push(`  <div class="seg">\n    ${time}\n    ${texts}\n  </div>`);
  }
  const meta = header(video, lang, date)
    .map(([k, v]) => `<li><b>${escHtml(k)}</b> : ${k === 'Adresse' && v ? `<a href="${escHtml(v)}">${escHtml(v)}</a>` : escHtml(v)}</li>`)
    .join('\n    ');
  return `<!doctype html>
<html lang="${escHtml(htmlLang)}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${escHtml(title)}</title>
<style>
  :root { color-scheme: light; }
  body { margin: 0 auto; max-width: 820px; padding: 32px 24px 64px; background: #fff; color: #1b1f24;
    font: 16px/1.6 system-ui, "Segoe UI", Roboto, Arial, sans-serif; }
  h1 { font-size: 24px; line-height: 1.3; margin: 0 0 8px; }
  ul.meta { list-style: none; padding: 0; margin: 0 0 24px; color: #57606a; font-size: 13px; }
  ul.meta a { color: inherit; word-break: break-all; }
  .seg { display: grid; grid-template-columns: 76px 1fr; column-gap: 14px; padding: 10px 0;
    border-top: 1px solid #e3e7eb; break-inside: avoid; }
  .seg > p { grid-column: 2; margin: 0; }
  .t { grid-row: 1 / span 2; font: 600 13px/1.9 ui-monospace, Consolas, monospace; color: #57606a; text-decoration: none; }
  a.t:hover { text-decoration: underline; }
  .src { color: #3d4650; }
  .seg > p.src + p.fr { margin-top: 4px; font-weight: 600; }
  .tag { display: inline-block; min-width: 26px; margin-right: 8px; padding: 0 4px; border-radius: 4px;
    font: 700 11px/18px system-ui, sans-serif; text-align: center; vertical-align: 1px; background: #eef1f4; color: #57606a; }
  .fr .tag { background: #e6f0fb; color: #0b5cad; }
  .note { margin-top: 4px !important; padding: 2px 8px; border-left: 3px solid #d4a72c; color: #6b4b00; font-size: 14px; }
  @media print { body { padding: 0; max-width: none; } a { color: inherit; text-decoration: none; } }
</style>
</head>
<body>
  <h1>${escHtml(title)}</h1>
  <ul class="meta">
    ${meta}
  </ul>
${rows.join('\n')}
</body>
</html>
`;
}

export function toPdfBytes(video, segs, lang, date = new Date()) {
  const title = (video && video.title) || 'Transcription';
  const blocks = [{ text: title, font: 'B', size: 16 }];
  header(video, lang, date).forEach(([k, v], i) => {
    blocks.push({ text: `${k} : ${v}`, size: 9, color: [0.34, 0.38, 0.42], before: i ? 0 : 6 });
  });
  const tag = SRC_TAG(video);
  let first = true;
  for (const s of sorted(segs)) {
    const ls = lines(s, lang).filter((l) => l.text.trim());
    if (!ls.length) continue;
    blocks.push({ text: formatTime(s.start), font: 'B', size: 9, color: [0.34, 0.38, 0.42],
      before: first ? 16 : 9, keepWithNext: true });
    first = false;
    for (const l of ls) {
      if (ls.length > 1 && l.lang !== 'fr') {
        blocks.push({ text: `${tag} ${l.text}`, font: 'I', size: 10.5, color: [0.27, 0.3, 0.34], indent: 12 });
      } else if (ls.length > 1) {
        blocks.push({ text: `FR ${l.text}`, font: 'R', size: 11, indent: 12, before: 2 });
      } else {
        blocks.push({ text: l.text, size: 11, indent: 12 });
      }
    }
    if (s.note) blocks.push({ text: `Note : ${s.note}`, font: 'I', size: 10, color: [0.42, 0.29, 0], indent: 12, before: 2 });
  }
  return buildPdf({ title, blocks, footer: `${title} — ${langLabel(video, lang)}` });
}

// Fichier prêt à enregistrer : { name, mime, data (texte ou octets) }.
export function buildExport(video, segs, lang, format, date = new Date()) {
  switch (format) {
    case 'txt':
      return { name: exportFileName(video, lang, 'txt', date), mime: 'text/plain', data: `﻿${toText(video, segs, lang, date)}` };
    case 'html':
      return { name: exportFileName(video, lang, 'html', date), mime: 'text/html', data: toHtml(video, segs, lang, date) };
    case 'srt':
      return { name: exportFileName(video, lang, 'srt', date), mime: 'application/x-subrip', data: `﻿${toSubtitles(video, segs, lang)}` };
    case 'pdf':
      return { name: exportFileName(video, lang, 'pdf', date), mime: 'application/pdf', data: toPdfBytes(video, segs, lang, date) };
    default:
      throw new Error(`format inconnu : ${format}`);
  }
}

// Déclenche le téléchargement (navigateur). Une adresse « data: » ne dépend
// pas de la page qui la crée : le téléchargement aboutit même si la fenêtre
// de l'extension se ferme aussitôt.
export function saveFile({ name, mime, data }) {
  let bytes = data;
  if (typeof data === 'string') bytes = new TextEncoder().encode(data);
  let bin = '';
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  const a = document.createElement('a');
  a.href = `data:${mime}${typeof data === 'string' ? ';charset=utf-8' : ''};base64,${btoa(bin)}`;
  a.download = name;
  document.body.append(a);
  a.click();
  a.remove();
}
