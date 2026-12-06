// Client « interface » du moteur local : appels de méthodes et événements en
// direct (nouvelles interventions, interlocuteurs renommés…).

const PROTOCOL = 1;

export class EngineClient {
  constructor({ port, token, onEvent, onStatus }) {
    this.port = port;
    this.token = token || '';
    this.onEvent = onEvent || (() => {});
    this.onStatus = onStatus || (() => {});
    this.ws = null;
    this.ready = false;
    this.nextId = 1;
    this.pending = new Map();
    this.wanted = true;
    this.delay = 500;
    this.welcome = null;
    this._connect();
  }

  _connect() {
    if (!this.wanted) return;
    let ws;
    try { ws = new WebSocket(`ws://127.0.0.1:${this.port}/ws`); } catch (_) { this._retry(); return; }
    this.ws = ws;
    ws.onopen = () => ws.send(JSON.stringify({ type: 'hello', protocol: PROTOCOL, role: 'ui', token: this.token }));
    ws.onmessage = (ev) => {
      let m;
      try { m = JSON.parse(ev.data); } catch (_) { return; }
      if (m.type === 'welcome') {
        this.ready = true;
        this.delay = 500;
        this.welcome = m;
        this.onStatus({ connected: true, status: m.status, version: m.version });
        return;
      }
      if (m.type === 'rpc') {
        const p = this.pending.get(m.id);
        if (!p) return;
        this.pending.delete(m.id);
        if (m.ok) p.resolve(m.result); else p.reject(new Error(m.error || 'erreur du moteur'));
        return;
      }
      this.onEvent(m);
    };
    ws.onclose = (ev) => {
      if (this.ws === ws) this.ws = null;
      this.ready = false;
      for (const p of this.pending.values()) p.reject(new Error('liaison avec le moteur perdue'));
      this.pending.clear();
      this.onStatus({ connected: false, refused: ev.code === 1008 ? (ev.reason || 'refus') : null });
      this._retry();
    };
    ws.onerror = () => {};
  }

  _retry() {
    if (!this.wanted) return;
    setTimeout(() => this._connect(), this.delay);
    this.delay = Math.min(this.delay * 2, 8000);
  }

  call(method, params = {}, timeoutMs = 60000) {
    if (!this.ready || !this.ws) return Promise.reject(new Error('moteur local non connecté'));
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ type: 'rpc', id, method, params }));
      setTimeout(() => {
        if (this.pending.has(id)) { this.pending.delete(id); reject(new Error('le moteur ne répond pas')); }
      }, timeoutMs);
    });
  }

  close() {
    this.wanted = false;
    if (this.ws) this.ws.close();
  }
}

// Couleurs des interlocuteurs : contrastées sur fond clair, distinguables
// par les daltoniens les plus courants (ordre choisi pour éloigner les voisins).
export const SPEAKER_COLORS = [
  '#0b57d0', // moi
  '#b3261e', '#1e7a3a', '#8a3ffc', '#b06000', '#00639b', '#a8326e',
  '#5b6b00', '#6f4e37', '#00796b', '#c2185b', '#6b6b6b',
];

export function speakerColor(color) {
  return SPEAKER_COLORS[(color || 0) % SPEAKER_COLORS.length];
}

export function fmtTime(wallSeconds) {
  return new Date(wallSeconds * 1000).toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

export function speakerName(sp) {
  if (!sp) return 'Inconnu';
  if (sp.is_me) return sp.name ? `${sp.name} (moi)` : 'Moi';
  if (sp.name) return sp.name;
  const m = /^spk(\d+)$/.exec(sp.label || '');
  if (m) return `Interlocuteur ${m[1]}`;
  if (sp.label === 'others') return 'Participants';
  return 'Voix non identifiée';
}

// Texte d'une intervention, mots douteux signalés (élément DOM).
export function renderSegmentText(seg, doc = document) {
  const span = doc.createElement('span');
  span.className = 'txt';
  if (seg.kind === 'inaudible') {
    span.classList.add('inaudible');
    span.textContent = '[passage inaudible]';
    span.title = 'De la parole a été détectée, mais rien de fiable n\'a pu en être tiré.';
    return span;
  }
  // Le texte affiché est toujours seg.text, tel quel (ponctuation, glossaire,
  // corrections) ; les mots peu sûrs y sont retrouvés dans l'ordre et soulignés.
  const text = seg.text || '';
  let pos = 0;
  for (const w of seg.words || []) {
    const word = String(w[0]).trim();
    if (!word || !(w[3] < 0.45)) {
      const k = word ? text.indexOf(word, pos) : -1;
      if (k >= 0) { span.append(text.slice(pos, k + word.length)); pos = k + word.length; }
      continue;
    }
    const k = text.indexOf(word, pos);
    if (k < 0) continue; // mot modifié depuis (glossaire) : pas de soulignement
    span.append(text.slice(pos, k));
    const u = doc.createElement('span');
    u.className = 'doubt';
    u.title = `Mot incertain (confiance ${Math.round(w[3] * 100)} %)`;
    u.textContent = word;
    span.append(u);
    pos = k + word.length;
  }
  span.append(text.slice(pos));
  if (seg.uncertain) {
    span.classList.add('uncertain');
    span.title = 'Passage incertain : à vérifier.';
  }
  return span;
}
