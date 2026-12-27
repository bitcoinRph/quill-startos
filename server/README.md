# Quill server

Headless Quill for a Linux server: records meetings (Jitsi bot, browser recorder, uploads, desktop
import), transcribes them with Parakeet TDT 0.6B through sherpa-onnx, and serves a web UI, a REST API,
an OpenAI-compatible transcription endpoint, a Granola-compatible API and an MCP endpoint.
The contract is [docs/server-spec.md](../docs/server-spec.md); this file only records what the code adds
or decides.

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
QUILL_DATA_DIR=./data QUILL_MODELS_DIR=./models QUILL_ADMIN_PASSWORD=change-me python -m quill_server
pytest -q
```

Models download in the background on first start (`/health` shows progress). Tests that need the real
models skip unless `QUILL_MODELS_DIR` holds `silero_vad.onnx` and `parakeet-tdt-0.6b-v3-int8/`. The
Granola conformance tests skip unless `GRANOLA_OPENAPI` points to a copy of
`https://docs.granola.ai/api-reference/openapi.json`.

## Layout

| Module | Job |
|---|---|
| `config.py` | environment (spec section 2) plus `QUILL_OWNER_EMAIL`, `QUILL_WEB_DIR` |
| `db.py`, `storage.py` | SQLite/FTS5 schema; session directories, `meta.json` v1/v2, crash-safe WAV |
| `models.py` | download, SHA-256 check, safe extraction, progress |
| `asr/` | `AsrEngine` protocol; `parakeet`, `openai` engines; `worker.py` is the single recognizer thread (live chunks outrank offline ones) |
| `audio.py`, `offline.py` | ffmpeg decode, Silero VAD cutter, offline transcription of a file |
| `live.py` | live ingest: `LiveHub`, `LiveMeeting`, `LiveConnection` (protocol) |
| `meetings.py`, `folders.py` | meeting records, segments, tracks, notes, session files |
| `jobs.py` | filesystem-backed queue and crash recovery |
| `notes.py`, `webhooks.py`, `housekeeping.py` | LLM notes, signed webhooks, Opus compression and retention |
| `api/` | routers; `granola.py` is the Granola-compatible API |
| `mcp_server.py` | MCP tools (`QuillTools`) and the Bearer gate for `/mcp` |

## Bot integration

`app.py` includes `quill_server.bot.routes.router` when importable and creates the manager lazily, only
when `QUILL_JITSI_DOMAINS` is not empty:

```python
from quill_server.bot.manager import BotManager
bot = BotManager(config, live_hub)       # config: quill_server.config.Config, live_hub: LiveHub
meeting_id = await bot.join(url, title, display_name, password)   # title/display_name/password may be None
await bot.leave(meeting_id)              # KeyError when no bot is attached to it
bot.list()                               # list[dict]; each has "meeting_id", "state", "error"
await bot.shutdown()                     # called on server shutdown
```

The manager is built as `BotManager(config, live_hub, create_meeting=live_hub.create_meeting)`. If the import
fails or no domain is configured the bot routes answer 503 `bot_unavailable`. Exceptions with a `code` (the
manager's `BotError`) keep that code: `BotUrlError` is 400, `not_found` 404, `already_joined`/`limit_reached` 409,
anything else 502; a plain `ValueError` is 400 `invalid_bot_request`. The bot may call `POST
/api/v1/meetings/{id}/stop` with `Authorization: Bearer <internal token>` (its fallback stop); that token is
accepted on no other REST route. `GET /api/v1/meetings/{id}`
and the MCP `get_meeting` add `bot: {state, error}` for `source: "bot"` meetings, read from `list()`.

`live_hub` (`quill_server.live.LiveHub`) is the live ingest service. The bot needs only:

- `live_hub.internal_token`: the `?internal=` value for the WebSocket.
- `await live_hub.create_meeting(title=None, source="bot", attendees=None) -> str`: creates the meeting
  (status `scheduled`, moves to `live` with the first track) and returns its id, so `join` can return it.
- the WebSocket `ws://127.0.0.1:{config.port}/api/v1/meetings/{id}/live?internal={token}` of spec section 6.

`config` attributes are the lower-case env names without `QUILL_`: `port`, `internal_token`,
`jitsi_domains` (tuple of lower-case hosts), `bot_name`, `bot_announce`, `bot_max_minutes`,
`bot_alone_minutes`, `speaker_name`, `public_url`.

Live protocol details beyond the spec: sending `track` again for an active `track_id` updates its
`speaker`/`label` (a Jitsi display-name change) without opening a new file; a client disconnect ends the
tracks that connection registered; a meeting with no connected client for 5 minutes is finalized; frames
over 256 KiB are refused. Error codes: `bad_message`, `unknown_type`, `bad_track`, `bad_sample_rate`,
`model_not_ready`, `unknown_track`, `bad_frame`, `frame_too_large`, `meeting_closed`.

Quill starts a new WAV at or before six hours per track. Each piece uses the same call clock.
On restart, Quill skips missing or empty pieces and leaves unknown files alone. If saved sound
is lost, Quill marks the gap and keeps later words at their original times.
Quill splits an old WAV that is too large for its header. It keeps the original in
the meeting folder, so leave room for another copy. If a meeting cannot be repaired, Quill
marks it incomplete, logs the meeting ID and moves on to the next one.

## Decisions and deviations

- **IDs** are `not_`/`fol_`/`whe_` + 14 base62 characters (spec 5), jobs/keys/templates use `job_`/`key_`/`tpl_`.
  The prefix is matched case-insensitively. The `tracks` primary key is `(meeting_id, id)` where `id` is the
  client's track id; `tracks` and `meetings` carry a few additive columns (`segments_json`, `engine`, `model`,
  `capture_status`) and `webhooks` carries `flavor`, `scopes_json`, `folder_ids_json`, `created_at`.
- **Meeting date**: `created_after`/`created_before` and ordering use `started_at`, falling back to `created_at`.
- **Dependencies**: `argon2-cffi` from the spec's list is not installed; the admin password is compared in constant time.
- **Auth**: `GET /api/v1/auth/me` (unauthenticated) tells the UI whether sign-in is enabled and whether the
  cookie is valid. `/api/v1/keys` accepts the admin cookie only. The login limiter (10 failures per 5 minutes) keys
  on the TCP peer address, so behind a reverse proxy all clients share one bucket.
  A sign-in lasts at most 90 days. The 30-day cookie can renew, but signing out ends that session
  and all copies of its cookie. An open recorder can still send sound, not read the call.
- **Audio**: `GET .../audio/{track_id}?segment=N` serves one segment file; `X-Quill-Offset-Ms` is its start on the
  session clock. Tracks with several segments (a rejoin) are not mixed.
- **Search** marks matches with `**bold**` in `snippet`.
- **Webhooks**: Standard Webhooks signing (`webhook-id`, `webhook-timestamp`, `webhook-signature`), secret
  `whsec_<base64>` shown once, retries on 408/429/5xx/network errors after 5 s, 30 s, 2 min, 10 min, 1 h. Retries
  run in memory and are lost on restart. Native events: `meeting.started`, `meeting.ended`, `transcript.ready`,
  `notes.ready`. Granola endpoints receive `note.generated` (first notes) and `note.edited` (later changes).
- **Notes** Each meeting can have one published note and one private AI draft. A draft never replaces the published note by itself.
- **Recognizer lag**: `lag_ms` is the audio queued for decoding, reported in `status` messages every 5 s and
  after each result.
- **VAD feeding**: audio goes into sherpa-onnx's VAD in 100 ms slices. Larger chunks make it report speech
  starts late (a 1 s chunk clipped 0.6 s off the test clip).
- **Remote engine**: `QUILL_ASR_ENGINE=openai` downloads only `silero_vad.onnx`; `model_ready` is true once the VAD
  is present and `QUILL_REMOTE_ASR_URL` is set. A `GET` on the URL at startup is only logged.
- **MCP** is stateless JSON over streamable HTTP, so clients survive server restarts. The `meeting_notes` prompt
  returns the template, your notes and the transcript.
- **`.caf` import**: decoded by ffmpeg's CAF demuxer. Tests cover PCM and ALAC CAF; AAC-in-CAF (what macOS
  writes) could not be generated here because ffmpeg cannot mux it, so that path is untested.

## Server-written notes

With a notes model set, the server makes a private draft when the transcript is ready.
Set `QUILL_AUTO_NOTES=false` to use **Generate notes** by hand instead. Neither option
publishes it. Open **Notes** and check the draft
against **Transcript**. Fix errors and missing details. Quill saves your edits to the private
draft on the server as you type. Look for **Draft saved · not published** before you close
the tab. A blank edit is not saved. It leaves the last stored draft in place.

Only **Save reviewed notes** publishes the text in the box. That click replaces the published
note, updates Actions and share links, and can send the note to active destinations. It also
triggers note webhooks.
**Replace draft** and **Discard draft** leave published notes alone. **My notes** still saves
your own text as you type.

Only a signed-in admin can read, edit, publish, replace or discard a draft. A key or MCP tool
can ask for a draft or submit one. It gets a notice, not the draft. Quill treats notes sent with
a key as agent work, even if the request says `user` or also has a session cookie. Only a session
without a key can save a person's own note directly, and only if no draft is waiting.

The review box says who wrote the draft. Check the suggested title there too. Edit it or clear it
to keep the old name. Quill uses it only when you save the review. A name you typed wins.

On desktop import, `notes.md` has no proof of who wrote it. Quill treats it as a private agent
draft. To bring in `user-notes.md`, sign in and import without an API key. Quill puts that file
in **My notes**, not in the draft. With a key, Quill rejects the whole upload if it includes that
file. Keep the originals until you check the import. Use UTF-8, at most 4 MB per notes file.

- Automatic notes wait for speaker labels. **Generate notes** joins work in progress. If the
  input changes, automatic notes try once more. A new draft, review or discard wins over late
  work. The signed-in `GET notes/draft` reply includes `state`, `since`, `part`, `parts` and
  `reason`. A restart marks work left in `waiting` or `writing` as `failed` with reason
  `interrupted`. Choose **Try again**. Home lists drafts to review, newest first. Search
  covers published notes and **My notes**, not drafts.
- Once the draft is ready, you can edit **My notes**, rename a speaker or change the title
  without losing your review. Check the names in the draft yourself. They do not change with
  the labels in the transcript. If a new speaker name changes a flag, Quill still saves your
  edits. If you have not opened the updated review, **Save reviewed notes** shows the new
  flags without publishing. Check them, then press again to publish.
- Replacing the transcript or changing the published note or its source makes a pending
  draft **out of date**. You can read and copy your saved edits but cannot edit or publish
  that draft. Replace it and review it again, or discard it. Each saved edit, replacement,
  discard or publication ends the old version. Another tab cannot save over your changes.
- Quill waits for a draft save when you leave via the menu. If it fails, the editor stays
  open. Check your connection or sign in again in another tab, then choose **Retry draft save**.
  Quill also tries to save when you switch apps or reload. If the browser closes before the
  server gets your changes, you can lose edits that are still pending.
- If Quill says your edits are **not saved**, choose **Select my edits**, then
  copy and paste the text somewhere private before you reload or leave the page. Compare
  it with the latest draft and transcript. Quill does not store those edits in the browser.

Quill keeps drafts in `quill.db`, not in `notes.md`, search, Ask, exports or shared pages.
For a backup, stop the server and copy the whole data directory. Restore the whole copy
while stopped, then start Quill. A meeting export is not a backup of drafts. The upgrade
keeps earlier notes published, even those marked `llm`. A restore does not send note events.

Quill needs at least 50 words, with no time minimum. It counts space-separated groups
with a letter or number. For Han, kana, Hangul, Thai, Lao, Khmer and Myanmar text, each
letter or digit counts as one word. This is an estimate, not a dictionary count. Below
50, Quill keeps the transcript and returns `409 too_short` without asking for notes.

Set these on the Quill server:

- `QUILL_NOTES_TIMEOUT_S`: seconds per notes request, including each part and retry.
  Default: 120 for remote hosts, 900 for private IPs, single names, `.localhost`, `.local`
  and `.startos`. A local five-minute call took up to 397 seconds in tests. The longer
  limit leaves room for a busy server. Ask, titles and email keep their own limits.
- `QUILL_TIMEZONE`: the owner's IANA time zone, such as `America/Chicago`. Quill uses it for
  the meeting date and day of the week. An invalid name stops startup. **The StartOS package
  does not set it yet**, so it uses UTC, the default.
- `QUILL_LLM_CONTEXT_TOKENS`: how much text the model can take, including its reply. Default:
  4,096 tokens. Match the model server's setting. Quill does not change it.
- `QUILL_LLM_REPLY_TOKENS`: space for each reply, including any reasoning. Default: 1,024.
  For a context of 16,000 or more, the default is one eighth of that size, up to 4,096.
  For `gemma4:e4b` at `http://ollama.startos:11434/v1` only, notes set `reasoning_effort`
  to `none` so the model can use that space for text.

Quill counts both messages, including your notes, marks, word list and background. It allows
one token per three ASCII bytes or two other UTF-8 bytes, plus 256 tokens for chat overhead.
This is an estimate. When the server reports token use, Quill checks for signs of a cut.
It cannot catch every silent cut, especially if the server sends no counts.

If the whole call fits, Quill sends it once. For a longer call, Quill asks for facts from
each part. The next part starts with two lines of context. Quill sends each line of facts
to one write-up, with no extra round of shortening. Long notes may have several parts.
Quill keeps those fact lists with the private draft. It checks the draft again on each save,
including autosave. The checks don't call the model. Only a signed-in reader can see the lists.
They don't go into the published notes or the export.

- **413:** There isn't enough room. Shorten the template, notes or background.
- **502:** Check the named part and the model settings. Quill retries a timeout, empty answer
  or cut reply once. If the model says the input is too long, Quill tries smaller parts once.
  A failed run leaves prior notes and drafts alone.

### Check the draft

Read the list above the draft. A warning means Quill couldn't match a claim to its source,
or found a possible change later in the call. It doesn't mean the claim is false. Use the
line number and time to check the words. Numbers in the title, **My notes** and marked
moments count as sources too. The checks don't change your edits or stop you from saving.

Quill also lists up to 12 things you may have left out, with a count of the rest. Look for
prices, counts, deadlines and promises. For long calls it checks the fact lists too. This
list is a help, not a complete record. It can miss a promise or show one you put in other
words. It can't tell for sure whether someone accepted an offer.

On a new draft, Quill moves a time link only if there's one clear match within two seconds.
It removes other unknown links. It checks full dates against the sources. For a linked task,
Quill reads the date from the linked words, not a date tag supplied by the model. It uses
the meeting day in `QUILL_TIMEZONE` (UTC by default). It adds `(due YYYY-MM-DD)` only for a
clear date that hasn't passed. If “next Friday” could mean two days, check it yourself.
Tasks start unchecked. A plain `Name:` counts if it matches a speaker or attendee by
first or full name. Work with no named owner goes under **Open questions** with its details.

When Quill writes a follow-up email, it checks numbers and dates in the subject and message.
It also uses published notes as a source. Read the warnings above the email and check any
`[check date]` before you send it. Check prices, limits, owners and deadlines against the
recording even if you see no warnings. The checks read English and can miss errors in speech
or in the transcript.

From `server/`, run `python -m pytest tests/test_note_review.py` to check the gate with a fake
model and local test server. The `tests.check_grounded_notes` probe publishes the draft in a
temporary folder and checks the saved file. When checking
the fictional branch review, look for the Elm lease decision at the start, each branch's own
figures and the Cedar invite and weekend exclusion at the end. Never use client data for a test.

## `/health`

```json
{"status": "ok", "model_ready": true, "engine": "parakeet", "model": "parakeet-tdt-0.6b-v3-int8",
 "queue_depth": 0, "live_meetings": 0,
 "model_download": {"bytes": 12345, "total": 487170055}, "model_error": null}
```

`model_download` is `null` unless a download is running. `model_error` holds the last download failure
(downloads retry with backoff).

## Docker and StartOS

The image runs as **root**: StartOS mounts `/data` (backed up) and `/models` owned by root and the package has
no chown step. Do not add a `USER`. SQLite is checkpointed (`wal_checkpoint(TRUNCATE)`) on shutdown, so an rsync of
`/data` after SIGTERM holds a complete `quill.db`. `web/dev/` (developer tooling) is excluded from the image and
never served.

```bash
docker build -t quill-server server/
docker run --rm -p 8080:8080 -v quill-data:/data -v quill-models:/models -e QUILL_ADMIN_PASSWORD=change-me quill-server
```
