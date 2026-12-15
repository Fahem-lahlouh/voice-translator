// Téléchargement de la transcription : langues, formats, noms de fichiers,
// et validité du PDF produit (structure vérifiée octet par octet).
import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {
  buildExport, exportFileName, languageChoices, toHtml, toPdfBytes, toSubtitles, toText,
} from '../../extension/lib/transcript.js';
import { toWinAnsi, wrap } from '../../extension/lib/pdf.js';

const VIDEO = {
  id: 'youtube:abc', title: 'TIBCO BusinessWorks : « Unit 2 » <Développement>', url: 'https://www.youtube.com/watch?v=abc',
  site: 'youtube', duration: 600, sourceLang: 'en', targetLang: 'fr',
};
const SEGS = [
  { start: 75.2, end: 78, en: 'Right-click on the package.', fr: 'Faites un clic droit sur le paquet.' },
  { start: 72, end: 74.5, en: 'Open TIBCO Business Studio.', fr: 'Ouvrez TIBCO Business Studio.' },
  { start: 80, end: 81, en: '   ', fr: '' },
];
const DATE = new Date(2026, 11, 15, 10, 30);

test('choix de langue : « anglais » et « langue d\'origine » fusionnés pour une vidéo en anglais', () => {
  assert.deepEqual(languageChoices(VIDEO).map((c) => c.value), ['fr', 'en', 'bilingue']);
  assert.deepEqual(languageChoices({ sourceLang: 'es' }).map((c) => c.value), ['fr', 'origine', 'bilingue']);
});

test('nom de fichier : titre, langue et date, sans caractère gênant', () => {
  assert.equal(exportFileName(VIDEO, 'bilingue', 'pdf', DATE), 'TIBCO-BusinessWorks-Unit-2-Developpement_bilingue_2026-12-15.pdf');
  assert.equal(exportFileName(VIDEO, 'fr', 'txt', DATE), 'TIBCO-BusinessWorks-Unit-2-Developpement_francais_2026-12-15.txt');
  assert.equal(exportFileName({}, 'en', 'srt', DATE), 'transcription_anglais_2026-12-15.srt');
});

test('TXT : phrases dans l\'ordre, horodatées, bilingue en phrases alternées', () => {
  const fr = toText(VIDEO, SEGS, 'fr', DATE);
  assert.match(fr, /\[00:01:12\] Ouvrez TIBCO Business Studio\.\r\n\[00:01:15\] Faites un clic droit/);
  assert.doesNotMatch(fr, /Right-click/);
  const bi = toText(VIDEO, SEGS, 'bilingue', DATE);
  assert.match(bi, /\[00:01:12\]\r\nEN : Open TIBCO Business Studio\.\r\nFR : Ouvrez TIBCO Business Studio\.\r\n\r\n\[00:01:15\]/);
  assert.doesNotMatch(bi, /00:01:20/, 'phrase vide ignorée');
  assert.match(bi, /Langue : anglais et français/);
});

test('SRT : horodatages exacts, bilingue = anglais puis français', () => {
  const srt = toSubtitles(VIDEO, SEGS, 'bilingue');
  assert.match(srt, /^1\r\n00:01:12,000 --> 00:01:14,500\r\nOpen TIBCO Business Studio\.\nOuvrez TIBCO Business Studio\.\r\n/);
  assert.match(toSubtitles(VIDEO, SEGS, 'en'), /^1\r\n00:01:12,000 --> 00:01:14,500\r\nOpen TIBCO Business Studio\.\r\n\r\n2\r\n00:01:15,200/);
  assert.equal(toSubtitles(VIDEO, SEGS, 'fr').split('-->').length - 1, 2);
});

test('HTML : texte échappé, liens vers le bon moment (YouTube), deux langues balisées', () => {
  const html = toHtml(VIDEO, SEGS, 'bilingue', DATE);
  assert.match(html, /<title>TIBCO BusinessWorks : « Unit 2 » &lt;Développement&gt;<\/title>/);
  assert.doesNotMatch(html, /<Développement>/);
  assert.match(html, /href="https:\/\/www\.youtube\.com\/watch\?v=abc&amp;t=72s">00:01:12<\/a>/);
  assert.match(html, /<p class="src" lang="en"><span class="tag">EN<\/span>Open TIBCO/);
  assert.match(html, /<p class="fr" lang="fr"><span class="tag">FR<\/span>Ouvrez TIBCO/);
  assert.doesNotMatch(toHtml({ ...VIDEO, site: 'udemy' }, SEGS, 'fr', DATE), /<a class="t"/);
});

test('PDF : encodage des accents, coupure des lignes', () => {
  assert.equal(toWinAnsi('é œ € « » ’'), '\xe9 \x9c \x80 \xab \xbb \x92');
  assert.equal(toWinAnsi('→ ✓'), '-> ?');
  const lines = wrap(toWinAnsi('mot '.repeat(100)), 'R', 11, 200);
  assert.ok(lines.length > 5 && lines.every((l) => l.length <= 50));
});

function checkPdfStructure(bytes) {
  const s = Buffer.from(bytes).toString('latin1');
  assert.ok(s.startsWith('%PDF-1.4') && s.trimEnd().endsWith('%%EOF'));
  const startxref = Number(s.match(/startxref\n(\d+)/)[1]);
  assert.equal(s.slice(startxref, startxref + 4), 'xref');
  const entries = [...s.slice(startxref).matchAll(/^(\d{10}) 00000 n $/gm)].map((m) => Number(m[1]));
  entries.forEach((off, i) => assert.equal(s.slice(off, off + `${i + 1} 0 obj`.length), `${i + 1} 0 obj`));
  for (const m of s.matchAll(/<< \/Length (\d+) >>\nstream\n/g)) {
    const begin = m.index + m[0].length;
    assert.equal(s.slice(begin + Number(m[1]), begin + Number(m[1]) + 10), '\nendstream');
  }
  return s;
}

test('PDF : structure valide (positions, longueurs), plusieurs pages', () => {
  const many = [];
  for (let i = 0; i < 120; i++) {
    many.push({ start: i * 5, end: i * 5 + 4, en: `Sentence number ${i} with (parentheses) and a backslash \\.`, fr: `Phrase numéro ${i} : élève, œuvre, « guillemets ».` });
  }
  const s = checkPdfStructure(toPdfBytes(VIDEO, many, 'bilingue', DATE));
  const pages = Number(s.match(/\/Count (\d+)/)[1]);
  assert.ok(pages >= 4, `${pages} pages`);
  assert.match(s, /\(EN Sentence number 0 with \\\(parentheses\\\) and a backslash \\\\\.\) Tj/);
  assert.ok(s.includes('Phrase num\xe9ro 0 : \xe9l\xe8ve, \x9cuvre, \xab guillemets \xbb.'));
});

test('PDF lisible par un vrai lecteur (pdftotext), si disponible', (t) => {
  let ok = true;
  try { execFileSync('pdftotext', ['-v'], { stdio: 'ignore' }); } catch (_) { ok = false; }
  if (!ok) { t.skip('pdftotext absent'); return; }
  const f = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'pdf-')), 't.pdf');
  fs.writeFileSync(f, toPdfBytes(VIDEO, SEGS, 'bilingue', DATE));
  const text = execFileSync('pdftotext', ['-enc', 'UTF-8', f, '-']).toString();
  assert.match(text, /TIBCO BusinessWorks : « Unit 2 » <Développement>/);
  assert.match(text, /00:01:12\s+EN Open TIBCO Business Studio\.\s+FR Ouvrez TIBCO Business Studio\./);
});

test('buildExport : un fichier par format, texte avec BOM pour le Bloc-notes', () => {
  for (const fmt of ['txt', 'html', 'srt', 'pdf']) {
    const f = buildExport(VIDEO, SEGS, 'fr', fmt, DATE);
    assert.ok(f.name.endsWith(`_francais_2026-12-15.${fmt}`), f.name);
    assert.ok(f.data.length > 0);
  }
  assert.ok(buildExport(VIDEO, SEGS, 'fr', 'txt', DATE).data.startsWith('﻿'));
  assert.ok(buildExport(VIDEO, SEGS, 'fr', 'pdf', DATE).data instanceof Uint8Array);
  assert.throws(() => buildExport(VIDEO, SEGS, 'fr', 'docx', DATE));
});
