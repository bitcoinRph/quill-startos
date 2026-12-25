"""A scripted stand-in for a Jitsi server: config.js plus a fake lib-jitsi-meet.

Serves over HTTPS (self-signed) the two files the bot page loads from the
Jitsi host. The fake library implements only the API surface the bot uses, with
the event and error names checked against lib-jitsi-meet. Remote audio is real:
an oscillator travels through a local RTCPeerConnection pair, so the bot's
`getOriginalStream()` is a genuine remote WebRTC stream (the Chromium case that
needs the muted media element).

Rooms behave by name: `lobby*` forces MEMBERS_ONLY then admits after joinLobby
(`lobby-deny*` denies, `lobby-hold*` waits forever), `pw*` needs the password `letmein`, `closed*` refuses guests,
`stuck*` never answers, `history*` replays two old chat commands right after the join (one with the
send time lib-jitsi-meet gives replayed history, one without), anything else joins at once. Tests drive the
conference through `window.__fake`: `chat`, `dropConnection`, `dropConference`, `kick`, and for the next
connect attempts `connectFailures` (answer with CONNECTION_FAILED) and `connectStalls` (never answer); ...

Chat: `sendTextMessage` records the line in `__fake.messages` and the room echoes it back to the bot
(`MESSAGE_RECEIVED` with the bot's own id), as a real MUC does.
"""

from __future__ import annotations

import asyncio
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import Response

PASSWORD = "letmein"

FAKE_LIB = r"""
(function () {
  const E = {
    conference: {
      TRACK_ADDED: 'conference.trackAdded', TRACK_REMOVED: 'conference.trackRemoved',
      USER_JOINED: 'conference.userJoined', USER_LEFT: 'conference.userLeft',
      DISPLAY_NAME_CHANGED: 'conference.displayNameChanged', CONFERENCE_JOINED: 'conference.joined',
      CONFERENCE_FAILED: 'conference.failed', KICKED: 'conference.kicked',
      MESSAGE_RECEIVED: 'conference.messageReceived',
    },
    connection: {
      CONNECTION_ESTABLISHED: 'connection.connectionEstablished', CONNECTION_FAILED: 'connection.connectionFailed',
      CONNECTION_DISCONNECTED: 'connection.connectionDisconnected',
    },
  };
  const ERR = {
    conference: {
      MEMBERS_ONLY_ERROR: 'conference.connectionError.membersOnly', PASSWORD_REQUIRED: 'conference.passwordRequired',
      CONFERENCE_ACCESS_DENIED: 'conference.connectionError.accessDenied', CONFERENCE_DESTROYED: 'conference.destroyed',
      AUTHENTICATION_REQUIRED: 'conference.authenticationRequired', NOT_ALLOWED_ERROR: 'conference.connectionError.notAllowed',
      CONFERENCE_MAX_USERS: 'conference.max_users', CONFERENCE_TIME_LIMIT: 'conference.time_limit',
      VIDEOBRIDGE_NOT_AVAILABLE: 'conference.videobridgeNotAvailable', ICE_FAILED: 'conference.iceFailed',
      FOCUS_DISCONNECTED: 'conference.focusDisconnected', FOCUS_LEFT: 'conference.focusLeft',
      GRACEFUL_SHUTDOWN: 'conference.gracefulShutdown',
    },
    connection: {},
  };
  class Emitter {
    constructor() { this.h = {}; }
    addEventListener(ev, fn) { (this.h[ev] = this.h[ev] || []).push(fn); }
    emit(ev, ...a) { (this.h[ev] || []).slice().forEach((fn) => fn(...a)); }
  }
  // The page that loaded this script came from the Quill double; the helper routes below live on the Jitsi origin.
  const ORIGIN = new URL(document.currentScript.src).origin;
  const fake = (window.__fake = { calls: [], participants: new Map(), messages: [], messageTimes: [], remote: {}, connectFailures: 0, connectStalls: 0, botId: 'bot00000' });
  const later = (fn, ms = 20) => setTimeout(fn, ms);

  // freq 'speech': the clip served at /speech.wav, then `fake.speechGapS` (1.5) s of silence, in a loop.
  async function speechSource(ctx) {
    const raw = await (await fetch(ORIGIN + '/speech.wav')).arrayBuffer();
    const clip = await ctx.decodeAudioData(raw);
    const gap = fake.speechGapS === undefined ? 1.5 : fake.speechGapS; // tests set `__fake.speechGapS = 0.1` for near-continuous speech
    const buf = ctx.createBuffer(1, clip.length + Math.round(gap * clip.sampleRate), clip.sampleRate);
    buf.getChannelData(0).set(clip.getChannelData(0));
    const src = ctx.createBufferSource();
    src.buffer = buf; src.loop = true;
    return src;
  }

  async function remoteStream(freq) {
    const ctx = new AudioContext();
    const osc = freq === 'speech' ? await speechSource(ctx) : ctx.createOscillator();
    if (freq !== 'speech') osc.frequency.value = freq;
    const gain = ctx.createGain();
    gain.gain.value = 0.5;
    const dest = ctx.createMediaStreamDestination();
    osc.connect(gain); gain.connect(dest); osc.start();
    const a = new RTCPeerConnection(), b = new RTCPeerConnection();
    a.onicecandidate = (e) => e.candidate && b.addIceCandidate(e.candidate);
    b.onicecandidate = (e) => e.candidate && a.addIceCandidate(e.candidate);
    const got = new Promise((r) => (b.ontrack = (e) => r(e.streams[0])));
    dest.stream.getTracks().forEach((t) => a.addTrack(t, dest.stream));
    await a.setLocalDescription(await a.createOffer());
    await b.setRemoteDescription(a.localDescription);
    await b.setLocalDescription(await b.createAnswer());
    await a.setRemoteDescription(b.localDescription);
    return got;
  }

  class Conference extends Emitter {
    constructor(name, options) {
      super();
      this.name = name; this.options = options; this.joined = false; this.displayName = '';
      fake.conference = this; fake.confOptions = options; fake.roomName = name;
    }
    setDisplayName(n) { this.displayName = n; fake.displayName = n; }
    join(password) {
      fake.joinPassword = password;
      fake.calls.push('join');
      const room = decodeURIComponent(this.name);
      if (room.startsWith('lobby')) return later(() => this.emit(E.conference.CONFERENCE_FAILED, ERR.conference.MEMBERS_ONLY_ERROR));
      if (room.startsWith('pw') && password !== '__PASSWORD__') return later(() => this.emit(E.conference.CONFERENCE_FAILED, ERR.conference.PASSWORD_REQUIRED));
      if (room.startsWith('stuck')) return; // never answers
      if (room.startsWith('secure') && !fake.hostPresent) {
        return later(() => this.emit(E.conference.CONFERENCE_FAILED, ERR.conference.AUTHENTICATION_REQUIRED));
      }
      if (room.startsWith('closed')) return later(() => this.emit(E.conference.CONFERENCE_FAILED, ERR.conference.NOT_ALLOWED_ERROR));
      later(() => {
        this.joined = true;
        this.emit(E.conference.CONFERENCE_JOINED);
        if (room.startsWith('history')) {
          // What a MUC replays to a new joiner: old chat, the first with its delay stamp.
          const old = new Date(Date.now() - 60000).toISOString();
          this.emit(E.conference.MESSAGE_RECEIVED, 'old00000', '/quill stop', old, 'Old Timer');
          this.emit(E.conference.MESSAGE_RECEIVED, 'old00000', '!quill pause', undefined, 'Old Timer');
        }
      });
    }
    joinLobby(name, email) {
      fake.calls.push('joinLobby');
      fake.lobbyName = name;
      if (decodeURIComponent(this.name).startsWith('lobby-hold')) return new Promise(() => {}); // waits forever
      return new Promise((resolve) => later(() => {
        resolve();
        if (!(fake.lobbyDecision === 'deny' || decodeURIComponent(this.name).startsWith('lobby-deny'))) later(() => { this.joined = true; this.emit(E.conference.CONFERENCE_JOINED); }, 300);
        else this.emit(E.conference.CONFERENCE_FAILED, ERR.conference.CONFERENCE_ACCESS_DENIED);
      }));
    }
    getParticipants() { return [...fake.participants.values()]; }
    getParticipantById(id) { return fake.participants.get(id); }
    myUserId() { return fake.botId; }
    sendTextMessage(m) {
      fake.messages.push(m);
      fake.messageTimes.push(Date.now());
      // The page is gone once the bot leaves; the Jitsi host keeps what was said (see FakeJitsi.said).
      fetch(ORIGIN + '/__chat', { method: 'POST', mode: 'no-cors', keepalive: true, body: m }).catch(() => {});
      later(() => this.emit(E.conference.MESSAGE_RECEIVED, fake.botId, m, undefined, this.displayName), 5);
    }
    setReceiverConstraints(c) { fake.receiverConstraints = c; }
    async leave() { fake.calls.push('leave'); this.joined = false; }
  }

  class Connection extends Emitter {
    constructor(appId, token, options) {
      super(); this.options = options; fake.token = token; fake.connectionOptions = options; fake.connection = this;
    }
    connect(o) {
      fake.calls.push('connect'); fake.connectOptions = o; 
      fetch(ORIGIN + '/__connect', { method: 'POST', mode: 'no-cors', keepalive: true, body: '' }).catch(() => {});
      if (fake.connectStalls > 0) { fake.connectStalls--; return; } // the server never answers
      if (fake.connectFailures > 0) {
        fake.connectFailures--;
        return later(() => this.emit(E.connection.CONNECTION_FAILED, 'connection.otherError', 'simulated outage'));
      }
      later(() => this.emit(E.connection.CONNECTION_ESTABLISHED));
    }
    initJitsiConference(name, options) { return new Conference(name, options); }
    async disconnect() {
      fake.calls.push('disconnect');
      later(() => this.emit(E.connection.CONNECTION_DISCONNECTED), 5); // lib-jitsi-meet reports our own disconnect too
    }
  }

  window.JitsiMeetJS = {
    init(o) { fake.initOptions = o; },
    setLogLevel() {}, logLevels: { WARN: 'warn' },
    events: E, errors: ERR, JitsiConnection: Connection,
  };

  // ---- test controls -------------------------------------------------------
  fake.addParticipant = async (id, name, freq, withAudio = true) => {
    const p = { _id: id, _name: name, tracks: [] };
    p.getId = () => id; p.getDisplayName = () => p._name; p.isHidden = () => false;
    p.getTracks = () => p.tracks;
    fake.participants.set(id, p);
    fake.conference.emit(E.conference.USER_JOINED, id, p);
    if (withAudio) {
      const stream = await remoteStream(freq || 440);
      const track = { isLocal: () => false, getType: () => 'audio', getParticipantId: () => id, getOriginalStream: () => stream, isMuted: () => false };
      p.tracks.push(track); p.track = track;
      fake.conference.emit(E.conference.TRACK_ADDED, track);
    }
  };
  fake.removeTrack = (id) => { const p = fake.participants.get(id); if (p && p.track) fake.conference.emit(E.conference.TRACK_REMOVED, p.track); };
  fake.removeParticipant = (id) => {
    const p = fake.participants.get(id);
    if (!p) return;
    if (p.track) fake.conference.emit(E.conference.TRACK_REMOVED, p.track);
    fake.participants.delete(id);
    fake.conference.emit(E.conference.USER_LEFT, id, p);
  };
  fake.rename = (id, name) => { const p = fake.participants.get(id); p._name = name; fake.conference.emit(E.conference.DISPLAY_NAME_CHANGED, id, name); };
  fake.destroy = () => fake.conference.emit(E.conference.CONFERENCE_FAILED, ERR.conference.CONFERENCE_DESTROYED);
  fake.kick = () => fake.conference.emit(E.conference.KICKED, { getId: () => 'mod00000' }, 'removed by a moderator');
  // The XMPP connection drops under a joined bot (network loss).
  fake.dropConnection = () => fake.connection.emit(E.connection.CONNECTION_DISCONNECTED);
  // The conference fails for a reason that is neither a kick nor the room ending.
  fake.dropConference = (error) => fake.conference.emit(E.conference.CONFERENCE_FAILED, error || ERR.conference.ICE_FAILED);
  // A chat message from a participant. `ts` is set only on replayed history.
  fake.chat = (id, text, ts) => {
    const p = fake.participants.get(id);
    fake.conference.emit(E.conference.MESSAGE_RECEIVED, id, text, ts, p ? p._name : id);
  };
})();
""".replace("__PASSWORD__", PASSWORD)


def make_cert(directory: Path) -> tuple[Path, Path]:
    key, crt = directory / "key.pem", directory / "cert.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out", str(crt),
         "-days", "2", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"],
        check=True, capture_output=True,
    )
    return key, crt


@dataclass
class FakeJitsi:
    port: int
    requests: list[str]
    said: list[str] = field(default_factory=list)  # every chat line the bot sent, in order
    connect_times: list[float] = field(default_factory=list)  # time.monotonic() of each connection attempt
    speech: bytes | None = None  # a wav served at /speech.wav for participants added with freq 'speech'

    @property
    def host(self) -> str:
        return f"localhost:{self.port}"

    def url(self, room: str, query: str = "") -> str:
        return f"https://{self.host}/{room}{query}"


async def start_fake_jitsi(tmp: Path):
    """Returns (FakeJitsi, stop coroutine)."""
    key, crt = make_cert(tmp)
    app = FastAPI()
    requests: list[str] = []

    @app.get("/config.js")
    async def config_js():
        requests.append("/config.js")
        body = (
            "var config = {hosts: {domain: 'fake.jitsi', muc: 'muc.fake.jitsi'},"
            " bosh: '/http-bind', websocket: '//localhost:__PORT__/xmpp-websocket', p2p: {enabled: true}, disableAudioLevels: false};"
        )
        return Response(body.replace("__PORT__", str(app.state.port)), media_type="text/javascript")

    @app.get("/libs/lib-jitsi-meet.min.js")
    async def lib():
        requests.append("/libs/lib-jitsi-meet.min.js")
        return Response(FAKE_LIB, media_type="text/javascript")

    jitsi = FakeJitsi(port=0, requests=requests)
    cors = {"Access-Control-Allow-Origin": "*"}

    @app.post("/__chat")
    async def chat(request: Request):
        jitsi.said.append((await request.body()).decode())
        return Response(status_code=204, headers=cors)

    @app.post("/__connect")
    async def connected():
        jitsi.connect_times.append(time.monotonic())
        return Response(status_code=204, headers=cors)

    @app.get("/speech.wav")
    async def speech():
        if jitsi.speech is None:
            return Response(status_code=404, headers=cors)
        return Response(jitsi.speech, media_type="audio/wav", headers=cors)

    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", ssl_keyfile=str(key), ssl_certfile=str(crt))
    )
    task = asyncio.create_task(server.serve())
    for _ in range(300):
        if server.started:
            break
        await asyncio.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    app.state.port = port

    async def stop():
        server.should_exit = True
        await asyncio.wait_for(task, 10)

    jitsi.port = port
    return jitsi, stop
