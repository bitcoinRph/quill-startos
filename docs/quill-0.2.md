# Quill 0.2 :: contract

Last updated: `2026.12.19`

This is the contract for release 0.2. It adds to
[server-spec.md](server-spec.md), which stays valid. Change this file first
when a contract here changes.

## 1. Goal and measured basis

Close the functional gaps to Granola, and add what a self-hosted, agent-native
server can do that Granola cannot. Every claim below was measured on a 4-vCPU
x86_64 sandbox (2026.12.19) or is marked as not measured.

| Capability | Basis |
|---|---|
| Live partial transcript | First spike: re-decoding the utterance in progress every 1.5 s showed first words a median 0.9 s after speech began (42 utterances). As built and measured through the server: 1.65 to 1.72 s (section 10). |
| Voice identification | NVIDIA TitaNet-small embeddings: same-speaker cosine min 0.58, different-speaker max 0.39 (8 voices, 16 clips). Speaker count correct on 4 of 4 test recordings at clustering threshold 0.8. Embedding runs at 163× real time. Small sample: treat as promising. |
| Engine-level custom vocabulary | Not available: `hotwords_file` had no visible effect with the NeMo transducer. Vocabulary is a correction list instead. |
| Whole-clip decoding | A 16 s clip with silent gaps decoded to empty text, while its VAD cuts all decoded (0 of 65 cuts empty). Rule: the recognizer only ever gets one VAD cut. |

## 2. Feature plugins

New code lives in `server/quill_server/features/` (see its `__init__.py`). A
feature owns its tables (`state.db.apply("<feature>_<nnn>", sql)`), settings
(`state.settings.define`), hooks (`state.hooks`), MCP tools
(`state.mcp_tools.append((name, fn))`), router (`router`), and background work
(`async start(state)` / `async stop(state)`). It puts its service object in
`state.features["<name>"]`. A feature does not edit core modules, except the
ones this contract assigns to its owner.

Conventions for every feature:

- IDs are `<3 letters>_` + 14 base62 characters (`new_id("vce")`, see `util.py`).
- Errors use `ApiError` (`errors.py`); lists use `limit` and `cursor`.
- Routers use `Depends(require_auth)` unless this contract says public.
- Environment settings come from `state.config.extra("NAME", default)`
  (`QUILL_NAME`). User settings come from `state.settings`.
- A feature that needs an LLM uses `state.features["llm"]` (section 4) and
  returns `409 no_llm` when none is configured.
- Tests go in `server/tests/test_<feature>.py`. Model-dependent tests skip when
  the model is missing.

## 3. Live, speakers, vocabulary (owner: live agent)

Owns: `live.py`, `offline.py`, `jobs.py`, `audio.py`, `asr/`, `models.py`,
`server/models.sha256`, `server/MODELS.md`, `.github/workflows/models.yml`,
`features/speakers/`, `features/vocabulary.py`, and `get_live_transcript` in
`mcp_server.py`.

### 3.1 Live partial transcript

- While a track's VAD reports speech, the server decodes the utterance in
  progress (`vad.current_segment`) at most every 1.5 s, once it holds at
  least 1.5 s of audio.
- Partial decodes have the lowest priority (`PARTIAL`, below `LIVE` and
  `OFFLINE`). A new partial for a track replaces a queued one. No partial is
  queued while the recognizer queue holds final work.
- Server → client, on the live WebSocket and on SSE (`event: partial`):
  `{"type": "partial", "track_id", "speaker", "start_ms", "end_ms", "text"}`.
  A partial replaces the previous partial of its track. A final `segment` for
  the track removes the partial. An empty `text` clears it.
- Partials are never stored. `QUILL_LIVE_PARTIALS=false` turns them off.
- MCP `get_live_transcript` appends the current partials as
  `(speaking) Name: text` lines, after the final lines.

### 3.2 Voice identification

Model `titanet-small`: file `nemo_en_titanet_small.onnx`, 40257283 bytes,
SHA-256 `ad4a1802485d8b34c722d2a9d04249662f2ece5d28a7a039063ca22f515a789e`
(NVIDIA, CC BY 4.0, exported by sherpa-onnx). It joins the mirror: the release
tag becomes `models-2` (`models.sha256`, `models.py`, `models.yml`,
`server-tests.yml`). It is required only when `speakers.enabled` is true, and
it must never block `model_ready` for transcription.

- Every final utterance of at least 1.0 s gets a voice embedding
  (`sherpa_onnx.SpeakerEmbeddingExtractor`), computed off the event loop.
- Tracks of kind `participant` and `mic` keep their own speaker name. Tracks
  of kind `system` and `upload` hold mixed voices, so each utterance is
  labelled: a stored voice whose cosine similarity is at least
  `speakers.match_threshold` (default 0.5), else a per-meeting cluster named
  `Speaker 1`, `Speaker 2`, … (live: nearest centroid at the same threshold;
  at finalization: re-cluster the meeting and relabel).
- A voice is stored only when the user asks ("Remember this voice"). Nothing
  is enrolled automatically: a voice profile is biometric data.
- Limit: an utterance that holds two voices gets one label.

Tables (`speakers_001`): `voices(id vce_, name, embedding BLOB, samples,
created_at, updated_at)`, `segment_voices(meeting_id, seq, embedding BLOB,
voice_id, cluster, PRIMARY KEY(meeting_id, seq))`.

Settings: `speakers.enabled` (bool, default true), `speakers.match_threshold`
(0.3 to 0.9, default 0.5).

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/voices` | `{voices: [{id, name, samples, created_at, updated_at}]}` |
| POST | `/api/v1/voices` | `{name, meeting_id, speaker}`: enroll from that speaker's utterances in the meeting (mean embedding). 409 `no_voice_data` when none have embeddings. |
| PATCH | `/api/v1/voices/{id}` | `{name}` |
| DELETE | `/api/v1/voices/{id}` | also clears `voice_id` on segments |
| POST | `/api/v1/meetings/{id}/speakers/identify` | match and cluster again; returns the meeting view |

`GET /api/v1/meetings/{id}` gains `speaker_stats`:
`[{speaker, talk_ms, segments, voice_id}]`.

MCP: `rename_speaker(meeting_id, old_name, new_name, remember=false)`:
renames in the meeting, and with `remember` stores the voice.

### 3.3 Vocabulary

A correction list applied to text before it is stored (filter
`segment.text`): whole-word, case-insensitive replacement of `heard` by
`written`. Table `vocabulary(id voc_, heard, written, created_at)`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/vocabulary` | `{entries: [{id, heard, written}]}` |
| POST | `/api/v1/vocabulary` | `{heard, written}` (both 1 to 80 characters) |
| DELETE | `/api/v1/vocabulary/{id}` | |

`state.features["vocabulary"].terms()` returns the `written` values, for the
prompts in section 4.

## 4. Intelligence (owner: intelligence agent)

Owns: `notes.py`, `features/llm.py`, `features/ask.py`, `features/actions.py`,
`features/people.py`, `features/highlights.py`, `features/briefs.py`, and the
`save_notes` tool in `mcp_server.py`.

### 4.1 LLM client

`features/llm.py`: an OpenAI-compatible chat client over `QUILL_LLM_BASE_URL`,
`QUILL_LLM_API_KEY`, `QUILL_LLM_MODEL`, with `complete(messages)` and
`stream(messages)` (async iterator of text deltas). The service is
`state.features["llm"]` with `configured: bool`. Setting `ai.agent_brief`
(string, at most 4000 characters): facts about the user and their company,
added to every system prompt. Every prompt also lists the vocabulary terms and
says: use only what the transcript and notes say; never invent facts.

### 4.2 Notes

- **Citations.** Copy the exact `[h:mm:ss]` from the transcript. Leave it out
  for facts from user notes alone. The UI links times to the transcript and audio.
  See [server-written notes](../server/README.md#server-written-notes) for limits.
- **Action item format** (also for notes that agents save):
  `- [ ] **Owner**: task (due YYYY-MM-DD) [h:mm:ss]`. Use an owner or a full
  date only when stated. Keep partial or relative dates in the task text.
- **Suggested title.** The model can suggest up to 8 words in a private
  draft. MCP `save_notes` can suggest a `title` too. Neither takes effect
  until a signed-in person saves the review. A typed name wins.
- Highlights (4.5) go into the notes prompt as moments the user marked.

### 4.3 Action items

Parsed from the "Action items" section of the saved notes on every
`notes.ready` (replace the meeting's items whose `origin` is `notes`; keep
`user` items and the `done` state of an item whose text is unchanged).

Table `action_items(id act_, meeting_id, text, owner, due, done, source_ms,
origin, created_at, updated_at)`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/actions` | filters `done`, `owner`, `meeting_id`, `limit`, `cursor`; each item carries `meeting_title` |
| POST | `/api/v1/actions` | `{meeting_id?, text, owner?, due?}` (`origin: user`) |
| PATCH | `/api/v1/actions/{id}` | `{done?, text?, owner?, due?}` |
| DELETE | `/api/v1/actions/{id}` | |

MCP: `list_action_items(done=false, owner?, limit=30)`,
`update_action_item(action_id, done?, owner?, due?)`.

### 4.4 Ask Quill and recipes

`POST /api/v1/ask` with `{question, meeting_id?, thread_id?, recipe_id?}`
answers as Server-Sent Events: `event: delta` `{"text"}` repeated, then
`event: done` `{thread_id, message_id, citations: [{meeting_id, title,
start_ms}]}`, or `event: error` `{code, message}`. 409 `no_llm` (JSON, not a
stream) when no LLM is configured.

- With `meeting_id`: context is the meeting's notes, highlights and
  transcript. A transcript over the budget (24,000 characters) is reduced to
  the passages that match the question (FTS), plus its start and end. Works
  while the meeting is live.
- Without `meeting_id`: context is the best FTS passages across all meetings
  (with two segments of context on each side) and the notes of the top
  meetings.
- The model cites as `[Title, m:ss]`; the server resolves these into
  `citations`.

Threads: `ask_threads(id ask_, meeting_id, title, created_at, updated_at)`,
`ask_messages(id, thread_id, role, content, citations_json, created_at)`.
`GET /api/v1/ask/threads?meeting_id=`, `GET /api/v1/ask/threads/{id}`
(`messages`), `DELETE /api/v1/ask/threads/{id}`.

Recipes are saved prompts: `recipes(id rcp_, name, prompt, scope, builtin)`
with `scope` `meeting`, `library` or `any`. `GET/POST/PUT/DELETE
/api/v1/recipes`; built-ins are read-only: Catch me up, Decisions, Action
items, Open questions, Follow-up email, Coach me, What changed since last
time.

`POST /api/v1/meetings/{id}/follow-up` returns `{subject, body_markdown}`
(409 `no_llm`).

### 4.5 Highlights

`highlights(id hlt_, meeting_id, at_ms, text, author, created_at)`.
`GET/POST /api/v1/meetings/{id}/highlights` (`{at_ms?, text?, author?}`;
`at_ms` defaults to the live clock), `DELETE
/api/v1/meetings/{id}/highlights/{hid}`. POST also accepts the bot's internal
token (`require_auth_or_internal`). SSE and WebSocket listeners get
`{"type": "highlight", "highlight": {...}}`.

### 4.6 People

Built on `transcript.ready` from the meeting's attendees and named speakers
(not `Me`, `Them` or `Speaker N`). `company` comes from the email domain
when it is not a free-mail domain.

`people(id per_, name, email, company, notes, created_at, updated_at)`,
`meeting_people(meeting_id, person_id)`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/people` | `q`, `limit`, `cursor`; each carries `meetings` (count) and `last_met` |
| GET | `/api/v1/people/{id}` | person, `meetings` (newest first), open `actions` they own |
| PATCH | `/api/v1/people/{id}` | `{name?, email?, company?, notes?}` |
| POST | `/api/v1/people/{id}/merge` | `{into}`: merge a duplicate |

MCP: `find_person(query)`: the person, their last five meetings and open
action items.

### 4.7 Briefs

`POST /api/v1/briefs` with `{title?, attendees?, meeting_id?}` returns
`{related: [{meeting_id, title, started_at, why}], brief_markdown}`. Related
meetings share people with the attendees, or match the title (FTS).
`brief_markdown` is null when no LLM is configured. MCP:
`get_brief_context(title?, attendees?)` returns the related meetings' notes,
compact, so an agent writes the brief.

## 5. Integrations (owner: integrations agent)

Owns: `features/calendar.py`, `features/shares.py`,
`features/destinations.py`, `features/jitsi.py`, `features/export.py`.

### 5.1 Calendar

`calendar_feeds(id cal_, name, url, auto_join, last_sync, last_error)`,
`calendar_events(id evt_, feed_id, uid, title, starts_at, ends_at, url,
attendees_json, auto_join, meeting_id, state)`.

- Each feed (an ICS URL, `http` or `https`) syncs every 5 minutes and on
  demand. Recurring events expand 30 days ahead.
- `url` is the first link in the event whose host is in
  `QUILL_JITSI_DOMAINS`.
- Auto-join: when an event with a Jitsi link starts (up to 10 minutes late),
  and auto-join is on for the feed (or for the event), the bot joins. The
  meeting gets the event's title, attendees and `calendar_url`. One event
  starts the bot once.

| Method | Path | Purpose |
|---|---|---|
| GET/POST | `/api/v1/calendar/feeds` | `{name, url, auto_join}` |
| PATCH/DELETE | `/api/v1/calendar/feeds/{id}` | |
| POST | `/api/v1/calendar/feeds/{id}/sync` | sync now; returns the feed |
| GET | `/api/v1/calendar/events` | `from`, `to` (default: now to +7 days): `{events: [{id, title, starts_at, ends_at, url, attendees, auto_join, meeting_id, state}]}` |
| PATCH | `/api/v1/calendar/events/{id}` | `{auto_join: true | false | null}` (null follows the feed) |

MCP: `list_upcoming_meetings(limit=10)`.

### 5.2 Share links

`shares(id shr_, token_sha256, meeting_id, include_transcript, expires_at,
created_at, revoked_at)`. The token is 32 url-safe characters, shown once.

| Method | Path | Purpose |
|---|---|---|
| GET/POST | `/api/v1/meetings/{id}/shares` | POST `{include_transcript, expires_in_days?}` returns `{id, url, token}`; `url` is `<public url>/#/s/<token>` |
| DELETE | `/api/v1/shares/{id}` | revoke |
| GET | `/api/v1/public/shares/{token}` | **public**: `{title, started_at, duration_ms, speakers, notes_md, transcript?}`; 404 when revoked, expired or unknown |

The public endpoint never returns audio, user notes, attendee emails or ids.

### 5.3 Destinations

`destinations(id dst_, kind, name, config_json, active, last_status,
last_error, last_sent_at)`. Kinds:

- `slack`: `config.url`, an incoming-webhook URL (Slack, Mattermost; Discord
  with its `/slack` suffix). Body `{"text": ...}`: title, date, link and the
  notes (at most 3000 characters).
- `email`: `config.to` (list). SMTP from `QUILL_SMTP_HOST`, `QUILL_SMTP_PORT`,
  `QUILL_SMTP_USER`, `QUILL_SMTP_PASSWORD`, `QUILL_SMTP_FROM`,
  `QUILL_SMTP_TLS` (`starttls`, `tls` or `none`). Subject: the title. Body:
  the notes as text and simple HTML. 409 `no_smtp` when SMTP is not set.

Active destinations get every meeting's notes on `notes.ready`. Secrets in
`config` are never returned by GET (`url` shows its host only).

| Method | Path | Purpose |
|---|---|---|
| GET/POST | `/api/v1/destinations` | `{kind, name, config, active}` |
| PATCH/DELETE | `/api/v1/destinations/{id}` | |
| POST | `/api/v1/destinations/{id}/test` | send a test message |
| POST | `/api/v1/meetings/{id}/send` | `{destination_id}` or `{email_to: [...]}`: send this meeting's notes now |

### 5.4 Jitsi rooms

`GET /api/v1/jitsi` returns `{enabled, domains, default_domain, bot_name}`.
`POST /api/v1/jitsi/rooms` with `{name?}` returns `{domain, room, url}`: a
room on the default domain (setting `jitsi.default_domain`, else the first
allowed domain) with a random three-word name. The web UI embeds the room
with the Jitsi IFrame API from `https://<domain>/external_api.js` and sends
the bot to it.

### 5.5 Export

`GET /api/v1/export?since=<date>` streams a zip: one folder per meeting with
`notes.md`, `transcript.md`, `transcript.json`, `meta.json`.

## 6. Jitsi bot (owner: bot agent)

Owns: `bot/`, `tests/bot/`, `api/bot.py`.

- **Chat commands.** The bot reads the meeting chat. A message that starts
  with `/quill` or `!quill`: `help`, `stop` (the bot confirms and leaves; the
  meeting finalizes), `pause` and `resume` (audio is not sent while paused;
  the bot confirms), `mark <text>` (a highlight at the current time), `link`
  (the meeting's Quill URL, when `QUILL_PUBLIC_URL` is set).
  `QUILL_BOT_PARTICIPANT_COMMANDS=false` limits commands to none.
- **Notices.** The join notice names the commands. On leaving, the bot posts
  where the notes will be when a public URL is set.
- **Pause API.** `BotManager.pause(meeting_id)`, `resume(meeting_id)`; state
  gains `paused`. `POST /api/v1/bot/{meeting_id}/pause` and `/resume`.
- **Reconnect.** When the connection or conference drops for a reason other
  than a kick or the conference ending, the bot rejoins: up to 3 tries, 5 s,
  15 s and 45 s apart. Tracks get new segment files, as on a participant's
  rejoin.

## 7. Web UI (owner: web agent)

Owns `server/web/`. Same rules as before: static files, no build step, no
CDN. New and changed views:

- **Home.** Now: a live meeting if one runs. Upcoming: calendar events with
  a Join toggle. Recent meetings. My open action items.
- **Meeting room.** The Jitsi call embedded on the left; live transcript
  (with partials) and my notes on the right; Mark moment, Pause, Stop; Ask
  Quill in a drawer. One button starts a new room and sends the bot.
- **Meeting.** Notes with clickable citations; transcript with search,
  speaker filter, highlights and partials while live; one synced audio
  player over all tracks; speakers panel (rename, Remember this voice, talk
  time); Ask Quill panel with recipes; action items; share dialog;
  follow-up email; send to a destination.
- **Ask.** Chat across all meetings, with thread history and citations.
- **Actions.** All action items, filter by owner and state.
- **People.** List and person page.
- **Settings.** Adds: calendar feeds, destinations, voices, vocabulary,
  recipes, agent brief.
- **Public share page** at `#/s/<token>`: notes and, if shared, the
  transcript. No sign-in, no app chrome.
- **Everywhere.** Command palette (Ctrl/Cmd+K), keyboard shortcuts, search as
  you type, installable PWA (manifest and service worker for the shell),
  phone layout for recording in person.

A feature whose endpoint answers 404 or `no_llm` shows a short explanation
with the fix, never an error page.

## 8. MCP tools added

`rename_speaker`, `list_action_items`, `update_action_item`, `find_person`,
`get_brief_context`, `list_upcoming_meetings`, `add_highlight(meeting_id,
text, at_ms?)`. Tool descriptions stay one or two sentences. Output is
compact text.

## 9. Not in 0.2

Screen snapshots of shared screens, multiple users and single sign-on,
direct CRM connectors (Notion, HubSpot, Salesforce and the like need their
accounts to test against), PII redaction, mobile apps. Tools that speak the
Granola API, webhooks, Slack-format webhooks, email and MCP cover delivery
until then.

## 10. As built

Where the code differs from the sections above, this section and the code
are right.

### 10.1 Differences

- **Partials are bounded.** A first partial needs 1.5 s of audio
  (`PARTIAL_MIN_MS`). A partial decodes at most the last 8 s of the utterance
  (`PARTIAL_MAX_MS`). After a partial decode that took `t` seconds, the worker
  takes no other partial for `5 × t` seconds (`PARTIAL_DUTY_K`), so partials
  use at most about one sixth of the recognizer.
- **Mixed tracks are diarized at finalization.** For `system` and `upload`
  tracks Quill runs `sherpa_onnx.OfflineSpeakerDiarization` (pyannote
  segmentation 3.0 and TitaNet-small, clustering threshold 0.8) and splits
  utterances at speaker changes on word boundaries. Tracks longer than
  3600 s (`MAX_AUDIO_S`), or a missing segmentation model, fall back to
  clustering whole utterances. The segmentation model is a fifth mirror file
  (`sherpa-onnx-pyannote-segmentation-3-0.tar.bz2`, see `server/MODELS.md`).
- **Voices API.** `GET /api/v1/voices` also returns `status` (whether the
  models are ready, whether diarization is ready, and `problems` by meeting).
  `POST /api/v1/meetings/{id}/speakers/identify` returns the meeting view
  plus `identification: {ok, problems}`. It answers 409 `not_ready` before
  the transcript is ready and 409 `speakers_off` when the setting is off.
- **`speaker_stats`** is in `GET /api/v1/meetings/{id}` only, not in list
  responses.
- **Upload names are not people.** An upload's speaker starts as its file
  name. People skips that name until the speaker is renamed or diarized.
- **Bot pause** closes the bot's tracks on the server and opens them again
  on resume, so timestamps after a pause stay right. Bot state gains
  `paused` and `reconnecting`.
- **Deleting a meeting** removes feature rows through foreign keys
  (`ON DELETE CASCADE`). The `meeting.deleted` hook is for state outside the
  database.

### 10.2 Measurements (4-vCPU x86_64 sandbox, shared machine, 2026.12.19)

| What | Result |
|---|---|
| First partial after the start of an utterance | median 1.65 to 1.72 s (two runs) |
| Recognizer time used by partials | 14.3% and 15.0% |
| Final segment latency, partials off | p50 0.25 s, p95 0.49 to 0.56 s |
| Final segment latency, partials on | p50 0.25 to 0.27 s, p95 0.58 to 0.76 s |
| Voice embedding speed | 73 to 77× real time |
| Diarization speed | 11 to 14× real time on short files, about 8× on 10 to 30 minute tracks |
| Diarization memory | about 0.15 MB per second of audio |
| TitaNet-small separation | same speaker: cosine at least 0.585. Different speakers: at most 0.387 (8 voices, 16 clips) |
| Speaker count on real uploads | correct on 3 two-speaker clips. 2 of 4 found on a short four-speaker clip with 8.4 s of speech |

### 10.3 Not verified

No real LLM (tests and the end-to-end run used a scripted one), no real
Jitsi server (the bot tests use a fake conference page), no real calendar,
Slack or SMTP service, no browser other than Chromium, and no install on
StartOS. The sample for speaker separation is small.

## 11. Speed, accuracy and memory pass

This pass measured the server first and changed only what the measurements
supported. All numbers are from the 4-vCPU x86_64 sandbox (shared machine,
2026.12.19). Accuracy is word error rate (WER) on FLEURS `en_us` read speech,
scored with the Whisper English text normalizer. It is not a meeting
benchmark: see 11.6.

### 11.1 What changed

- **Input gain before the voice detector** (`InputGain` in `audio.py`,
  `QUILL_INPUT_GAIN`, default on). Silero VAD misses speech, or starts a cut
  late, when the input is below about -30 dBFS. A cut that starts inside a
  word can decode to empty text. The gain raises a quiet input to a level of
  0.2 (99th percentile of each 100 ms slice), never attenuates, stops at
  +40 dB, and releases with a 5 s half-life so a pause does not pump the
  noise. The recognizer gets the same raised samples.
- **Speaker models return their memory.** The embedder is one shared
  extractor that is released after 60 s without a call. The diarization
  pipeline is built for one run and dropped after it. Before, each of two
  threads kept its own copies for the life of the process.
- **Diarization threads.** A finalizing track uses `min(4, cpus)` ONNX
  threads when no meeting is live, and one thread when a meeting is live.
- **Low-memory English model** `parakeet-tdt-110m-en-int8` (section 3 of
  `server-spec.md`, **Configure Transcription** in the package).

### 11.2 Accuracy

FLEURS `en_us` test split, 647 utterances, 106 minutes, default model,
the server's own `SpeechCutter`. This split was not used to choose anything.

| Pipeline | WER | Substitutions / deletions / insertions | Utterances with no text |
|---|---|---|---|
| Server, gain off (0.2.0 before this pass) | 15.61% | 543 / 1,365 / 309 | 16 |
| Server, gain on | 7.42% | 473 / 213 / 368 | 1 |
| Whole utterance to the recognizer, no VAD (reference) | 6.77% | 492 / 146 / 324 | 0 |

Many FLEURS clips are very quiet (-50 to -66 dBFS RMS), which is why the gap
is large. Level sweep on 99 dev utterances, each set to a peak of -6 dBFS and
then attenuated:

| Attenuation | Gain off | Gain on |
|---|---|---|
| 0 dB | 6.77% | 6.81% |
| -20 dB | 9.40% | 7.20% |
| -40 dB | 26.39% | 6.29% |

At a normal level the gain changes nothing that matters (6.77% against
6.81%). Noise: synthetic white, pink and hum noise at -30, -50 and -70 dBFS
gave no cuts with the gain on or off. A 76 s real background recording gave
at most 3 cuts with the gain on, all with empty text or "Yeah.", and up to 6
cuts ("Uh.") with the gain off.

### 11.3 Speed and model choice

FLEURS dev, 197 utterances, 32 minutes, server pipeline with gain:

| Model | WER | Speed | Memory of the loaded model |
|---|---|---|---|
| `parakeet-tdt-0.6b-v3-int8` (default) | 7.22% at 4 threads, 7.56% at 1 | 21× real time at 4 threads, 8.5× at 1 | 792 MB |
| `parakeet-tdt-0.6b-v2-int8` | 6.98% | 18× at 4 threads | 776 MB |
| `parakeet-tdt-110m-en-int8` | 8.41% | 40× at 4 threads, 27 to 29× at 1 | 194 MB |

At one thread on this set the default model used 226 CPU-seconds and the
110M model 72: about one third. The default model gave a different WER at
1 and at 4 threads (7.56% and 7.22%, about 14 words of 4,100), so a
difference of that size between two rows is not a result.

Default model on a 564 s meeting recording (438 s of speech): 7.2× real time
at 1 thread, 11.8× at 2, 13.7 to 15.7× at 4. Diarization of the same file:
70.2 s at 1 thread, 55.1 s at 2, 44.2 s at 4, with the same 3 speakers and
129 turns.

### 11.4 Memory

Whole server process, proportional set size (PSS), one 9.4-minute upload
with speaker identification, ASR idle unload set to 20 s for the test:

| Point | Before | After, default model | After, 110M model |
|---|---|---|---|
| Idle after start | 99 to 100 MB | 93 MB | 93 MB |
| Peak during the upload | 1,316 to 1,465 MB | 1,256 MB | 683 MB |
| Idle after the work | 489 MB, never returned | 135 MB | 122 MB |

The peak is the recognizer (about 0.8 to 0.9 GB for the 0.6B models) plus the
diarization pipeline (about 0.3 GB on this file). They overlap only at the
end of a transcription. `QUILL_ASR_IDLE_UNLOAD_SECONDS` (default 600) sets
how long the recognizer stays loaded after its last work.

### 11.5 Tried and rejected

- **Batch decoding** (`decode_streams`, 4 cuts at a time): 21.7× against
  15.7×, but 340 MB more peak memory, and the text of about 15% of the cuts
  changed. Rejected.
- **Padding each cut with earlier audio**: 12.25% WER alone, and no gain on
  top of the input gain (7.41% against 7.41%). Not built.
- **Normalizing each cut after the VAD**: 16.29% against 16.43%. The loss is
  in the VAD, not in the recognizer.
- **VAD silence of 0.3 s instead of 0.5 s**: 9.77% against 7.22%. A silence
  of 0.8 s gave 7.02%, inside the noise of 197 utterances, and it delays
  every live segment by 0.3 s. Kept at 0.5 s.
- **`MALLOC_ARENA_MAX=2`**: 481 MB against 489 MB idle. No effect. The fix is
  to drop the model objects and trim the heap.

### 11.6 Limits

- FLEURS is read speech from one speaker per clip. No public meeting corpus
  (AMI, for example) was reachable from the build network, so there is no
  WER for overlapping speech, far-field microphones or real meeting noise.
- No number here compares Quill with Granola or any other product. None was
  measured.
- The 110M model was measured on English only, and its licence was not
  re-checked (see `server/MODELS.md`).
- All timings come from a shared 4-vCPU machine and vary between runs.
- Nothing was installed on StartOS.
