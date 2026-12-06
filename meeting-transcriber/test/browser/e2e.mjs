// Test de bout en bout : vrai Chromium + vraie extension + vrai moteur local.
//
//   xvfb-run -a -s "-screen 0 1280x900x24" node test/browser/e2e.mjs
//
// Scénario (réunion technique enregistrée de 89 s, 5 voix, dont « moi ») :
//   1. l'extension est invoquée par le raccourci Ctrl+Maj+U sur l'onglet de
//      la réunion (comme un utilisateur) ; le panneau latéral s'ouvre ;
//   2. « Démarrer » -> la fenêtre d'information des participants s'affiche ;
//      rien ne démarre tant qu'elle n'est pas confirmée ;
//   3. capture : son de l'onglet (autres participants) + micro (simulé par
//      Chrome à partir d'un fichier WAV) ; la pastille passe à « REC » ;
//   4. pause / reprise ; arrêt ; la capture est libérée ;
//   5. contrôle de la transcription : interventions « moi » et « autres »,
//      interlocuteurs distincts, vocabulaire technique, affinage ;
//   6. historique : recherche, renommage, correction, exports, suppression
//      définitive (vérifiée dans le fichier de la base).

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import * as H from './harness.mjs';

const OUT = path.join(H.ROOT, 'test/out');
fs.mkdirSync(OUT, { recursive: true });
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'mt-e2e-'));
const dataDir = path.join(tmp, 'donnees');

// Le micro simulé de Chrome exige un fichier WAV.
const micWav = path.join(tmp, 'micro.wav');
execFileSync(H.PY, ['-c', `import soundfile as sf; x, sr = sf.read(${JSON.stringify(path.join(H.ROOT, 'test/audio/reunion_me.flac'))}); sf.write(${JSON.stringify(micWav)}, x, sr, subtype="PCM_16")`]);
const truth = JSON.parse(fs.readFileSync(path.join(H.ROOT, 'test/audio/reunion.json'), 'utf8'));
const glossary = fs.readFileSync(path.join(H.ROOT, 'test/audio/glossaire.txt'), 'utf8');

const norm = (s) => s.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/[^\w]+/g, ' ').trim();

const engine = H.startEngine({ dataDir });
const pages = H.startPageServer();
let ctx;
let ok = false;

try {
  await H.waitFor('moteur local à l\'écoute', async () => {
    const r = await fetch(`http://127.0.0.1:${H.ENGINE_PORT}/health`).catch(() => null);
    return r && r.ok;
  }, { timeout: 60000 });
  H.record('moteur local démarré', true);

  const L = await H.launch({ micWav });
  ctx = L.ctx;
  const { sw, extId } = L;
  H.record('extension chargée', extId === 'dficnlaiiboejcbkbdannbneccbhnmnf', `identifiant ${extId}`);

  // Réglages de l'utilisateur : prénom, glossaire.
  await sw.evaluate(async (g) => {
    const cur = (await chrome.storage.local.get('settings')).settings || {};
    await chrome.storage.local.set({ settings: { ...cur, meName: 'Said', glossary: g } });
  }, glossary);

  // Autorisation du micro, une fois, sur la page prévue à cet effet.
  if (process.env.NO_FAKE_MIC) await sw.evaluate(async () => {
    const cur = (await chrome.storage.local.get('settings')).settings || {};
    await chrome.storage.local.set({ settings: { ...cur, mic: false } });
  });
  else {
  const perm = await ctx.newPage();
  await perm.goto(`chrome-extension://${extId}/permission.html`);
  await perm.click('#ask');
  await perm.waitForSelector('#result.okmsg', { timeout: 10000 });
  H.record('micro autorisé depuis la page d\'autorisation', true);
  await perm.close();
  }

  // Onglet de la réunion.
  const meeting = await ctx.newPage();
  await meeting.goto(`http://127.0.0.1:${H.PAGE_PORT}/page/index.html`);
  await meeting.waitForFunction(() => document.getElementById('a').readyState >= 3);
  for (const p of ctx.pages()) if (p !== meeting) await p.close().catch(() => {});
  await meeting.bringToFront();
  await H.sleep(500);

  // 1. Invocation par le raccourci clavier.
  let panel = null;
  for (let i = 0; i < 3 && !panel; i++) {
    H.invokeExtension();
    await H.sleep(1500);
    if ((await H.listTargets()).some((t) => t.url.includes('sidepanel.html'))) panel = await H.attach('sidepanel.html');
  }
  H.record('panneau latéral ouvert par Ctrl+Maj+U', !!panel);
  if (!panel) throw new Error('panneau non ouvert');
  await H.waitFor('panneau prêt', () => panel.evaluate('return !!window.__panel;'));
  await H.waitFor('panneau connecté au moteur', () => panel.evaluate('return document.getElementById("engine").classList.contains("ok");'));
  H.record('panneau connecté au moteur', true);

  // 2. Information des participants : rien ne démarre sans confirmation.
  await panel.evaluate('document.getElementById("btnStart").click(); return true;');
  await H.waitFor('fenêtre d\'information', () => panel.evaluate('return document.getElementById("consentDlg").open;'));
  const okDisabled = await panel.evaluate('return document.getElementById("consentOk").disabled;');
  H.record('information des participants demandée avant toute capture', okDisabled,
    'bouton « Démarrer la transcription » inactif tant que la case n\'est pas cochée');
  // Annuler : aucune capture.
  await panel.evaluate('document.getElementById("consentDlg").close("cancel"); return true;');
  await H.sleep(800);
  const afterCancel = await sw.evaluate(async () => (await chrome.runtime.getContexts({ contextTypes: ['OFFSCREEN_DOCUMENT'] })).length);
  H.record('annulation : aucune capture démarrée', afterCancel === 0);

  await panel.evaluate('document.getElementById("btnStart").click(); return true;');
  await H.waitFor('fenêtre d\'information', () => panel.evaluate('return document.getElementById("consentDlg").open;'));
  await panel.evaluate(`
    const c = document.getElementById("consentCheck"); c.checked = true; c.dispatchEvent(new Event("change"));
    document.getElementById("consentOk").click(); return true;`);
  const st = await H.waitFor('capture en cours', async () => {
    const s = await panel.evaluate('return window.__panel.state;');
    if (s && s.running && s.meetingId) return s;
    const notice = await panel.evaluate('return document.getElementById("notice").textContent;');
    if (notice && !/Démarrage/.test(notice)) throw new Error(`panneau : ${notice}`);
    return false;
  }, { timeout: 60000 }).catch(async (e) => {
    const notice = await panel.evaluate('return document.getElementById("notice").textContent;').catch(() => '?');
    throw new Error(`${e.message} — panneau : « ${notice} »`);
  });
  const t0 = Date.now();
  await meeting.evaluate(() => document.getElementById('a').play());
  H.record('capture démarrée', true, `réunion ${st.meetingId}`);
  const badge = await sw.evaluate(() => chrome.action.getBadgeText({}));
  H.record('indicateur de capture visible (pastille de l\'icône)', badge === 'REC', `pastille « ${badge} »`);
  const captured = await sw.evaluate(() => new Promise((r) => chrome.tabCapture.getCapturedTabs(r)));
  H.record('Chrome signale l\'onglet comme capturé', captured.some((c) => c.status === 'active'));

  // Premières interventions en direct.
  const first = await H.waitFor('première intervention affichée', async () => {
    const segs = await panel.evaluate('return window.__panel.segments();');
    return segs.length ? segs[0] : false;
  }, { timeout: 30000 });
  H.record('transcription en direct affichée dans le panneau', true,
    `après ${((Date.now() - t0) / 1000).toFixed(1)} s : « ${first.text} »`);

  // Le son de la réunion reste audible pour l'utilisateur (relecture).
  await H.sleep(1000);
  const playing = await meeting.evaluate(() => { const a = document.getElementById('a'); return !a.paused && a.currentTime > 0; });
  H.record('la page de réunion continue de jouer pendant la capture', playing);

  // 4. Pause / reprise. (Le micro est réellement fermé pendant la pause ; à la
  // reprise, le micro simulé de Chrome repart du début de son fichier : quelques
  // phrases « moi » apparaissent donc deux fois dans ce test, pas en réalité.)
  await H.sleep(20000);
  await panel.evaluate('document.getElementById("btnPause").click(); return true;');
  await H.waitFor('pause', () => panel.evaluate('return window.__panel.state.paused;'));
  const pBadge = await sw.evaluate(() => chrome.action.getBadgeText({}));
  H.record('pause', pBadge === 'II', `pastille « ${pBadge} »`);
  await H.sleep(1000);
  const micDuringPause = await panel.evaluate('return window.__panel.state.mic;');
  await H.sleep(4000);
  await panel.evaluate('document.getElementById("btnPause").click(); return true;');
  await H.waitFor('reprise', () => panel.evaluate('return !window.__panel.state.paused && window.__panel.state.running;'));
  const micAfter = await H.waitFor('micro rouvert', () => panel.evaluate('const m = window.__panel.state.mic; return m && m.active ? m : false;'), { timeout: 10000 }).catch(() => null);
  H.record('micro réellement libéré pendant la pause, rouvert à la reprise', micDuringPause && !micDuringPause.active && !!micAfter,
    `pendant : ${JSON.stringify(micDuringPause)}`);

  // Fin du son de la réunion, puis arrêt.
  await meeting.waitForFunction(() => document.getElementById('a').ended, null, { timeout: 120000 });
  await H.sleep(2500);
  await panel.evaluate('document.getElementById("btnStop").click(); return true;');
  await H.waitFor('arrêt', () => panel.evaluate('return !window.__panel.state.running;'), { timeout: 120000 });
  await H.sleep(1000);
  const offAfter = await sw.evaluate(async () => (await chrome.runtime.getContexts({ contextTypes: ['OFFSCREEN_DOCUMENT'] })).length);
  const capAfter = await sw.evaluate(() => new Promise((r) => chrome.tabCapture.getCapturedTabs(r)));
  const badgeAfter = await sw.evaluate(() => chrome.action.getBadgeText({}));
  H.record('arrêt : capture et micro libérés', offAfter === 0 && !capAfter.some((c) => c.status === 'active') && badgeAfter === '',
    `documents de capture ${offAfter}, onglets capturés ${capAfter.filter((c) => c.status === 'active').length}, pastille « ${badgeAfter} »`);
  await panel.screenshot(path.join(OUT, 'panneau_fin.png')).catch(() => {});

  // 5. Contrôle de la transcription via l'historique (attente de l'affinage).
  const hist = await ctx.newPage();
  await hist.goto(`chrome-extension://${extId}/history.html`);
  await hist.waitForFunction(() => window.__history && document.querySelectorAll('#list li[data-id]').length > 0, null, { timeout: 20000 });
  const mid = st.meetingId;
  let m;
  await H.waitFor('affinage terminé', async () => {
    m = await hist.evaluate(async (id) => { await window.__history.open(id); return window.__history.current; }, mid);
    return m.segments.length && m.segments.every((s) => s.refined || s.channel === undefined) ? m : false;
  }, { timeout: 180000, step: 3000 }).catch(() => null);
  m = await hist.evaluate(async (id) => { await window.__history.open(id); return window.__history.current; }, mid);
  const segs = m.segments;
  const meSegs = segs.filter((s) => s.channel === 'me');
  const otherSegs = segs.filter((s) => s.channel === 'others');
  const others = new Set(otherSegs.map((s) => s.speaker_id));
  const refinedN = segs.filter((s) => s.refined).length;
  H.record('mes interventions (micro) transcrites', meSegs.length >= 4, `${meSegs.length} interventions « Said (moi) »`);
  H.record('interventions des autres (onglet) transcrites', otherSegs.length >= 10, `${otherSegs.length} interventions`);
  H.record('autres participants distingués', others.size >= 3 && others.size <= 6,
    `${others.size} voix trouvées (4 réelles hors moi)`);
  const labels = m.speakers.filter((s) => !s.is_me).map((s) => s.label).sort();
  H.record('interlocuteurs numérotés sans trou', labels.every((l, i) => l === `spk${i + 1}`), labels.join(', '));
  H.record('affinage appliqué', refinedN >= segs.length * 0.8, `${refinedN}/${segs.length} interventions affinées`);
  const all = norm(segs.map((s) => s.text).join(' '));
  const myText = norm(meSegs.map((s) => s.text).join(' '));
  H.record('ma phrase retrouvée et attribuée à moi', myText.includes('livre et teste'), meSegs.map((s) => s.text).slice(0, 2).join(' | '));
  const terms = [...new Set(truth.turns.flatMap((t) => t.terms))];
  const found = terms.filter((t) => all.includes(norm(t)));
  H.record('vocabulaire technique', found.length >= terms.length * 0.6, `${found.length}/${terms.length} : manquants ${terms.filter((t) => !found.includes(t)).join(', ')}`);
  // Nombre d'interventions de la réunion couvertes (pause de 4 s comprise).
  const covered = truth.turns.filter((t) => segs.some((s) => Math.min(s.t1, t.end) > Math.max(s.t0, t.start) - 2));
  H.record('interventions de la réunion couvertes', covered.length >= truth.turns.length - 4,
    `${covered.length}/${truth.turns.length} (une partie tombe pendant la pause)`);

  // 6. Historique : recherche, renommage, correction, exports, suppression.
  await hist.fill('#q', 'Kubernetes');
  await H.sleep(800);
  const hits = await hist.$$eval('#list li[data-id]', (l) => l.map((x) => x.dataset.id));
  H.record('recherche par mot-clé', hits.includes(mid), `« Kubernetes » -> ${hits.length} réunion(s)`);
  await hist.fill('#q', 'mot-introuvable-xyz');
  await H.sleep(800);
  const none = await hist.$$eval('#list li[data-id]', (l) => l.length);
  H.record('recherche sans résultat', none === 0);
  await hist.fill('#q', '');

  const r = await hist.evaluate(async ({ id }) => {
    const { EngineClient } = await import('./lib/engine.js');
    const c = new EngineClient({ port: 47900, token: '' });
    await new Promise((ok) => { const t = setInterval(() => { if (c.ready) { clearInterval(t); ok(); } }, 50); });
    const mm = await c.call('get_meeting', { id });
    const spk = mm.speakers.find((s) => !s.is_me);
    await c.call('rename_meeting', { id, title: 'Point sprint (test)' });
    await c.call('rename_speaker', { speaker_id: spk.id, name: 'Tanguy' });
    const seg = mm.segments.find((s) => s.speaker_id === spk.id);
    await c.call('update_segment', { segment_id: seg.id, text: 'Texte corrigé à la main.' });
    const byWho = await c.call('list_meetings', { speaker: 'Tanguy' });
    const after = await c.call('get_meeting', { id });
    const ex = await import('./lib/exporters.js');
    return {
      title: after.title, byWho: byWho.map((x) => x.id),
      corrected: after.segments.find((s) => s.id === seg.id),
      txt: ex.toText(after), md: ex.toMarkdown(after), json: JSON.parse(ex.toJson(after)),
    };
  }, { id: mid });
  H.record('renommer la réunion', r.title === 'Point sprint (test)');
  H.record('renommer un interlocuteur + recherche par interlocuteur', r.byWho.includes(mid));
  H.record('corriger une intervention (texte d\'origine conservé)',
    r.corrected.text === 'Texte corrigé à la main.' && !!r.corrected.original_text);
  const lineRx = /^\d\d:\d\d:\d\d – Said \(moi\) : /m;
  H.record('export TXT au format « 10:02:20 – Said (moi) : … »', lineRx.test(r.txt) && r.txt.includes('– Tanguy'),
    r.txt.split('\n').slice(3, 5).join(' / '));
  H.record('export Markdown', r.md.startsWith('# Point sprint (test)') && r.md.includes('## Transcription'));
  H.record('export JSON', r.json.format === 'transcripteur-reunions/1' && r.json.segments.length === segs.length);
  fs.writeFileSync(path.join(OUT, 'reunion.txt'), r.txt);
  fs.writeFileSync(path.join(OUT, 'reunion.md'), r.md);
  await H.sleep(800);
  await hist.screenshot({ path: path.join(OUT, 'historique.png'), fullPage: false });

  // Suppression définitive, vérifiée dans le fichier de la base.
  hist.once('dialog', (d) => d.accept());
  await hist.evaluate(async (id) => { await window.__history.open(id); }, mid);
  await hist.click('button.danger');
  await hist.waitForSelector('.okmsg', { timeout: 15000 });
  await H.sleep(500);
  const left = await hist.$$eval('#list li[data-id]', (l) => l.map((x) => x.dataset.id));
  const dbBytes = Buffer.concat(fs.readdirSync(dataDir).filter((f) => f.startsWith('reunions.sqlite3'))
    .map((f) => fs.readFileSync(path.join(dataDir, f))));
  const leaks = ['Kubernetes', 'Confluence', 'Grafana', 'Texte corrigé'].filter((w) => dbBytes.includes(Buffer.from(w)));
  H.record('suppression définitive (liste + fichier de la base)', !left.includes(mid) && leaks.length === 0,
    leaks.length ? `encore présent : ${leaks.join(', ')}` : 'aucune trace dans reunions.sqlite3');

  ok = H.summary();
} catch (e) {
  console.error('\nERREUR :', e.message);
  H.summary();
  console.error('--- journal du moteur (fin) ---\n' + engine.lines.slice(-30).join('\n'));
} finally {
  fs.writeFileSync(path.join(OUT, 'e2e_resultats.json'), JSON.stringify(H.allResults(), null, 1));
  if (ctx) await ctx.close().catch(() => {});
  await engine.stop();
  pages.stop();
}
process.exit(ok ? 0 : 1);
