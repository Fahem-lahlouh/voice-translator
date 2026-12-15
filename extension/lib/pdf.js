// Petit générateur de PDF, sans dépendance : texte seul, polices standard
// Helvetica (toujours disponibles dans les lecteurs PDF), encodage WinAnsi
// (Windows-1252, qui couvre le français et l'anglais), mise en page A4 avec
// retour à la ligne, sauts de page et numéros de page.
//
// Les caractères hors Windows-1252 (rares en français et en anglais) sont
// remplacés par un équivalent ou par « ? ».

// Largeurs des caractères 32 à 255 (unités de 1/1000 de point), tirées des
// métriques Adobe des polices Helvetica et Helvetica-Bold (Helvetica-Oblique
// a les mêmes largeurs que Helvetica).
const W_REGULAR = [
  278,278,355,556,556,889,667,191,333,333,389,584,278,333,278,278,556,556,556,556,556,556,556,556,556,556,278,278,
  584,584,584,556,1015,667,667,722,722,667,611,778,722,278,500,667,556,833,722,778,667,778,722,667,611,722,667,944,
  667,667,611,278,278,278,469,556,333,556,556,500,556,556,278,556,556,222,222,500,222,833,556,556,556,556,333,500,
  278,556,500,722,500,500,500,334,260,334,584,556,556,556,222,556,333,1000,556,556,333,1000,667,333,1000,556,611,556,
  556,222,222,333,333,350,556,1000,333,1000,500,333,944,556,500,667,278,333,556,556,556,556,260,556,333,737,370,556,
  584,333,737,333,400,584,556,556,333,556,537,278,333,556,365,556,834,834,834,611,667,667,667,667,667,667,1000,722,
  667,667,667,667,278,278,278,278,722,722,778,778,778,778,778,584,778,722,722,722,722,667,667,611,556,556,556,556,
  556,556,889,500,556,556,556,556,278,278,278,278,556,556,556,556,556,556,556,584,611,556,556,556,556,500,556,500,
];
const W_BOLD = [
  278,333,474,556,556,889,722,238,333,333,389,584,278,333,278,278,556,556,556,556,556,556,556,556,556,556,333,333,
  584,584,584,611,975,722,722,722,722,667,611,778,722,278,556,722,611,833,722,778,667,778,722,667,611,722,667,944,
  667,667,611,333,278,333,584,556,333,556,611,556,611,556,333,611,611,278,278,556,278,889,611,611,611,611,389,556,
  333,611,556,778,556,556,500,389,280,389,584,556,556,556,278,556,500,1000,556,556,333,1000,667,333,1000,556,611,556,
  556,278,278,500,500,350,556,1000,333,1000,556,333,944,556,500,667,278,333,556,556,556,556,280,556,333,737,370,556,
  584,333,737,333,400,584,556,556,333,611,556,278,333,556,365,556,834,834,834,611,722,722,722,722,722,722,1000,722,
  667,667,667,667,278,278,278,278,722,722,778,778,778,778,778,584,778,722,722,722,722,667,667,611,556,556,556,556,
  556,556,889,556,556,556,556,556,278,278,278,278,611,611,611,611,611,611,611,584,611,611,611,611,611,556,611,556,
];

const FONTS = { R: 'F1', B: 'F2', I: 'F3' };
const PAGE_W = 595.28; // A4, en points
const PAGE_H = 841.89;
const MARGIN = 56;

// Table Unicode → octet Windows-1252.
let cp1252 = null;
function encoder() {
  if (!cp1252) {
    cp1252 = new Map();
    const dec = new TextDecoder('windows-1252');
    for (let b = 32; b < 256; b++) {
      if (b === 127) continue;
      const ch = dec.decode(new Uint8Array([b]));
      if (ch !== '�' && !cp1252.has(ch)) cp1252.set(ch, b);
    }
  }
  return cp1252;
}

const FALLBACK = {
  '‐': '-', '‑': '-', '−': '-', ' ': ' ', ' ': ' ', ' ': ' ',
  '′': '\'', '″': '"', '←': '<-', '→': '->', '\t': ' ', '\n': ' ', '\r': ' ',
};

// Texte → chaîne « binaire » (un caractère = un octet Windows-1252).
export function toWinAnsi(text) {
  const map = encoder();
  let out = '';
  for (const ch of String(text || '').normalize('NFC')) {
    if (map.has(ch)) { out += String.fromCharCode(map.get(ch)); continue; }
    const alt = FALLBACK[ch] !== undefined ? FALLBACK[ch]
      : ch.normalize('NFD').replace(/[̀-ͯ]/g, '');
    for (const c of alt) out += map.has(c) ? String.fromCharCode(map.get(c)) : '?';
  }
  return out;
}

export function textWidth(bytes, font, size) {
  const table = font === 'B' ? W_BOLD : W_REGULAR;
  let w = 0;
  for (let i = 0; i < bytes.length; i++) {
    const c = bytes.charCodeAt(i);
    w += c >= 32 ? table[c - 32] : 556;
  }
  return (w * size) / 1000;
}

// Découpe un texte (déjà en WinAnsi) en lignes tenant dans `max` points.
export function wrap(bytes, font, size, max) {
  const words = bytes.split(' ').filter((x) => x !== '');
  const lines = [];
  let line = '';
  for (const word of words) {
    const candidate = line ? `${line} ${word}` : word;
    if (textWidth(candidate, font, size) <= max) { line = candidate; continue; }
    if (line) lines.push(line);
    // Mot plus long qu'une ligne (adresse, identifiant) : coupé.
    let rest = word;
    while (textWidth(rest, font, size) > max) {
      let n = rest.length - 1;
      while (n > 1 && textWidth(rest.slice(0, n), font, size) > max) n--;
      lines.push(rest.slice(0, n));
      rest = rest.slice(n);
    }
    line = rest;
  }
  if (line || !lines.length) lines.push(line);
  return lines;
}

const esc = (s) => s.replace(/[\\()]/g, (c) => `\\${c}`);

// Chaîne PDF en UTF-16 (métadonnées : titre complet, sans perte).
function utf16Hex(text) {
  let hex = 'FEFF';
  for (let i = 0; i < text.length; i++) hex += text.charCodeAt(i).toString(16).padStart(4, '0').toUpperCase();
  return `<${hex}>`;
}

// Construit le PDF et renvoie ses octets.
// blocks : [{ text, font: 'R'|'B'|'I', size, color: [r, g, b] (0..1),
//             indent, before (espace avant, en points), keepWithNext }]
export function buildPdf({ title = '', blocks = [], footer = '' }) {
  const maxW = PAGE_W - 2 * MARGIN;
  const pages = [[]];
  let y = PAGE_H - MARGIN;
  const bottom = MARGIN + 24; // place pour le pied de page
  const laid = blocks.map((b) => {
    const font = b.font || 'R';
    const size = b.size || 11;
    const indent = b.indent || 0;
    return { ...b, font, size, indent, lines: wrap(toWinAnsi(b.text), font, size, maxW - indent) };
  });
  laid.forEach((b, i) => {
    const lead = b.size * 1.35;
    let need = (b.before || 0) + lead * Math.min(b.lines.length, 2);
    // Un horodatage n'est jamais laissé seul en bas de page.
    if (b.keepWithNext && laid[i + 1]) need += laid[i + 1].size * 1.35 * Math.min(2, laid[i + 1].lines.length);
    if (y - need < bottom && pages[pages.length - 1].length) {
      pages.push([]);
      y = PAGE_H - MARGIN;
    } else {
      y -= b.before || 0;
    }
    for (const line of b.lines) {
      if (y - lead < bottom) {
        pages.push([]);
        y = PAGE_H - MARGIN;
      }
      y -= lead;
      pages[pages.length - 1].push({
        x: MARGIN + b.indent, y: y + b.size * 0.3, text: line, font: b.font, size: b.size, color: b.color || [0, 0, 0],
      });
    }
  });

  // Objets : 1 catalogue, 2 pages, 3-5 polices, 6 infos, puis page + contenu.
  const objs = [];
  const nPages = pages.length;
  const pageIds = pages.map((_, i) => 7 + 2 * i);
  objs[1] = '<< /Type /Catalog /Pages 2 0 R >>';
  objs[2] = `<< /Type /Pages /Kids [${pageIds.map((id) => `${id} 0 R`).join(' ')}] /Count ${nPages} >>`;
  const font = (base) => `<< /Type /Font /Subtype /Type1 /BaseFont /${base} /Encoding /WinAnsiEncoding >>`;
  objs[3] = font('Helvetica');
  objs[4] = font('Helvetica-Bold');
  objs[5] = font('Helvetica-Oblique');
  objs[6] = `<< /Title ${utf16Hex(title)} /Producer ${utf16Hex('Doublage vocal local')} >>`;
  const footerBytes = toWinAnsi(footer);
  pages.forEach((items, i) => {
    const ops = [];
    for (const it of items) {
      ops.push(`BT /${FONTS[it.font]} ${it.size} Tf ${it.color.map((c) => c.toFixed(3)).join(' ')} rg `
        + `${it.x.toFixed(2)} ${it.y.toFixed(2)} Td (${esc(it.text)}) Tj ET`);
    }
    const num = `${i + 1} / ${nPages}`;
    const numX = PAGE_W - MARGIN - textWidth(num, 'R', 8);
    ops.push(`BT /F1 8 Tf 0.450 0.450 0.450 rg ${numX.toFixed(2)} ${(MARGIN - 6).toFixed(2)} Td (${num}) Tj ET`);
    if (footerBytes) {
      const f = wrap(footerBytes, 'R', 8, maxW - 60)[0];
      ops.push(`BT /F1 8 Tf 0.450 0.450 0.450 rg ${MARGIN} ${(MARGIN - 6).toFixed(2)} Td (${esc(f)}) Tj ET`);
    }
    const stream = ops.join('\n');
    objs[pageIds[i]] = `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${PAGE_W} ${PAGE_H}] `
      + `/Resources << /Font << /F1 3 0 R /F2 4 0 R /F3 5 0 R >> >> /Contents ${pageIds[i] + 1} 0 R >>`;
    objs[pageIds[i] + 1] = `<< /Length ${stream.length} >>\nstream\n${stream}\nendstream`;
  });

  // Assemblage : chaque caractère vaut un octet, les positions sont exactes.
  let out = '%PDF-1.4\n%\xe2\xe3\xcf\xd3\n';
  const offsets = [];
  for (let id = 1; id < objs.length; id++) {
    offsets[id] = out.length;
    out += `${id} 0 obj\n${objs[id]}\nendobj\n`;
  }
  const xref = out.length;
  out += `xref\n0 ${objs.length}\n0000000000 65535 f \n`;
  for (let id = 1; id < objs.length; id++) out += `${String(offsets[id]).padStart(10, '0')} 00000 n \n`;
  out += `trailer\n<< /Size ${objs.length} /Root 1 0 R /Info 6 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  const bytes = new Uint8Array(out.length);
  for (let i = 0; i < out.length; i++) bytes[i] = out.charCodeAt(i) & 0xff;
  return bytes;
}
