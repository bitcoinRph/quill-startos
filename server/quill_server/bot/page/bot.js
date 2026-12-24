/*
 * Quill Jitsi notetaker: runs inside headless Chromium (see manager.py).
 *
 * Joins a Jitsi conference receive-only with lib-jitsi-meet loaded from the
 * Jitsi server itself, pulls each remote participant's audio through the
 * AudioWorklet and streams 16 kHz PCM16 to Quill's live ingest WebSocket.
 * API names below were checked against lib-jitsi-meet and jitsi-meet sources;
 * see ../README.md for the files.
 *
 * Python talks to this page through `window.quillBotEvent(event)` (page ->
 * Python, exposed by Playwright) and `window.QuillBot` (Python -> page).
 */
(function () {
  'use strict';

  const ASSET_BASE = '/bot/page/';
  const NAME_WAIT_MS = 1500; // wait for a display name before naming a track
  const REANNOUNCE_GAP_MS = 120000;
  const STEP_TIMEOUT_MS = 6000;
  const REPLY_GAP_MS = 2000; // at most one chat reply per gap; a flood of commands gets one answer
  const HISTORY_WINDOW_MS = 2000; // chat the room replays right after joining is not obeyed
  const MARK_TIMEOUT_MS = 5000;
  const LEAVE_NOTICE_MS = 250; // let the leaving line reach the room before the bot disconnects

  const query = new URLSearchParams(location.search);
  const params = {
    internal: query.get('internal') || '',
    host: query.get('host') || '',
    room: query.get('room') || '',
    meeting: query.get('meeting') || '',
    name: query.get('name') || 'Quill Notetaker',
    announce: query.get('announce') === '1',
    commands: query.get('commands') !== '0',
    link: query.get('link') || '', // the meeting's Quill URL; empty without QUILL_PUBLIC_URL
    // Rejoin delays in ms, one per try (Python passes QUILL_BOT's schedule; tests pass short ones).
    reconnect: (query.get('reconnect') || '')
      .split(',')
      .filter((v) => v.trim() !== '')
      .map(Number)
      .filter((n) => Number.isFinite(n) && n >= 0),
    hostRetryMs: Number(query.get('host_retry_ms')) || 10000,
    rejoinMs: Number(query.get('rejoin_ms')) || 60000, // one rejoin try may take this long
  };
  // Secrets are injected by Python as an init script so they never sit in a URL.
  const secrets = window.__quillSecrets || {};

  const state = {
    value: 'starting',
    error: null,
    reason: null,
    others: 0,
    wsOpen: false,
    joined: false,
    paused: false,
    reconnecting: false,
    recovering: false, // between a drop and the next rejoin try
    attempt: 0,
    lostCause: '', // why the bot left the room the first time in this outage
    joinedAt: 0,
    armedAt: Infinity, // commands are obeyed from here on (set when the conference is joined)
  };
  const peers = new Map(); // participant id -> {track, regName, timer, chain}
  const trackOwner = new Map(); // JitsiTrack -> participant id at add time
const earlyTracks = new Set(); // tracks seen before the ingest socket was open
  let connection = null;
  let conference = null;
  let ingest = null;
  let pipeline = null;
  let finishing = null;
  let lastAnnounce = 0;
  let announceTimer = null;
  let generation = 0; // bumped per connection so a dead conference's late events are ignored
  let reconnectTimer = null;
  let attemptTimer = null;
  let dropping = null; // the teardown of a lost connection, while it runs
  const limiter = QuillProtocol.makeLimiter(REPLY_GAP_MS);
  const chat = { handled: 0, replies: 0, dropped: 0 };

  const JM = () => window.JitsiMeetJS;

  function report(event) {
    try {
      if (typeof window.quillBotEvent === 'function') window.quillBotEvent(event);
    } catch (e) {
      /* Python side is gone; nothing to tell */
    }
  }

  function log(msg) {
    console.log('[quill-bot] ' + msg); // Python keeps these lines (see session.py) for failure reports
  }

  function setState(value, extra) {
    state.value = value;
    if (extra && 'error' in extra) state.error = extra.error;
    if (extra && 'reason' in extra) state.reason = extra.reason;
    const el = document.getElementById('status');
    if (el) el.textContent = value + (state.error ? ': ' + state.error : '');
    report(Object.assign({ type: 'state', state: value, error: state.error, reason: state.reason }, extra || {}));
  }

  const withTimeout = (promise, ms, what) =>
    Promise.race([
      Promise.resolve(promise),
      new Promise((_, reject) => setTimeout(() => reject(new Error(what + ' timed out')), ms)),
    ]);

  function loadScript(url) {
    return new Promise((resolve, reject) => {
      const s = document.createElement('script');
      s.src = url;
      s.onload = resolve;
      s.onerror = () => reject(new Error('could not load ' + url));
      document.head.appendChild(s);
    });
  }

  // ---- naming (matches jitsi-meet's room normalisation) --------------------

  function normalizedRoom(room) {
    let r = room;
    try {
      r = decodeURIComponent(r);
    } catch (e) {
      /* not percent-encoded */
    }
    return r.normalize('NFKC').toLowerCase();
  }

  // jitsi-meet getBackendSafeRoomName: encodeURIComponent(normalized).toLowerCase()
  const backendRoomName = (room) => encodeURIComponent(normalizedRoom(room)).toLowerCase();

  /** Resolve a config.js URL (absolute, //host, or /path) against the Jitsi origin. */
  function resolveServiceUrl(raw, websocket) {
    const u = new URL(raw, 'https://' + params.host + '/');
    if (websocket) u.protocol = 'wss:';
    return u;
  }

  function buildConnectionOptions(config) {
    const options = Object.assign({}, config);
    const useWs = !!config.websocket && !config.preferBosh;
    const raw = useWs ? config.websocket : config.bosh;
    if (!raw) throw new Error('config.js has neither websocket nor bosh');
    const url = resolveServiceUrl(raw, useWs);
    url.searchParams.append('room', normalizedRoom(params.room)); // as jitsi-meet's constructOptions
    options.serviceUrl = url.toString();
    for (const key of ['websocketKeepAliveUrl', 'conferenceRequestUrl']) {
      if (config[key]) {
        const u = resolveServiceUrl(config[key], false);
        u.searchParams.append('room', normalizedRoom(params.room));
        options[key] = u.toString();
      }
    }
    if (options.bosh) options.bosh = resolveServiceUrl(options.bosh, false).toString();
    if (!options.flags || typeof options.flags.ssrcRewritingEnabled === 'undefined') {
      options.flags = Object.assign({}, options.flags, { ssrcRewritingEnabled: true });
    }
    return options;
  }

  // ---- participants and audio ---------------------------------------------

  const fallbackName = (pid) => 'Guest ' + pid.slice(0, 4);

  function displayNameOf(pid) {
    const p = conference && conference.getParticipantById(pid);
    return String((p && p.getDisplayName && p.getDisplayName()) || '').trim(); // undefined until the nick arrives
  }

  function peerOf(pid) {
    let peer = peers.get(pid);
    if (!peer) peers.set(pid, (peer = { track: null, regName: null, timer: null, chain: Promise.resolve() }));
    return peer;
  }

  /** Serialise add/remove/rename per participant (TRACK_REMOVED + TRACK_ADDED arrive back to back). */
  function enqueue(pid, fn) {
    const peer = peerOf(pid);
    peer.chain = peer.chain.then(fn).catch((e) => log('track op failed for ' + pid + ': ' + e));
    return peer.chain;
  }

  function registerPeer(pid) {
    const peer = peers.get(pid);
    if (!peer || !peer.track || peer.regName) return;
    clearTimeout(peer.timer);
    if (state.paused) return; // setPaused(false) registers every open track again
    const name = displayNameOf(pid) || fallbackName(pid);
    peer.regName = name;
    ingest.registerTrack({ trackId: pid, kind: 'participant', speaker: name, label: name, participantId: pid });
    log('track registered: ' + pid + ' as "' + name + '"');
  }

  function startPeerAudio(pid, track) {
    return enqueue(pid, async () => {
      const stream = track.getOriginalStream();
      if (!stream || !pipeline) return;
      const peer = peerOf(pid);
      if (peer.track) await stopPeerAudio(pid, true);
      peer.track = track;
      peer.regName = null;
      pipeline.addStream(pid, stream);
      if (displayNameOf(pid)) registerPeer(pid);
      else peer.timer = setTimeout(() => registerPeer(pid), NAME_WAIT_MS);
    });
  }

  /** Flush the audio worklet first, then close the track on the server. */
  async function stopPeerAudio(pid, keepEntry) {
    const peer = peers.get(pid);
    if (!peer || !peer.track) return;
    clearTimeout(peer.timer);
    peer.track = null;
    if (pipeline) await pipeline.removeTrack(pid);
    if (ingest) {
      // Gone before its name wait elapsed: still deliver the audio that was held back.
      if (!peer.regName && ingest.hasPending(pid)) registerPeerLate(pid);
      ingest.endTrack(pid);
    }
    peer.regName = null;
    if (!keepEntry) peers.delete(pid);
  }

  function registerPeerLate(pid) {
    const name = displayNameOf(pid) || fallbackName(pid);
    ingest.registerTrack({ trackId: pid, kind: 'participant', speaker: name, label: name, participantId: pid });
  }

  function onTrackAdded(track) {
    if (track.isLocal() || track.getType() !== 'audio') return;
    const pid = track.getParticipantId();
    if (!pid) return; // ssrc rewriting: owner is set later and TRACK_ADDED fires again
    if (!state.wsOpen) {
      earlyTracks.add(track); // the ingest socket opens right after CONFERENCE_JOINED
      return;
    }
    const known = peers.get(pid);
    if (known && known.track === track) return;
    trackOwner.set(track, pid);
    startPeerAudio(pid, track);
  }

  function onTrackRemoved(track) {
    const pid = trackOwner.get(track);
    trackOwner.delete(track);
    if (!pid) return;
    const peer = peers.get(pid);
    if (peer && peer.track === track) enqueue(pid, () => stopPeerAudio(pid, true));
  }

  function onUserLeft(id) {
    enqueue(id, () => stopPeerAudio(id, false));
    reportOthers();
  }

  function onDisplayNameChanged(id) {
    const peer = peers.get(id);
    if (!peer || !peer.track) return;
    const name = displayNameOf(id);
    if (!name) return;
    if (!peer.regName) return registerPeer(id);
    if (name === peer.regName) return;
    // The protocol has no rename message: close the track and open it under the new name.
    const track = peer.track;
    enqueue(id, async () => {
      await stopPeerAudio(id, true);
      if (!ingest || finishing) return;
      peerOf(id).track = track;
      pipeline.addStream(id, track.getOriginalStream());
      registerPeer(id);
    });
  }

  function reportOthers() {
    if (!conference) return;
    const others = conference.getParticipants().filter((p) => !p.isHidden()).length;
    state.others = others;
    report({ type: 'participants', others });
  }

  // ---- announcement --------------------------------------------------------

  function announce() {
    if (!params.announce || !conference || !state.joined) return;
    lastAnnounce = Date.now();
    conference.sendTextMessage(QuillProtocol.joinNotice(params.name, params.commands));
  }

  // ---- chat commands -------------------------------------------------------

  /** One reply, rate limited: replies that come faster than REPLY_GAP_MS are dropped. */
  function reply(text) {
    if (!conference || !state.joined || finishing) return;
    if (!limiter.allow()) {
      chat.dropped++;
      log('chat reply dropped (rate limit)');
      return;
    }
    chat.replies++;
    conference.sendTextMessage(text);
  }

  function authorName(id, nick) {
    return displayNameOf(id) || String(nick || '').trim() || fallbackName(id || 'unknown');
  }

  function onChat(id, text, ts, nick) {
    if (!params.commands || !conference || !state.joined || finishing) return;
    if (id === conference.myUserId()) return; // the room echoes the bot's own lines
    if (QuillProtocol.isReplayed(ts, Date.now(), state.joinedAt, state.armedAt)) return;
    const cmd = QuillProtocol.parseCommand(text);
    if (!cmd) return;
    chat.handled++;
    const who = authorName(id, nick);
    log('chat command "' + cmd.cmd + '" from ' + who);
    runCommand(cmd, who).catch((e) => log('chat command failed: ' + e));
  }

  async function runCommand(cmd, who) {
    switch (cmd.cmd) {
      case 'stop':
        reply('Stopping now. The notes will be ready shortly.');
        return finish('ended', 'chat_stop');
      case 'pause':
        if (state.paused) return reply('Already paused. Send /quill resume to continue.');
        setPaused(true);
        return reply('Paused. Nothing is recorded until someone sends /quill resume.');
      case 'resume':
        if (!state.paused) return reply('Not paused. Recording continues.');
        setPaused(false);
        return reply('Resumed. Recording again.');
      case 'mark':
        if (!cmd.arg) return reply('Usage: /quill mark <text>');
        return markMoment(cmd.arg, who);
      case 'link':
        return reply(params.link ? 'Notes will be at ' + params.link : 'No public URL is set for Quill, so there is no link.');
      default:
        return reply(QuillProtocol.HELP_TEXT);
    }
  }

  /** A highlight at the current time; same internal token and origin as the live socket. */
  async function markMoment(text, author) {
    const url = '/api/v1/meetings/' + encodeURIComponent(params.meeting) + '/highlights';
    const abort = new AbortController();
    const timer = setTimeout(() => abort.abort(), MARK_TIMEOUT_MS);
    try {
      const res = await fetch(url, {
        method: 'POST',
        signal: abort.signal,
        headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + params.internal },
        body: JSON.stringify({ text, author }),
      });
      if (res.ok) return reply('Marked: "' + (text.length > 80 ? text.slice(0, 77) + '...' : text) + '"');
      if (res.status === 404) return reply('Marking moments is not available on this Quill server.');
      return reply('Could not save the mark (error ' + res.status + ').');
    } catch (e) {
      log('mark failed: ' + e);
      return reply('Could not save the mark.');
    } finally {
      clearTimeout(timer);
    }
  }

  /**
   * Stop sending audio (or start again). While paused no PCM leaves the page and
   * every server track is closed (`track_end`); resuming registers them again.
   * The server places a track's audio by when its first frame arrives and does
   * not fill gaps, so a track kept open across a pause would pull everything
   * after it earlier by the length of the pause. Re-registering gives each
   * resumed track a fresh segment at the right place on the meeting clock.
   * The Jitsi tracks and the audio graph keep running.
   */
  function setPaused(value) {
    value = !!value;
    if (!state.joined || finishing) return { ok: false, paused: state.paused, reason: 'not_joined' };
    if (state.paused === value) return { ok: true, paused: value, changed: false };
    state.paused = value; // the PCM callback checks this, so nothing more leaves from here on
    for (const pid of [...peers.keys()]) {
      enqueue(pid, async () => {
        const peer = peers.get(pid);
        if (!peer) return;
        if (value) {
          clearTimeout(peer.timer);
          if (ingest) ingest.endTrack(pid); // also drops audio held back for an unnamed track
          peer.regName = null;
        } else if (peer.track && !state.paused) {
          registerPeer(pid);
        }
      });
    }
    log(value ? 'paused' : 'resumed');
    report({ type: 'paused', paused: value });
    return { ok: true, paused: value, changed: true };
  }

  function onUserJoined() {
    reportOthers();
    // Jitsi does not replay chat to late joiners, so repeat the notice (rate limited).
    if (params.announce && Date.now() - lastAnnounce > REANNOUNCE_GAP_MS) {
      clearTimeout(announceTimer);
      announceTimer = setTimeout(announce, 3000);
    }
  }

  // ---- lifecycle -----------------------------------------------------------

  async function onJoined() {
    state.joined = true;
    state.joinedAt = Date.now();
    state.armedAt = state.joinedAt + HISTORY_WINDOW_MS;
    clearTimeout(attemptTimer);
    try {
      if (!state.wsOpen) {
        // First join. After a rejoin the socket stayed open, so the meeting never stopped.
        ingest = ingest || createIngest();
        await withTimeout(ingest.open(), STEP_TIMEOUT_MS, 'live ingest connect');
        state.wsOpen = true;
        report({ type: 'ingest', event: 'open' });
      }
    } catch (e) {
      return fail('cannot reach the Quill live ingest: ' + e.message);
    }
    if (state.reconnecting) {
      log('rejoined after ' + state.attempt + ' ' + (state.attempt === 1 ? 'try' : 'tries'));
      state.reconnecting = false;
      state.attempt = 0;
      state.lostCause = '';
      report({ type: 'reconnect', active: false, attempt: 0 });
    }
    // Video is of no use to a notetaker; keep the bridge from sending it.
    try {
      conference.setReceiverConstraints({ lastN: 0 });
    } catch (e) {
      log('setReceiverConstraints failed: ' + e);
    }
    // Tracks that arrived before the socket was open, and any already on participants.
    const early = [...earlyTracks];
    earlyTracks.clear();
    for (const t of early) onTrackAdded(t);
    for (const p of conference.getParticipants()) {
      for (const t of p.getTracks()) onTrackAdded(t);
    }
    setState('joined');
    reportOthers();
    lastAnnounce = Date.now(); // the notice below counts, so someone joining in the first seconds does not trigger a second
    announceTimer = setTimeout(announce, 1000);
  }

  function createIngest() {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const url =
      proto + '//' + location.host + '/api/v1/meetings/' + encodeURIComponent(params.meeting) +
      '/live?internal=' + encodeURIComponent(params.internal);
    return new QuillProtocol.LiveIngest(url, {
      onClose: (code, reason) => {
        state.wsOpen = false;
        report({ type: 'ingest', event: 'closed', code, reason });
      },
      onMessage: (msg) => {
        if (msg.type === 'error') log('ingest error ' + msg.code + ': ' + msg.message);
        if (msg.type === 'status' && msg.status !== 'live') report({ type: 'ingest', event: 'status', status: msg.status });
      },
    });
  }

  function onConferenceFailed(error, ...args) {
    const E = JM().errors.conference;
    log('conference failed: ' + error + ' ' + JSON.stringify(args.filter((a) => typeof a !== 'object')));
    switch (error) {
      case E.MEMBERS_ONLY_ERROR:
        clearTimeout(attemptTimer); // the lobby has its own limit on the Python side
        setState('lobby');
        conference
          .joinLobby(params.name, '')
          .catch((e) => fail('could not enter the lobby: ' + (e && e.message ? e.message : e)));
        return;
      case E.CONFERENCE_ACCESS_DENIED:
        return fail('a moderator denied access from the lobby');
      case E.PASSWORD_REQUIRED:
        return fail(secrets.password ? 'the room password was rejected' : 'the room needs a password');
      case E.AUTHENTICATION_REQUIRED:
      case E.NOT_ALLOWED_ERROR:
        if (secrets.jwt) return fail('the Jitsi server rejected the token');
        if (state.value !== 'starting' || state.joined) return fail('the room is not open to guests');
        if (finishing) return;
        report({ type: 'waiting_for_host' });
        // Keep the page and meeting. Python owns the deadline across all attempts.
        return scheduleConnection(params.hostRetryMs, () => {
          try {
            connect();
          } catch (e) {
            fail('guest join failed: ' + e.message);
          }
        });
      case E.CONFERENCE_DESTROYED:
        return finish('ended', 'conference_ended');
      case E.CONFERENCE_MAX_USERS:
        return fail('the room is full');
      case E.CONFERENCE_TIME_LIMIT:
        return finish('ended', 'time_limit');
      case E.VIDEOBRIDGE_NOT_AVAILABLE:
      case E.ICE_FAILED:
      case E.FOCUS_DISCONNECTED:
      case E.FOCUS_LEFT:
      case E.GRACEFUL_SHUTDOWN:
      default:
        return state.joined || state.reconnecting ? recover('conference_lost: ' + error) : fail('conference failed: ' + error);
    }
  }

  function fail(message) {
    log('FAILED: ' + message);
    return finish('failed', 'error', message);
  }

  /**
   * Single exit path: flush audio, tell the server the meeting is over, leave
   * Jitsi, release the audio context. Idempotent; Python closes the browser.
   */
  function finish(finalState, reason, error) {
    if (finishing) return finishing;
    finishing = (async () => {
      if (finalState !== 'failed') setState('leaving', { reason });
      clearTimeout(announceTimer);
      clearTimeout(reconnectTimer);
      clearTimeout(attemptTimer);
      await postLeaveNotice(finalState, reason);
      if (dropping) await dropping; // let a half-done teardown finish before the final flush and stop
      for (const pid of [...peers.keys()]) {
        await withTimeout(stopPeerAudio(pid, false), STEP_TIMEOUT_MS, 'flush ' + pid).catch(() => {});
      }
      if (ingest && state.wsOpen) {
        ingest.stop();
        report({ type: 'ingest', event: 'stop_sent' });
        await new Promise((r) => setTimeout(r, 300));
      }
      if (ingest) ingest.close();
      try {
        if (conference) await withTimeout(conference.leave(), STEP_TIMEOUT_MS, 'conference.leave');
      } catch (e) {
        log('leave: ' + e);
      }
      try {
        if (connection) await withTimeout(connection.disconnect(), STEP_TIMEOUT_MS, 'disconnect');
      } catch (e) {
        log('disconnect: ' + e);
      }
      if (pipeline) await withTimeout(pipeline.close(), STEP_TIMEOUT_MS, 'audio close').catch(() => {});
      setState(finalState, { reason, error: error || null });
    })();
    return finishing;
  }

  /** One line with the meeting's URL, posted before the bot leaves (only when it is still in the room). */
  async function postLeaveNotice(finalState, reason) {
    const gone = /^(kicked|connection_lost|conference_ended|time_limit|conference_lost|reconnect_failed)/;
    if (finalState === 'failed' || !params.link || !state.joined || !conference || gone.test(reason || '')) return;
    try {
      conference.sendTextMessage('Quill has left. Notes will be at ' + params.link);
    } catch (e) {
      log('leave notice failed: ' + e);
      return;
    }
    await new Promise((r) => setTimeout(r, LEAVE_NOTICE_MS));
  }

  // ---- reconnect -----------------------------------------------------------

  /**
   * The connection or the conference dropped (not a kick, a ban, or the room
   * ending). Close the tracks, leave what is left of the old connection, wait the
   * next delay and join again; the live socket stays open so it is one meeting.
   * Out of tries: finish with a reason that says so.
   */
  function recover(cause) {
    if (finishing || state.recovering) return;
    const delay = params.reconnect[state.attempt];
    if (delay === undefined) {
      const tries = state.attempt;
      const first = state.lostCause || cause;
      const last = cause !== first ? '; last error: ' + cause : '';
      return finish('ended', 'reconnect_failed: ' + first + (tries ? ' (after ' + tries + (tries === 1 ? ' try' : ' tries') + last + ')' : ''));
    }
    clearTimeout(attemptTimer);
    if (state.attempt === 0) state.lostCause = cause;
    state.attempt += 1;
    state.reconnecting = true;
    state.recovering = true;
    log('connection lost (' + cause + '); rejoin ' + state.attempt + ' of ' + params.reconnect.length + ' in ' + delay + ' ms');
    report({ type: 'reconnect', active: true, attempt: state.attempt, of: params.reconnect.length, cause });
    scheduleConnection(delay, rejoin);
  }

  function scheduleConnection(delay, next) {
    dropping = dropConnection()
      .catch((e) => log('teardown before rejoin: ' + e))
      .then(() => {
        dropping = null;
        if (!finishing) reconnectTimer = setTimeout(next, delay);
      });
  }

  async function dropConnection() {
    generation++; // events of the connection being dropped no longer count
    state.joined = false;
    clearTimeout(announceTimer);
    earlyTracks.clear();
    trackOwner.clear();
    for (const pid of [...peers.keys()]) {
      await withTimeout(stopPeerAudio(pid, false), STEP_TIMEOUT_MS, 'flush ' + pid).catch(() => {});
    }
    const oldConference = conference;
    const oldConnection = connection;
    try {
      if (oldConference) await withTimeout(oldConference.leave(), STEP_TIMEOUT_MS, 'conference.leave');
    } catch (e) {
      log('leave: ' + e);
    }
    try {
      if (oldConnection) await withTimeout(oldConnection.disconnect(), STEP_TIMEOUT_MS, 'disconnect');
    } catch (e) {
      log('disconnect: ' + e);
    }
    if (conference === oldConference) conference = null;
    if (connection === oldConnection) connection = null;
  }

  function rejoin() {
    state.recovering = false;
    if (finishing) return;
    attemptTimer = setTimeout(() => recover('rejoin timed out'), params.rejoinMs);
    try {
      connect();
    } catch (e) {
      recover('rejoin failed: ' + (e && e.message ? e.message : e));
    }
  }

  function startConference(gen) {
    const E = JM().events.conference;
    const config = window.config;
    const conferenceOptions = Object.assign({}, config, {
      // Receive-only, so stay on the bridge: P2P would flap tracks when a peer joins or leaves.
      p2p: Object.assign({}, config.p2p, { enabled: false }),
    });
    conference = connection.initJitsiConference(backendRoomName(params.room), conferenceOptions);

    const on = (fn) => (...args) => (gen === generation ? fn(...args) : undefined);
    conference.addEventListener(E.TRACK_ADDED, on(onTrackAdded));
    conference.addEventListener(E.TRACK_REMOVED, on(onTrackRemoved));
    conference.addEventListener(E.USER_JOINED, on(onUserJoined));
    conference.addEventListener(E.USER_LEFT, on(onUserLeft));
    conference.addEventListener(E.DISPLAY_NAME_CHANGED, on(onDisplayNameChanged));
    conference.addEventListener(E.CONFERENCE_JOINED, on(onJoined));
    conference.addEventListener(E.CONFERENCE_FAILED, on(onConferenceFailed));
    conference.addEventListener(E.MESSAGE_RECEIVED, on(onChat));
    conference.addEventListener(E.KICKED, on(() => finish('ended', 'kicked'))); // a kick is final: no rejoin

    // jitsi-meet publishes the name before join() so it is in the first presence.
    conference.setDisplayName(params.name);
    conference.join(secrets.password || '');
  }

  function connect() {
    const C = JM().events.connection;
    const options = buildConnectionOptions(window.config);
    const gen = ++generation;
    const on = (fn) => (...args) => (gen === generation ? fn(...args) : undefined);
    connection = new (JM().JitsiConnection)(null, secrets.jwt || null, options);
    connection.addEventListener(C.CONNECTION_ESTABLISHED, on(() => startConference(gen)));
    connection.addEventListener(
      C.CONNECTION_FAILED,
      on((err, msg) => {
        const what = 'connection failed: ' + err + (msg ? ' ' + msg : '');
        return state.joined || state.reconnecting ? recover(what) : fail(what);
      }),
    );
    connection.addEventListener(
      C.CONNECTION_DISCONNECTED,
      on(() => {
        if (finishing) return;
        return state.joined || state.reconnecting ? recover('connection_lost') : finish('ended', 'connection_lost');
      }),
    );
    connection.connect({ name: backendRoomName(params.room) });
  }

  async function main() {
    if (!params.internal || !params.meeting || !params.room) throw new Error('missing page parameters');
    if (!/^(\[[0-9a-f:.]+\]|[a-z0-9.-]+)(:\d{1,5})?$/i.test(params.host)) throw new Error('bad host parameter');
    const base = 'https://' + params.host;
    if (window.QuillIceMap) window.QuillIceMap.install(secrets.iceAddressMap || {});
    // Same-version rule: the library and config come from the user's own server.
    await loadScript(base + '/config.js');
    await loadScript(base + '/libs/lib-jitsi-meet.min.js');
    if (!window.config || !window.JitsiMeetJS) throw new Error('config.js or lib-jitsi-meet did not load');

    pipeline = new QuillPipeline.AudioPipeline(
      (trackId, pcm) => ingest && !state.paused && ingest.pcm(trackId, pcm),
      { log },
    );
    await pipeline.init(ASSET_BASE + 'pcm-worklet.js?internal=' + encodeURIComponent(params.internal));
    ingest = createIngest();

    JM().init({ disableAudioLevels: true, disableThirdPartyRequests: true });
    JM().setLogLevel(JM().logLevels.WARN);
    connect();
  }

  window.QuillBot = {
    /** Called by Python on leave(): flush, stop, disconnect. */
    leave: (reason) => finish('ended', reason || 'leave'),
    /** Called by Python for the pause and resume routes. */
    setPaused,
    snapshot: () => ({
      state: state.value,
      error: state.error,
      others: state.others,
      wsOpen: state.wsOpen,
      paused: state.paused,
      reconnecting: state.reconnecting,
      attempt: state.attempt,
      commandsArmed: state.joined && Date.now() >= state.armedAt,
      chat: Object.assign({}, chat),
      tracks: [...peers.entries()].filter(([, p]) => p.track).map(([id, p]) => ({ id, name: p.regName })),
      framesSent: ingest ? ingest.framesSent : 0,
      droppedFrames: ingest ? ingest.droppedFrames : 0,
      audioRate: pipeline ? pipeline.sampleRate : 0,
      remote: conference
        ? conference.getParticipants().map((p) => ({
            id: p.getId(),
            name: p.getDisplayName(),
            hidden: p.isHidden(),
            tracks: p.getTracks().map((t) => t.getType() + (t.isMuted() ? ':muted' : '')),
          }))
        : [],
    }),
  };

  main().catch((e) => fail(e && e.message ? e.message : String(e)));
})();
