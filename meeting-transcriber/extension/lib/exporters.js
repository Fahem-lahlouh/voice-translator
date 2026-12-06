// Exports d'une réunion : TXT, Markdown, JSON. (Le PDF passe par l'impression
// de Chrome, « Enregistrer au format PDF », avec une feuille de style dédiée.)

import { fmtTime, speakerName } from './engine.js';

function names(meeting) {
  return new Map(meeting.speakers.map((s) => [s.id, speakerName(s)]));
}

function dateLine(meeting) {
  const d = new Date(meeting.started_at * 1000);
  return d.toLocaleString('fr-FR', { dateStyle: 'full', timeStyle: 'short' });
}

function line(seg, who) {
  const txt = seg.kind === 'inaudible' ? '[passage inaudible]' : seg.text;
  const flag = seg.uncertain && seg.kind !== 'inaudible' ? ' [incertain]' : '';
  const conf = seg.speaker_conf === 'incertaine' || seg.speaker_conf === 'probable' ? ' (?)' : '';
  return { time: fmtTime(seg.wall), who: `${who}${conf}`, txt: `${txt}${flag}` };
}

export function toText(meeting) {
  const n = names(meeting);
  const out = [meeting.title, dateLine(meeting), ''];
  for (const seg of meeting.segments) {
    const l = line(seg, n.get(seg.speaker_id) || '?');
    out.push(`${l.time} – ${l.who} : ${l.txt}`);
  }
  return `${out.join('\n')}\n`;
}

const mdEscape = (s) => String(s).replace(/([\\`*_[\]#<>|])/g, '\\$1');

export function toMarkdown(meeting) {
  const n = names(meeting);
  const out = [`# ${mdEscape(meeting.title)}`, '', `*${dateLine(meeting)}*`, '',
    `**Participants :** ${meeting.speakers.map((s) => mdEscape(speakerName(s))).join(', ')}`, '', '## Transcription', ''];
  for (const seg of meeting.segments) {
    const l = line(seg, n.get(seg.speaker_id) || '?');
    out.push(`- \`${l.time}\` **${mdEscape(l.who)}** : ${mdEscape(l.txt)}`);
  }
  return `${out.join('\n')}\n`;
}

export function toJson(meeting) {
  const n = names(meeting);
  return JSON.stringify({
    format: 'transcripteur-reunions/1',
    id: meeting.id,
    title: meeting.title,
    started_at: new Date(meeting.started_at * 1000).toISOString(),
    ended_at: meeting.ended_at ? new Date(meeting.ended_at * 1000).toISOString() : null,
    platform: meeting.platform,
    speakers: meeting.speakers.map((s) => ({ id: s.id, name: speakerName(s), is_me: !!s.is_me })),
    segments: meeting.segments.map((s) => ({
      id: s.id, time: new Date(s.wall * 1000).toISOString(), offset_s: s.t0, duration_s: +(s.t1 - s.t0).toFixed(2),
      speaker: n.get(s.speaker_id) || null, speaker_confidence: s.speaker_conf || null, lang: s.lang,
      kind: s.kind, text: s.text, uncertain: !!s.uncertain, edited: s.original_text != null, refs: s.refs,
    })),
  }, null, 2);
}

export function fileName(meeting, ext) {
  const base = meeting.title.normalize('NFD').replace(/[̀-ͯ]/g, '').replace(/[^\w-]+/g, '_').slice(0, 60);
  return `${base || 'reunion'}.${ext}`;
}

export function download(name, text, mime) {
  const url = URL.createObjectURL(new Blob([text], { type: `${mime};charset=utf-8` }));
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}
