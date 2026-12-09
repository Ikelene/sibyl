// Ember (bonfire-server) voice client for a bot account, mirroring the browser client
// (ember-client src/chat/voice.js): instance gateway + chat_rtc_* signalling + Cloudflare
// Realtime SFU over WebRTC (werift), Opus via opusscript.
//
//   const gw = new EmberGateway({ url, token, name, guild }); gw.start();
//   const v = new EmberVoice(gw, channelId);
//   v.on('audio', (userId, pcm48 /* Int16Array, 48 kHz mono */) => ...);
//   v.on('peer-gone', userId => ...);
//   await v.join(); v.sendPcm48(int16x960); await v.leave();

import { EventEmitter } from 'node:events';
import WebSocket from 'ws';
import { RTCPeerConnection, MediaStreamTrack, RtpPacket, RtpHeader, useOPUS } from 'werift';
import OpusScript from 'opusscript';

const RATE = 48000, FRAME = 960; // 20 ms @ 48 kHz
const REQ_TIMEOUT = 20000;
const log = (...a) => console.log(new Date().toISOString(), ...a);
const debug = () => !!process.env.PBX_DEBUG;
const dbg = (...a) => { if (debug()) log('[dbg]', ...a); };
const sleep = ms => new Promise(r => setTimeout(r, ms));

// ---------------------------------------------------------------- gateway
// Discord-style bot gateway (PROTOCOL 14): INSTANCE/bot/gateway, op 10 hello -> op 2 identify ->
// READY. Voice: op 4 joins / leaves a channel (answer = VOICE_SERVER_UPDATE), op 40 carries the
// chat_rtc_* frames, every reply and push comes back as dispatch RTC with our nonce.
const OP = { DISPATCH: 0, HEARTBEAT: 1, IDENTIFY: 2, VOICE: 4, HELLO: 10, ACK: 11, RTC: 40 };

export class EmberGateway extends EventEmitter {
  constructor({ url, token, name = url, guild }) {
    super();
    this.url = String(url).replace(/\/+$/, '');
    this.token = String(token || '').replace(/^Bot\s+/i, '');
    this.guild = String(guild);  // numeric community id (bot API id, not the sid)
    this.name = name;
    this.ws = null; this.ready = false; this.user = null; // user.id = principal "b:<n>" (what people[].userId says)
    this.voice = null;           // the EmberVoice that owns the (single) voice session of this gateway
    this.pending = new Map(); this.seq = 0; this.dseq = null;
    this.backoff = 1000; this.stopped = false;
    this.setMaxListeners(50);
  }

  start() { this.stopped = false; this.connect(); return this; }
  stop() { this.stopped = true; clearTimeout(this.retry); try { this.ws?.close(1000); } catch {} }

  // resolves once READY (or rejects after ms)
  whenReady(ms = 15000) {
    if (this.ready) return Promise.resolve();
    return new Promise((res, rej) => {
      const t = setTimeout(() => { this.off('ready', ok); rej(new Error(`${this.name}: gateway not ready`)); }, ms);
      const ok = () => { clearTimeout(t); res(); };
      this.once('ready', ok);
    });
  }

  connect() {
    if (this.stopped) return;
    const wsUrl = this.url.replace(/^http/, 'ws') + '/bot/gateway';
    const ws = this.ws = new WebSocket(wsUrl, { handshakeTimeout: 15000 });
    let hb = null, acked = true;
    // no resume on this gateway: a new connection simply identifies again, so every reconnect is a fresh session
    ws.on('message', raw => {
      let m; try { m = JSON.parse(raw.toString()); } catch { return; }
      if (!m || typeof m !== 'object') return;
      if (m.s != null) this.dseq = m.s;
      if (m.op === OP.HELLO) {
        const every = Math.max(1000, Number(m.d?.heartbeat_interval) || 41250);
        // the server drops a connection after 2.5 missed intervals; we give up on the socket after a missed ack
        const beat = () => {
          if (!acked) { log(`[${this.name}] heartbeat not acked - reconnecting`); try { ws.terminate(); } catch {} return; }
          acked = false; this.sendOp(OP.HEARTBEAT, this.dseq);
        };
        hb = setInterval(beat, every);
        acked = true;
        ws.send(JSON.stringify({ op: OP.IDENTIFY, d: { token: this.token, intents: 0, properties: { os: process.platform, browser: 'pbx-ember-bridge', device: 'pbx-ember-bridge' } } }));
        return;
      }
      if (m.op === OP.ACK) { acked = true; return; }
      if (m.op === OP.HEARTBEAT) { this.sendOp(OP.HEARTBEAT, this.dseq); return; }
      if (m.op !== OP.DISPATCH) return;
      if (m.t === 'READY') {
        const u = m.d?.user || {};
        this.user = { id: `b:${u.id}`, username: u.username };
        this.ready = true; this.backoff = 1000;
        log(`[${this.name}] gateway ready as ${u.username} (${this.user.id}), guilds ${(m.d?.guilds || []).map(g => g.id).join(',') || 'none'}`);
        this.emit('ready');
        return;
      }
      if (m.t === 'VOICE_SERVER_UPDATE' || m.t === 'RTC') {
        const d = m.d || {};
        if (d.nonce && this.pending.has(d.nonce)) {
          const p = this.pending.get(d.nonce);
          if (d.type === 'chat_error') { this.pending.delete(d.nonce); clearTimeout(p.t); p.rej(Object.assign(new Error(d.error || 'chat_error'), { frame: d })); return; }
          if (p.types.includes(m.t === 'RTC' ? d.type : m.t)) { this.pending.delete(d.nonce); clearTimeout(p.t); p.res(d); return; }
        }
        if (m.t === 'RTC') this.emit('frame', d);
      }
    });
    ws.on('close', (code, reason) => {
      clearInterval(hb);
      const was = this.ready;
      this.ready = false;
      for (const [, p] of this.pending) { clearTimeout(p.t); p.rej(new Error('gateway closed')); }
      this.pending.clear();
      if (this.ws === ws) this.ws = null;
      log(`[${this.name}] gateway closed ${code} ${reason || ''}`.trim());
      if (was) this.emit('down');
      if (this.stopped) return;
      // 4004 = token rejected / reset / bot deleted, 4003 = not (or no longer) in any community: nothing
      // fixes itself quickly, someone has to change the .env or re-add the bot, so only poll slowly
      const wait = code === 4004 ? 300000 : code === 4003 ? 60000 : this.backoff;
      if (code === 4004) log(`[${this.name}] token rejected (4004) - check the token in .env, retrying every 5 min`);
      this.backoff = Math.min(this.backoff * 2, 30000);
      this.retry = setTimeout(() => this.connect(), wait);
    });
    ws.on('error', e => dbg(this.name, 'gateway error', e.message));
  }

  sendOp(op, d) { if (this.ws?.readyState === 1) { try { this.ws.send(JSON.stringify({ op, d })); return true; } catch {} } return false; }

  // op 40: one chat_rtc_* frame for the room we are in (no reply expected)
  send(obj) { return this.sendOp(OP.RTC, obj); }

  _req(op, d, types, label) {
    if (!this.ready) return Promise.reject(new Error(`${this.name}: gateway not ready`));
    const nonce = `pbx${Date.now().toString(36)}${++this.seq}`;
    return new Promise((res, rej) => {
      const t = setTimeout(() => { this.pending.delete(nonce); rej(new Error(`${label} timed out`)); }, REQ_TIMEOUT);
      this.pending.set(nonce, { res, rej, t, types });
      if (!this.sendOp(op, { ...d, nonce })) { this.pending.delete(nonce); clearTimeout(t); rej(new Error('gateway not open')); }
    });
  }

  // op 4: join (or move to) a voice channel -> { room, iceServers, people }; joining again = new sessions
  async joinChannel(channelId) {
    const d = await this._req(OP.VOICE, { guild_id: this.guild, channel_id: String(channelId) }, ['VOICE_SERVER_UPDATE'], 'voice join');
    return { room: d.room, iceServers: d.ice_servers, people: d.people };
  }
  leaveChannel() { return this.sendOp(OP.VOICE, { guild_id: this.guild, channel_id: null }); }

  // send a chat_rtc_* request and wait for its reply (matched by nonce)
  request(type, payload = {}, types = ['chat_rtc_published', 'chat_rtc_offer', 'chat_rtc_ready']) {
    return this._req(OP.RTC, { type, ...payload }, types, type);
  }
}

// ---------------------------------------------------------------- voice room
// Cloudflare hands out stun + turn(s) urls; the SFU is ICE-lite on public addresses, so plain
// STUN / host candidates are enough (TURN udp was tried on staging: it connects too, but it did
// not help with the stuck sessions described at connect(), so it's left out).
const iceFor = list => {
  const out = [];
  for (const s of list || []) for (const u of [].concat(s.urls || s.url || [])) if (/^stun:/.test(u)) out.push({ urls: u });
  return out.length ? out.slice(0, 1) : [{ urls: 'stun:stun.cloudflare.com:3478' }];
};
const newPc = iceServers => new RTCPeerConnection({ iceServers, bundlePolicy: 'max-bundle', codecs: { audio: [useOPUS()], video: [] } });

async function waitIce(pc, ms = 5000) {
  const end = Date.now() + ms;
  while (pc.iceGatheringState !== 'complete' && Date.now() < end) await sleep(25);
}
async function waitConnected(pc, ms = 15000) {
  const end = Date.now() + ms;
  for (;;) {
    const s = pc.connectionState;
    if (s === 'connected') return;
    if (s === 'failed' || s === 'closed') throw new Error('webrtc ' + s);
    if (Date.now() > end) throw new Error(`webrtc connect timed out (${s}, ice ${pc.iceConnectionState})`);
    await sleep(25);
  }
}
const sdpOf = d => ({ type: d.type, sdp: d.sdp });

export class EmberVoice extends EventEmitter {
  constructor(gw, channel) {
    super();
    this.gw = gw; this.channel = String(channel); this.room = null; // the room name comes with VOICE_SERVER_UPDATE
    this.wanted = false;         // we should be in the room (rejoin after gateway / ICE drops)
    this.gen = 0;                // bumps on every (re)join so stale async work can tell
    this.active = false;         // signalling + PCs up
    this.producer = null; this.consumer = null; this.track = null;
    this.mids = new Map();       // receive mid -> { userId, username }
    this.decoders = new Map();   // receive mid -> { opus, lastSeq }
    this.appliedSig = ''; this.people = [];
    this.serial = Promise.resolve();
    this.seq = Math.floor(Math.random() * 65535); this.ts = Math.floor(Math.random() * 2 ** 31);
    this.encoder = new OpusScript(RATE, 1, OpusScript.Application.VOIP);
    try { this.encoder.encoderCTL?.(4002, 32000); } catch {} // OPUS_SET_BITRATE 32 kbps
    this.recoveries = 0; this.stats = { sent: 0, recvPackets: 0, decoded: 0 };
    this.onFrame = m => this.frame(m);
    this.onDown = () => { if (this.active) { log(`[${gw.name}] gateway dropped while in voice`); this.teardown(); } };
    this.onReady = () => { if (this.wanted && !this.active) this.rejoinSoon('gateway reconnected'); };
    gw.on('frame', this.onFrame); gw.on('down', this.onDown); gw.on('ready', this.onReady);
  }

  dispose() { this.gw.off('frame', this.onFrame); this.gw.off('down', this.onDown); this.gw.off('ready', this.onReady); try { this.encoder.delete?.(); } catch {} }

  async join() {
    this.wanted = true; this.recoveries = 0;
    await this.connect();
  }

  // Now and then (~1 in 4 on staging) Cloudflare's SFU never answers the ICE checks of a fresh
  // session: werift gives up after ~1.5 s, and retrying the same session for 12 s didn't help either,
  // while a new session connects right away. So: short connect timeout (a good connect takes ~0.5 s
  // after the answer), then a fresh join. Also retries when the gateway dropped mid-join.
  // chat_error answers (not_a_member, not_allowed, channel_full, ...) are final.
  async connect() {
    for (let attempt = 1; ; attempt++) {
      try { return await this.connectOnce(); } catch (e) {
        if (e.frame || e.message === 'cancelled' || attempt >= 4 || !this.wanted) throw e;
        log(`[${this.gw.name}] ${e.message} - retrying join (${attempt + 1}/4)`);
        this.teardown(true);
        if (!this.gw.ready) await this.gw.whenReady(20000);
      }
    }
  }

  async connectOnce() {
    const gen = ++this.gen;
    const tag = `[${this.gw.name}]`;
    const cancelled = () => { if (gen !== this.gen || !this.wanted) throw new Error('cancelled'); };
    await this.gw.whenReady();
    cancelled();
    this.gw.voice = this; // a bot gateway has one voice session; op 4 again (rejoin) hands out new sessions
    const joined = await this.gw.joinChannel(this.channel);
    this.room = joined.room;
    if (gen !== this.gen || !this.wanted) { if (this.gw.voice === this) { this.gw.voice = null; this.gw.leaveChannel(); } throw new Error('cancelled'); } // left while joining
    const ice = iceFor(joined.iceServers);
    this.active = true; this.connected = false; this.announced = false; this.appliedSig = ''; this.serial = Promise.resolve(); this.subRetries = 0;
    this.mids.clear(); this.decoders.clear();
    const producer = this.producer = newPc(ice), consumer = this.consumer = newPc(ice);
    consumer.ontrack = ev => this.attach(ev.track, ev.transceiver);
    const watch = (pc, label) => pc.connectionStateChange.subscribe(s => {
      dbg(tag, label, s);
      if (pc !== this.producer && pc !== this.consumer) return;
      // tell the room only once our audio can flow: others subscribing to a publish session that
      // never connects get stuck upstream for seconds
      if (s === 'connected' && pc === this.producer) this.announce();
      if (s === 'failed') this.rejoinSoon(`${label} ${s}`);
    });
    watch(producer, 'publish'); watch(consumer, 'receive');
    // publish one audio track
    this.track = new MediaStreamTrack({ kind: 'audio' });
    const tr = producer.addTransceiver(this.track, { direction: 'sendonly' });
    await producer.setLocalDescription(await producer.createOffer());
    await waitIce(producer);
    cancelled();
    const pub = await this.gw.request('chat_rtc_publish', { room: this.room, sessionDescription: sdpOf(producer.localDescription), tracks: [{ mid: String(tr.mid), trackName: 'audio' }] });
    cancelled();
    await producer.setRemoteDescription(pub.sessionDescription);
    this.people = joined.people || [];
    this.queueSubscribe(this.people);
    await waitConnected(producer, 3000);
    cancelled();
    this.connected = true; // only now feed the encoder: werift would otherwise queue stale RTP until DTLS is up
    this.announce();
    log(`${tag} in voice ${this.room}`);
  }

  announce() {
    if (this.announced || !this.active) return;
    this.announced = true;
    this.gw.send({ type: 'chat_rtc_connected', room: this.room });
  }

  frame(m) {
    if (m.room && this.room && m.room !== this.room) return;
    if (this.gw.voice !== this) return;
    if (m.type === 'chat_rtc_room' && this.active) {
      const before = new Set(this.people.map(p => p.userId));
      this.people = m.people || [];
      const now = new Set(this.people.map(p => p.userId));
      for (const id of before) if (!now.has(id)) this.emit('peer-gone', id);
      this.queueSubscribe(this.people);
    } else if (m.type === 'chat_rtc_left' && this.active) { // removed from the community
      log(`[${this.gw.name}] removed from voice: ${m.reason}`);
      this.wanted = false; this.teardown();
    }
  }

  queueSubscribe(people) {
    const gen = this.gen;
    this.serial = this.serial.then(() => this.subscribe(people, gen)).then(() => { this.subRetries = 0; }, e => {
      log(`[${this.gw.name}] subscribe failed: ${e.message}`);
      this.appliedSig = '';
      // an upstream error before our receive PC ever connected = the receive session is gone (older
      // bonfire-servers make it at join and Cloudflare expires it after ~10 s unused): rejoin for a new one
      if (e.frame?.error === 'realtime_upstream' && this.active && gen === this.gen && this.consumer?.connectionState !== 'connected') return this.rejoinSoon('receive session expired');
      // a publisher that just (re)joined can be briefly unsubscribable upstream: try the latest snapshot again
      if (this.active && gen === this.gen && this.subRetries++ < 5) setTimeout(() => { if (this.active && gen === this.gen) this.queueSubscribe(this.people); }, 1000);
    });
    return this.serial;
  }

  // the authoritative snapshot of what we want: everyone else's audio
  async subscribe(people, gen) {
    const live = () => this.active && gen === this.gen && this.consumer;
    if (!live()) return;
    const me = this.gw.user?.id, uniq = new Map();
    // keyed by the publisher's session too, so someone who rejoined (new session) is re-subscribed
    for (const p of people || []) for (const t of p.tracks || []) if (p.userId !== me && t.trackName === 'audio') uniq.set(`${p.userId}:audio:${t.sessionId || ''}`, { userId: p.userId, username: p.username, trackName: 'audio' });
    const sources = [...uniq.values()], sig = [...uniq.keys()].sort().join('|');
    if (sig === this.appliedSig) return;
    const out = await this.gw.request('chat_rtc_subscribe', { room: this.room, sources });
    if (!live()) return;
    if (!out.sessionDescription) { this.appliedSig = sig; return; }
    for (const t of out.tracks || []) if (t?.mid != null) this.mids.set(String(t.mid), { userId: t.userId, username: t.username });
    const consumer = this.consumer;
    await consumer.setRemoteDescription(out.sessionDescription);
    await consumer.setLocalDescription(await consumer.createAnswer());
    await waitIce(consumer);
    if (!live() || this.consumer !== consumer) return;
    try {
      await this.gw.request('chat_rtc_answer', { room: this.room, session: 'receive', sessionDescription: sdpOf(consumer.localDescription) });
    } catch (e) {
      // Cloudflare's renegotiate waits for our receive PC to connect and answers 410 session_error
      // after ~5 s when it doesn't (same stuck-ICE case as connect()): that receive session is dead,
      // and only a new chat_rtc_join hands out another one.
      if (e.frame && consumer.connectionState !== 'connected') { this.rejoinSoon(`receive session failed (${e.message})`); return; }
      throw e;
    }
    this.appliedSig = sig;
    if (consumer.connectionState !== 'connected') setTimeout(() => { // same ICE flake on the receive side
      if (this.active && this.consumer === consumer && consumer.connectionState !== 'connected') this.rejoinSoon(`receive stuck ${consumer.connectionState}/${consumer.iceConnectionState}`);
    }, 5000);
    dbg(`[${this.gw.name}] subscribed to`, sources.map(s => s.username).join(', ') || 'nobody');
  }

  attach(track, transceiver) {
    if (track.kind !== 'audio') return;
    const mid = String(transceiver?.mid);
    dbg(`[${this.gw.name}] track on mid ${mid}`);
    track.onReceiveRtp.subscribe(rtp => {
      if (!this.active || !this.connected) return; // nothing until the join is complete (a retried join would otherwise leak audio early)
      this.stats.recvPackets++;
      const who = this.mids.get(mid);
      if (!who || !rtp.payload?.length) return;
      let d = this.decoders.get(mid);
      if (!d || d.userId !== who.userId) {
        try { d?.opus.delete?.(); } catch {}
        d = { userId: who.userId, opus: new OpusScript(RATE, 1, OpusScript.Application.VOIP), lastSeq: null };
        this.decoders.set(mid, d);
        log(`[${this.gw.name}] hearing ${who.username} (${who.userId})`);
      }
      const seq = rtp.header.sequenceNumber;
      if (d.lastSeq != null) {
        const diff = (seq - d.lastSeq + 65536) % 65536;
        if (diff === 0 || diff > 32768) return; // duplicate / late packet
      }
      d.lastSeq = seq;
      let pcm;
      try { pcm = d.opus.decode(rtp.payload); } catch (e) { dbg('opus decode', e.message); return; }
      const s = new Int16Array(pcm.buffer.slice(pcm.byteOffset, pcm.byteOffset + pcm.length - (pcm.length % 2)));
      this.stats.decoded++;
      this.emit('audio', who.userId, s);
    });
  }

  // 20 ms of 48 kHz mono Int16 from the phone
  sendPcm48(pcm) {
    if (!this.active || !this.connected || !this.track || pcm.length !== FRAME) return;
    let payload;
    try { payload = this.encoder.encode(Buffer.from(pcm.buffer, pcm.byteOffset, pcm.byteLength), FRAME); } catch (e) { dbg('opus encode', e.message); return; }
    this.seq = (this.seq + 1) & 0xffff; this.ts = (this.ts + FRAME) >>> 0;
    const header = new RtpHeader({ version: 2, payloadType: 111, sequenceNumber: this.seq, timestamp: this.ts, ssrc: 0, marker: false });
    try { this.track.writeRtp(new RtpPacket(header, Buffer.from(payload))); this.stats.sent++; } catch (e) { dbg('writeRtp', e.message); }
  }

  rejoinSoon(why) {
    if (!this.wanted || this.rejoinTimer || this.recoveries >= 3) return;
    this.recoveries++;
    log(`[${this.gw.name}] voice dropped (${why}) - rejoining (${this.recoveries}/3)`);
    this.rejoinTimer = setTimeout(async () => {
      this.rejoinTimer = null;
      if (!this.wanted) return;
      this.teardown(true);
      try { await this.connect(); this.recoveries = 0; this.emit('rejoined'); } catch (e) { log(`[${this.gw.name}] rejoin failed: ${e.message}`); this.teardown(); this.rejoinSoon('rejoin failed'); }
    }, 1000);
  }

  teardown(quiet = false) {
    const was = this.active;
    this.active = false; this.connected = false;
    for (const id of new Set([...this.decoders.values()].map(d => d.userId))) this.emit('peer-gone', id);
    for (const d of this.decoders.values()) { try { d.opus.delete?.(); } catch {} }
    this.decoders.clear(); this.mids.clear(); this.appliedSig = ''; this.people = [];
    try { this.track?.stop(); } catch {}
    for (const pc of [this.producer, this.consumer]) { try { pc?.close(); } catch {} }
    this.producer = this.consumer = this.track = null;
    if (was && !quiet) dbg(`[${this.gw.name}] voice torn down`);
  }

  async leave() {
    this.wanted = false; this.gen++;
    clearTimeout(this.rejoinTimer); this.rejoinTimer = null;
    if (this.gw.voice === this) { this.gw.voice = null; if (this.gw.ready) this.gw.leaveChannel(); }
    this.teardown();
    this.dispose();
  }
}
