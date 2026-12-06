// Capture des deux canaux, alignés à l'échantillon près (même AudioContext à
// 16 kHz, même « render quantum ») :
//   entrée 0 = votre micro  (canal « me »)
//   entrée 1 = son de l'onglet de la réunion (canal « others »)
// Conversion en PCM 16 bits mono, envoi par blocs de 100 ms.

const BLOCK = 1600; // 100 ms à 16 kHz

class DualCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buf = [new Int16Array(BLOCK), new Int16Array(BLOCK)];
    this.peak = [0, 0];
    this.n = 0;
    this.port.onmessage = (e) => { if (e.data === 'flush') this.flush(); };
  }

  flush() {
    if (!this.n) return;
    const me = this.buf[0].slice(0, this.n);
    const others = this.buf[1].slice(0, this.n);
    this.port.postMessage({ me: me.buffer, others: others.buffer, peak: this.peak.slice() }, [me.buffer, others.buffer]);
    this.n = 0;
    this.peak = [0, 0];
  }

  process(inputs) {
    // Une entrée débranchée (micro coupé) arrive vide : on écrit du silence,
    // pour que les deux horloges restent alignées.
    const frames = 128;
    for (let i = 0; i < frames; i++) {
      for (let c = 0; c < 2; c++) {
        const inp = inputs[c];
        let v = 0;
        if (inp && inp.length) {
          for (let k = 0; k < inp.length; k++) v += inp[k][i] || 0;
          v /= inp.length;
        }
        const a = v < 0 ? -v : v;
        if (a > this.peak[c]) this.peak[c] = a;
        const s = v > 1 ? 1 : (v < -1 ? -1 : v);
        this.buf[c][this.n] = s < 0 ? s * 0x8000 : s * 0x7fff;
      }
      this.n++;
      if (this.n === BLOCK) {
        const me = this.buf[0];
        const others = this.buf[1];
        this.port.postMessage({ me: me.buffer, others: others.buffer, peak: this.peak.slice() }, [me.buffer, others.buffer]);
        this.buf = [new Int16Array(BLOCK), new Int16Array(BLOCK)];
        this.n = 0;
        this.peak = [0, 0];
      }
    }
    return true;
  }
}

registerProcessor('dual-capture', DualCapture);
