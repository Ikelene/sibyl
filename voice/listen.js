// Cuts one person's microphone stream into sentences without waiting for silence: fans, typing, TV and people in the background keep
// coming. Every 20 ms frame is compared with that microphone's own background level (learned all the time) AND with how loud the
// person just spoke. The sentence is over once most of the last 0.8 s isn't their voice, so single clicks don't keep it open, and it
// is always cut at MAX seconds.
const FRAME = 320;          // 20 ms at 16 kHz
const PRE = 15;             // 0.3 s kept from before the start
const TAIL = 40;            // 0.8 s decide whether it ended
const MAX = 12 * 50;        // 12 s
const FLOOR_FRAMES = 200;   // the background level is learned over 4 s
const ABOVE_FLOOR = 8;      // dB
const BELOW_VOICE = 13;     // dB under the person's own level = not them
const QUIETEST = -55;       // dBFS

// low pass + every third sample: 48 kHz -> 16 kHz
const TAPS = 31, FIR = (() => {
  const h = [], m = (TAPS - 1) / 2, fc = 7000 / 48000;
  for (let i = 0; i < TAPS; i++) { const x = i - m; h.push((x ? Math.sin(2 * Math.PI * fc * x) / (Math.PI * x) : 2 * fc) * (0.54 - 0.46 * Math.cos(2 * Math.PI * i / (TAPS - 1)))); }
  const sum = h.reduce((a, b) => a + b, 0);
  return h.map(v => v / sum);
})();

const percentile = (list, p) => { const s = [...list].sort((a, b) => a - b); return s[Math.min(s.length - 1, Math.floor(s.length * p))]; };

export class Listener {
  constructor(onSentence) {
    this.onSentence = onSentence; // (Int16Array 16 kHz)
    this.hist = new Float32Array(TAPS - 1); this.rest = new Int16Array(0);
    this.hp = [0, 0, 0, 0];
    this.levels = []; this.pre = []; this.recent = [];
    this.talk = null;             // { frames, voice: levels of speech frames, n }
    this.last = 0;
  }

  // 48 kHz mono, any length
  push(pcm48, now = Date.now()) {
    this.last = now;
    const x = new Float32Array(this.hist.length + pcm48.length);
    x.set(this.hist); x.set(pcm48, this.hist.length);
    const n = Math.floor(pcm48.length / 3), y = new Int16Array(this.rest.length + n);
    y.set(this.rest);
    for (let i = 0; i < n; i++) { let s = 0; for (let k = 0; k < TAPS; k++) s += FIR[k] * x[i * 3 + k]; y[this.rest.length + i] = Math.max(-32768, Math.min(32767, Math.round(s))); }
    this.hist = x.slice(x.length - this.hist.length);
    let o = 0;
    for (; o + FRAME <= y.length; o += FRAME) this.frame(y.slice(o, o + FRAME));
    this.rest = y.slice(o);
  }

  // call regularly: muted people send nothing at all, that ends a sentence too
  idle(now = Date.now()) { if (this.talk && now - this.last > 700) this.finish(); }

  level(f) { // dBFS above about 150 Hz (hum and rumble don't count)
    let [x1, y1, x2, y2] = this.hp, sq = 0;
    const a = 0.944;
    for (const s of f) { const p = a * (y1 + s - x1); x1 = s; y1 = p; const q = a * (y2 + p - x2); x2 = p; y2 = q; sq += q * q; }
    this.hp = [x1, y1, x2, y2];
    return 10 * Math.log10(sq / f.length / 1073741824 + 1e-10);
  }

  frame(f) {
    const db = this.level(f);
    this.levels.push(db); if (this.levels.length > FLOOR_FRAMES) this.levels.shift();
    const floor = this.levels.length < 10 ? QUIETEST : percentile(this.levels, 0.15);
    let on = db > Math.max(QUIETEST, floor + ABOVE_FLOOR);
    const t = this.talk;
    if (t && t.voice.length >= 10) on = on && db > percentile(t.voice.slice(-150), 0.8) - BELOW_VOICE;
    this.recent.push(on); if (this.recent.length > TAIL) this.recent.shift();
    if (!t) {
      this.pre.push(f); if (this.pre.length > PRE) this.pre.shift();
      if (this.recent.slice(-8).filter(Boolean).length >= 5) { this.talk = { frames: this.pre, voice: [], n: 5 }; this.pre = []; }
      return;
    }
    t.frames.push(f);
    if (on) { t.n++; t.voice.push(db); }
    if (t.frames.length >= TAIL + PRE && this.recent.filter(Boolean).length <= TAIL * 0.2) this.finish();
    else if (t.frames.length >= MAX) this.finish();
  }

  finish() {
    const t = this.talk;
    this.talk = null; this.recent = []; this.pre = [];
    if (t.n < 15) return; // under 0.3 s of voice: a click or a cough
    const out = new Int16Array(t.frames.length * FRAME);
    t.frames.forEach((f, i) => out.set(f, i * FRAME));
    this.onSentence(out);
  }
}
