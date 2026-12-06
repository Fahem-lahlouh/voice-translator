// Historique : recherche, consultation, corrections, exports, suppression.

import { EngineClient, fmtTime, renderSegmentText, speakerColor, speakerName } from './lib/engine.js';
import { download, fileName, toJson, toMarkdown, toText } from './lib/exporters.js';
import { loadSettings } from './lib/settings.js';

const $ = (id) => document.getElementById(id);
let engine = null;
let current = null; // réunion affichée

function el(tag, props = {}, ...children) {
  const e = document.createElement(tag);
  Object.assign(e, props);
  e.append(...children);
  return e;
}

function dayStart(v) { return v ? new Date(`${v}T00:00:00`).getTime() / 1000 : null; }

async function refreshList() {
  if (!engine.ready) return;
  const params = { query: $('q').value, speaker: $('who').value };
  const f = dayStart($('from').value);
  const t = dayStart($('to').value);
  if (f !== null) params.from = f;
  if (t !== null) params.to = t + 86400;
  let rows;
  try { rows = await engine.call('list_meetings', params); } catch (e) { $('engineState').textContent = e.message; return; }
  const ul = $('list');
  ul.replaceChildren();
  if (!rows.length) ul.append(el('li', { className: 'muted', textContent: 'Aucune réunion.' }));
  for (const r of rows) {
    const d = new Date(r.started_at * 1000).toLocaleString('fr-FR', { dateStyle: 'medium', timeStyle: 'short' });
    const li = el('li', {}, el('div', { className: 't', textContent: r.title }),
      el('div', { className: 's', textContent: `${d} · ${r.n_segments} interventions${r.status !== 'ended' ? ' · en cours' : ''}` }),
      el('div', { className: 's', textContent: r.speakers || '' }));
    li.dataset.id = r.id;
    if (current && current.id === r.id) li.classList.add('active');
    li.addEventListener('click', () => openMeeting(r.id));
    ul.append(li);
  }
}

async function openMeeting(id) {
  try { current = await engine.call('get_meeting', { id }); } catch (e) { alert(e.message); return; }
  for (const li of document.querySelectorAll('#list li')) li.classList.toggle('active', li.dataset.id === id);
  renderMeeting();
}

function renderMeeting() {
  const m = current;
  const box = $('detail');
  const sp = new Map(m.speakers.map((s) => [s.id, s]));
  const d = new Date(m.started_at * 1000).toLocaleString('fr-FR', { dateStyle: 'full', timeStyle: 'short' });
  const tools = el('div', { className: 'tools' });
  const btn = (label, fn, cls = '') => { const b = el('button', { textContent: label, className: cls }); b.addEventListener('click', fn); tools.append(b); };
  btn('Renommer', async () => {
    const t = prompt('Nouveau titre :', m.title);
    if (t && t.trim()) { await engine.call('rename_meeting', { id: m.id, title: t }); m.title = t.trim(); renderMeeting(); refreshList(); }
  });
  btn('TXT', () => download(fileName(m, 'txt'), toText(m), 'text/plain'));
  btn('Markdown', () => download(fileName(m, 'md'), toMarkdown(m), 'text/markdown'));
  btn('JSON', () => download(fileName(m, 'json'), toJson(m), 'application/json'));
  btn('PDF (imprimer)', () => window.print());
  btn('Supprimer définitivement', async () => {
    if (!confirm(`Supprimer définitivement « ${m.title} » ? La transcription, les interlocuteurs et l'audio éventuel seront effacés. Action irréversible.`)) return;
    try {
      await engine.call('delete_meeting', { id: m.id });
      current = null;
      box.replaceChildren(el('p', { className: 'okmsg', textContent: 'Réunion supprimée.' }));
      refreshList();
    } catch (e) { alert(e.message); }
  }, 'danger');

  const people = el('div', { className: 'people' });
  for (const s of m.speakers) {
    const b = el('button', { textContent: speakerName(s), title: 'Renommer cet interlocuteur' });
    b.style.setProperty('--c', speakerColor(s.color));
    b.addEventListener('click', async () => {
      const name = prompt('Prénom de cet interlocuteur :', s.name || '');
      if (name === null) return;
      await engine.call('rename_speaker', { speaker_id: s.id, name });
      s.name = name.trim() || null;
      renderMeeting();
    });
    people.append(b);
  }

  const list = el('div');
  for (const seg of m.segments) {
    const s = sp.get(seg.speaker_id);
    const row = el('div', { className: 'seg' });
    row.style.setProperty('--c', speakerColor(s ? s.color : 11));
    const edit = el('button', { className: 'edit', textContent: 'Corriger', title: 'Corriger le texte de cette intervention' });
    const meta = el('div', { className: 'meta' }, el('span', { textContent: fmtTime(seg.wall) }),
      el('span', { className: 'who', textContent: speakerName(s) }));
    if (seg.original_text != null) meta.append(el('span', { className: 'conf', textContent: 'corrigé', title: `Texte d'origine : ${seg.original_text}` }));
    meta.append(edit);
    const txt = renderSegmentText(seg);
    edit.addEventListener('click', async () => {
      if (txt.contentEditable !== 'true') {
        txt.textContent = seg.text;
        txt.contentEditable = 'true';
        txt.focus();
        edit.textContent = 'Enregistrer';
        return;
      }
      const text = txt.textContent.trim();
      try {
        await engine.call('update_segment', { segment_id: seg.id, text });
        if (seg.original_text == null) seg.original_text = seg.text;
        seg.text = text;
        seg.words = [];
        seg.uncertain = 0;
        renderMeeting();
      } catch (e) { alert(e.message); }
    });
    row.append(meta, txt);
    list.append(row);
  }
  box.replaceChildren(el('h1', { textContent: m.title }), el('p', { className: 'muted', textContent: d }), tools, people, list);
}

let timer = null;
for (const id of ['q', 'who', 'from', 'to']) {
  $(id).addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(refreshList, 250); });
}

(async () => {
  const s = await loadSettings();
  engine = new EngineClient({
    port: s.enginePort, token: s.token,
    onStatus: (st) => {
      $('engineState').textContent = st.connected ? '' : 'Moteur local non démarré : l\'historique est stocké par le moteur.';
      if (st.connected) refreshList();
    },
    onEvent: (ev) => { if (ev.type === 'state') refreshList(); },
  });
  window.__history = { open: openMeeting, get current() { return current; } };
})();
