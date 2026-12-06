// Outils communs au test de bout en bout : vrai Chromium, vraie extension,
// vrai moteur local. À lancer sous un affichage X (xvfb-run) : l'extension
// doit être invoquée par un vrai raccourci clavier (Ctrl+Maj+U) pour que
// Chrome accorde l'autorisation de capturer l'onglet.

import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { execFileSync, spawn } from 'node:child_process';
import path from 'node:path';
import fs from 'node:fs';
import os from 'node:os';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

export const HERE = path.dirname(fileURLToPath(import.meta.url));
export const ROOT = path.resolve(HERE, '../..');
export const EXT = process.env.EXT_DIR || path.join(ROOT, 'extension');
export const PY = process.env.ENGINE_PYTHON || path.join(ROOT, 'engine/.venv/bin/python');
export const PAGE_PORT = Number(process.env.PAGE_PORT || 8779);
export const ENGINE_PORT = 47900; // port par défaut de l'extension
export const EXT_ID = 'dficnlaiiboejcbkbdannbneccbhnmnf'; // fixé par la clé du manifeste
export const DEBUG_PORT = Number(process.env.CDP_PORT || 9334);

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export async function waitFor(label, fn, { timeout = 30000, step = 250 } = {}) {
  const t0 = Date.now();
  let last;
  while (Date.now() - t0 < timeout) {
    try { last = await fn(); if (last) return last; } catch (e) { last = e.message; }
    await sleep(step);
  }
  throw new Error(`délai dépassé (${Math.round((Date.now() - t0) / 1000)} s) : ${label}`
    + (last && typeof last !== 'boolean' ? ` — dernier état : ${JSON.stringify(last).slice(0, 300)}` : ''));
}

// ------------------------------------------------------------------ processus

export function startEngine({ dataDir, extraArgs = [] }) {
  const args = ['-m', 'mt_engine', 'serve', '--data-dir', dataDir, '--port', String(ENGINE_PORT), ...extraArgs];
  const proc = spawn(PY, args, { cwd: path.join(ROOT, 'engine'), stdio: ['ignore', 'pipe', 'pipe'] });
  const lines = [];
  for (const s of [proc.stdout, proc.stderr]) {
    s.setEncoding('utf8');
    s.on('data', (d) => { for (const l of d.split('\n')) if (l.trim()) lines.push(l.trim()); });
  }
  return {
    proc, lines,
    stop: () => new Promise((r) => {
      if (proc.exitCode !== null) return r();
      proc.once('exit', r); proc.kill('SIGINT'); setTimeout(() => { proc.kill('SIGKILL'); r(); }, 5000);
    }),
  };
}

export function startPageServer() {
  const proc = spawn('python3', ['-m', 'http.server', String(PAGE_PORT), '--bind', '127.0.0.1'],
    { cwd: path.join(ROOT, 'test'), stdio: 'ignore' });
  return { stop: () => proc.kill('SIGKILL') };
}

// --------------------------------------------------------------- Chromium

export async function launch({ micWav }) {
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'mt-chrome-'));
  // Équivalent du clic « Autoriser » de l'utilisateur dans la question de
  // Chrome sur la page d'autorisation du micro (Playwright ne peut pas
  // accorder d'autorisation à une origine chrome-extension://).
  fs.mkdirSync(path.join(profile, 'Default'), { recursive: true });
  fs.writeFileSync(path.join(profile, 'Default', 'Preferences'), JSON.stringify({
    profile: { content_settings: { exceptions: { media_stream_mic: {
      [`chrome-extension://${EXT_ID},*`]: { setting: 1 } } } } },
  }));
  const ctx = await chromium.launchPersistentContext(profile, {
    channel: 'chromium', headless: false,
    args: [`--disable-extensions-except=${EXT}`, `--load-extension=${EXT}`,
           '--autoplay-policy=no-user-gesture-required', '--no-sandbox',
           // Micro simulé : Chrome lit ce fichier WAV comme s'il venait du micro.
           // (Pas de « --use-fake-ui-for-media-stream » : avec elle, Chrome
           // refuse la capture d'onglet — « NO_HARDWARE ». L'autorisation du
           // micro est inscrite dans le profil, voir plus haut.)
           ...(process.env.NO_FAKE_MIC ? [] : ['--use-fake-device-for-media-stream', `--use-file-for-fake-audio-capture=${micWav}`]),
           '--window-size=1280,900', '--window-position=0,0',
           `--remote-debugging-port=${DEBUG_PORT}`,
           ...(process.env.CHROME_EXTRA ? process.env.CHROME_EXTRA.split(' ') : [])],
  });
  let [sw] = ctx.serviceWorkers();
  if (!sw) sw = await ctx.waitForEvent('serviceworker', { timeout: 30000 });
  const extId = new URL(sw.url()).host;
  return { ctx, sw, extId, profile };
}

export function invokeExtension() {
  return execFileSync(PY, [path.join(HERE, 'sendkey.py'), 'ctrl+shift+u'], { encoding: 'utf8' }).trim();
}

// ---------------------------------- accès CDP aux contextes de l'extension
// Le panneau latéral et le document « offscreen » ne sont pas des onglets :
// Playwright ne les expose pas ; on passe par le port de débogage.

export async function listTargets() {
  const res = await fetch(`http://127.0.0.1:${DEBUG_PORT}/json/list`);
  return res.json();
}

export async function attach(urlPart, { timeout = 15000 } = {}) {
  const target = await waitFor(`cible ${urlPart}`, async () => {
    const all = await listTargets();
    return all.find((t) => t.url.includes(urlPart) && t.webSocketDebuggerUrl) || false;
  }, { timeout });
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error('CDP injoignable')); });
  let id = 0;
  const pending = new Map();
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    const p = pending.get(msg.id);
    if (p) { pending.delete(msg.id); p(msg); }
  };
  let dead = false;
  ws.onclose = () => { dead = true; for (const p of pending.values()) p({ closed: true }); pending.clear(); };
  const send = (method, params = {}, timeoutMs = 20000) => new Promise((res) => {
    if (dead) return res({ closed: true });
    const n = ++id;
    const t = setTimeout(() => { pending.delete(n); res({ timedOut: true }); }, timeoutMs);
    pending.set(n, (m) => { clearTimeout(t); res(m); });
    ws.send(JSON.stringify({ id: n, method, params }));
  });
  return {
    url: target.url,
    async evaluate(expr, { timeoutMs = 20000 } = {}) {
      const msg = await send('Runtime.evaluate', {
        expression: `(async () => { ${expr} })()`, awaitPromise: true, returnByValue: true, userGesture: true,
      }, timeoutMs);
      if (msg.closed || msg.timedOut) throw new Error(`${urlPart} : cible fermée ou sans réponse`);
      const r = msg.result;
      if (!r) throw new Error(`${urlPart} : réponse CDP vide`);
      if (r.exceptionDetails) {
        throw new Error(`${urlPart} : ${r.exceptionDetails.exception?.description || r.exceptionDetails.text}`);
      }
      return r.result.value;
    },
    async screenshot(file) {
      const msg = await send('Page.captureScreenshot', { format: 'png' });
      if (!msg.result) throw new Error(`${urlPart} : capture d'écran impossible`);
      fs.writeFileSync(file, Buffer.from(msg.result.data, 'base64'));
    },
    close: () => { try { ws.close(); } catch (_) { /* déjà fermé */ } },
  };
}

// --------------------------------------------------------------- journal

const results = [];
export function record(name, ok, detail = '') {
  results.push({ name, ok: !!ok, detail });
  console.log(`  [${ok ? 'OK  ' : 'ECHEC'}] ${name}${detail ? ` — ${detail}` : ''}`);
}
export function summary() {
  const bad = results.filter((r) => !r.ok);
  console.log(`\n===== ${results.length - bad.length}/${results.length} vérifications réussies =====`);
  for (const b of bad) console.log(`  ECHEC : ${b.name} — ${b.detail}`);
  return bad.length === 0;
}
export function allResults() { return results; }
