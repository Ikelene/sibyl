// The voice and ears of a Sibyl bot on Ember: a child process of sibyl_app/voice.py that plays speech into one Ember voice channel and hands back what
// people say there, cut into sentences (listen.js).
// It has no gateway connection of its own. Ember sends slash commands to a bot's NEWEST connection, so a second login would
// steal them: op 4 / op 40 frames go out through the bot's connection instead, and VOICE_SERVER_UPDATE / RTC come back the same way.
// ember.js is the dial-88 bridge's client (pbx-ember-bridge), unchanged.
//
// JSON lines on stdin:  gw {up, user?}, dispatch {name, d}, join {guild, channel, listen}, listen {on}, leave, say {id, pcm (base64, s16le 48 kHz mono)}, stop
// JSON lines on stdout: op {op, d}, joined, join_failed {error}, dropped {reason}, spoke {id},
// heard {user, name, pcm (base64, s16le 16 kHz mono)}. Logs go to stderr.
import readline from 'node:readline';
import { EmberGateway, EmberVoice } from './ember.js';
import { Listener } from './listen.js';

console.log = console.error; // ember.js logs with console.log; stdout is the protocol
const out = o => process.stdout.write(JSON.stringify(o) + '\n');
const FRAME = 960;

class PipeGateway extends EmberGateway {
  connect() {}
  stop() {}
  sendOp(op, d) { if (!this.ready) return false; out({ t: 'op', op, d }); return true; }
  up(user) { this.user = user; this.ready = true; this.emit('ready'); }
  down() {
    const was = this.ready;
    this.ready = false;
    for (const [, p] of this.pending) { clearTimeout(p.t); p.rej(new Error('gateway closed')); }
    this.pending.clear();
    if (was) this.emit('down');
  }
  // same matching as EmberGateway.connect()
  dispatch(name, d) {
    const p = d.nonce && this.pending.get(d.nonce);
    if (p && (d.type === 'chat_error' || p.types.includes(name === 'RTC' ? d.type : name))) {
      this.pending.delete(d.nonce); clearTimeout(p.t);
      if (d.type === 'chat_error') p.rej(Object.assign(new Error(d.error || 'chat_error'), { frame: d })); else p.res(d);
      return;
    }
    if (name === 'RTC') this.emit('frame', d);
  }
}

// with listening off he doesn't subscribe to anyone's audio at all, and shows as deafened so people can see that
class Participant extends EmberVoice {
  constructor(gateway, channel, listen) {
    super(gateway, channel);
    this.listen = listen; this.ears = new Map(); // user id -> Listener
    this.on('audio', (id, pcm) => {
      if (!this.listen) return;
      if (!this.ears.has(id)) this.ears.set(id, new Listener(x => out({ t: 'heard', user: id, name: this.people.find(p => p.userId === id)?.username || 'someone', pcm: Buffer.from(x.buffer, x.byteOffset, x.byteLength).toString('base64') })));
      this.ears.get(id).push(pcm);
    });
    this.on('peer-gone', id => this.ears.delete(id));
  }
  queueSubscribe(people) { return super.queueSubscribe(this.listen ? (people || []).filter(p => !String(p.userId).startsWith('b:')) : []); } // (other bots are never listened to)
  setListen(on) {
    if (this.listen === on) return;
    this.listen = on; this.ears.clear();
    if (this.active) { this.queueSubscribe(this.people); if (this.announced) this.flags(); }
  }
  flags() { this.gw.send({ type: 'chat_voice_mute', room: this.room, muted: false, deafened: !this.listen }); }
  announce() {
    const first = !this.announced && this.active;
    super.announce();
    if (first) this.flags();
  }
}

const gw = new PipeGateway({ url: 'pipe', token: '', name: process.env.JARVIS_VOICE_NAME || 'jarvis-voice', guild: 0 });
let voice = null;
let queue = []; // { id, pcm: Int16Array, pos }
const silence = new Int16Array(FRAME);

function nextFrame() {
  const s = queue[0];
  if (!s) return silence;
  const f = new Int16Array(FRAME);
  f.set(s.pcm.subarray(s.pos, s.pos + FRAME));
  s.pos += FRAME;
  if (s.pos >= s.pcm.length) { queue.shift(); out({ t: 'spoke', id: s.id }); }
  return f;
}

// one frame every 20 ms, silence included (a steady stream keeps the track alive for people who join later). While a dropped
// call is being rejoined nothing is taken from the queue, so the sentence goes on afterwards.
let next = performance.now() + 20;
(function tick() {
  const now = performance.now();
  if (next < now - 200) next = now;
  while (next <= now) { if (voice?.connected) voice.sendPcm48(nextFrame()); next += 20; }
  setTimeout(tick, Math.max(1, next - performance.now()));
})();

async function drop(reason) {
  const v = voice;
  voice = null; queue = [];
  if (v) await v.leave();
  if (reason) out({ t: 'dropped', reason });
}
gw.on('frame', m => { // removed from the call by the server (kicked, no permission any more, out of voice minutes)
  if (m.type === 'chat_rtc_left' && voice && (!m.room || m.room === voice.room)) setImmediate(() => drop(m.reason || 'removed'));
});
setInterval(() => { // ember.js stops after 3 failed rejoins
  if (voice && !voice.joining && gw.ready && !voice.active && !voice.rejoinTimer && voice.recoveries >= 3) drop('connection lost');
}, 2000);

setInterval(() => { for (const l of voice?.ears.values() || []) l.idle(); }, 100);

async function join(m) {
  if (voice) await drop();
  gw.guild = String(m.guild);
  const v = voice = new Participant(gw, m.channel, !!m.listen);
  v.joining = true;
  try {
    await v.join();
    v.joining = false;
    if (voice === v) out({ t: 'joined' });
  } catch (e) {
    if (voice !== v) return;
    await drop();
    out({ t: 'join_failed', error: e.message });
  }
}

const on = {
  gw: m => (m.up ? gw.up(m.user) : gw.down()),
  dispatch: m => gw.dispatch(m.name, m.d || {}),
  join,
  leave: () => drop(),
  listen: m => voice?.setListen(!!m.on),
  stop: () => { queue = []; },
  say: m => {
    const b = Buffer.from(m.pcm, 'base64');
    const pcm = new Int16Array(b.length >> 1);
    for (let i = 0; i < pcm.length; i++) pcm[i] = b.readInt16LE(i * 2);
    if (voice && pcm.length) queue.push({ id: m.id, pcm, pos: 0 });
  },
};
const fail = e => console.error('[helper]', e?.stack || e);
process.on('unhandledRejection', fail);
readline.createInterface({ input: process.stdin }).on('line', line => {
  let m; try { m = JSON.parse(line); } catch { return; }
  try { Promise.resolve(on[m.t]?.(m)).catch(fail); } catch (e) { fail(e); }
}).on('close', () => process.exit(0)); // the bot is gone
