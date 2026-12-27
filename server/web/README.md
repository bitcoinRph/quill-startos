# Quill web UI

Static single-page app served by the Quill server at `/` (with `index.html` fallback).
Vanilla ES modules and hand-written CSS: no build step, no CDN, no external fonts, no
dependencies. Contract: `docs/server-spec.md`, section 9 (UI), sections 5 and 6 (APIs).

## Layout

| Path | Purpose |
|---|---|
| `index.html`, `favicon.svg`, `manifest.webmanifest`, `sw.js`, `icons/` | shell and PWA: the service worker caches the app shell only, never `/api`, audio or `/mcp` |
| `css/tokens.css`, `base.css`, `shell.css`, `views.css` | design tokens (light, dark via `prefers-color-scheme` plus `data-theme`), base components, app shell, per-view styles |
| `js/main.js` | app shell, hash router, global search, phone navigation. Routes: `#/`, `#/meetings`, `#/meeting/<id>?t=<ms>`, `#/room/<domain>/<room>?m=<meeting>`, `#/ask[/<thread>]`, `#/actions`, `#/people[/<id>]`, `#/new/<bot|recorder|upload>`, `#/settings/<tab>`, `#/signin`, `#/s/<token>` (public share, no app chrome) |
| `js/api.js` | the only module that calls the server (`api`, `stream` for POST event streams, `publicGet` for the public share) |
| `js/flows.js`, `js/segments.js`, `js/recorder.js`, `js/worklet.js` | new-room and bot flows, paged transcript loading, browser recorder |
| `js/md.js`, `js/util.js` | safe DOM-only Markdown renderer (no raw HTML, http/https/mailto links, `[m:ss]` citations become buttons), DOM helpers |
| `js/components/*.js` | virtualized transcript list, multi-track player, Ask Quill chat, command palette, shortcuts, speakers panel, action items, share/follow-up/send dialogs, empty and error states |
| `js/views/*.js`, `js/views/settings/*.js` | one module per view, loaded on demand |

The Jitsi IFrame API is loaded from `https://<domain>/external_api.js` only on the room view and
only for a domain listed by `GET /api/v1/jitsi`.

Recording needs a secure context (HTTPS or localhost); the UI detects this and explains how
to use the HTTPS address from StartOS. Tab audio needs a Chromium browser.

## Dev tools (not served in production)

`dev/` is for development only. The Python server should not expose it (the mock refuses to serve it too).

```bash
node dev/mock_server.mjs --port 8099     # mock of spec sections 5 and 6; password "quill"
node dev/smoke.mjs                       # Playwright smoke test against an in-process mock
SMOKE_BASE_URL=http://127.0.0.1:8080 SMOKE_PASSWORD=... node dev/smoke.mjs   # against a real server
node dev/shots.mjs [outDir]              # every view, light + dark, 1440x900 and 390x844 at 2x
```

Mock options: `MOCK_PASSWORD`, `MOCK_NO_LLM=1` (notes, ask and follow-up answer 409 `no_llm`),
`MOCK_MODEL_LOADING=1` (health reports a model download in progress). Test hooks:
`GET /__mock/state`, `POST /__mock/drop` (drops live sockets), `POST /__mock/reset`, `POST /__mock/config {noLlm, missing:["/calendar"]}` (prefixes that answer 404 like an older server).

The smoke test needs `require('playwright')` to resolve and Chromium installed.
It uses `--use-fake-ui-for-media-stream --use-fake-device-for-media-stream` and asserts on the
WebSocket frames the page sends, so it works against both the mock and the real server.

## Response shapes the UI accepts

Lists may be a bare array or wrapped (`items`, `meetings`, `templates`, `keys`, `webhooks`,
`bots`, `hits`, `data`, `results`). Meeting detail (`include=transcript,notes,tracks`) provides
`transcript` (array or `{segments}`), `tracks[]` (`id`, `label`, `started_offset_ms`),
`user_notes_md`, `ai_notes_md`, `ai_notes_source`. `GET /health` may carry `model_download
{bytes,total}` or `model_progress` (0..1) while the model downloads.

The review screen loads `draft` from `GET /meetings/{id}/notes/draft`. Tap a line or its time
to read the words from the call. **Next to check** steps through the marks. **Edit** keeps the
time link. Enter saves the line and Escape cancels. **Edit as text** opens the same draft,
including links. Tap the count of things left out to add a quote and its time.
On a phone, use the dots for meeting tools, the title and other tabs. **Save** takes
you to the publish button. The arrow takes you back to your meetings.

The check looks for clues, not proof. It can miss a wrong name, a change of plan or
part of a promise. Read the notes even when there are no marks. If the server restarts
while notes are waiting or being written, it tries once more. If that run stops too,
use **Try again**.

Autosave sends `{version, markdown, title}` to `PATCH` on that path, not to **My notes**.
It adds `checked` when you change a check. A new speaker flag changes `speaker_version`
but not `edit_version`, so the server can save your edits. Publishing needs the full `version`.
**It’s right, keep it** applies only to that line and its source. It does not remove the warning from
the text view. Each reply gives the next version. A 409 leaves the local text available to copy.
Only **Save reviewed notes** posts to `notes/draft/publish`. Checks are private and never block it.
