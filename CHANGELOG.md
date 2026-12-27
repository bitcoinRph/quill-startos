# Changelog

## Quill server 0.3.0 - 2026-12-27

- AI notes are now private drafts. Each line is checked against the transcript
  and marked if something looks wrong. Nothing is published until a signed-in
  person clicks **Save reviewed notes**. The checks miss mistakes, so read every
  task and number.
- Recorded sound is written to disk as it arrives, and a recording can be
  recovered after a crash or a power cut. If sound is lost, the meeting says so.
- Sign out ends that sign-in on the server, and copies of it stop working. A
  sign-in in use renews itself for up to 90 days.
- Added **Any meeting app** to the browser recorder. It asks for computer sound
  and keeps it separate from your mic. If there’s no audio track, Quill tells
  you how to try again. We tested a shared tab in Chromium on Linux with a test
  mic, not whole-computer sound or a desktop meeting app.
- Quill checks what the server saved. During a drop it holds up to 10 minutes
  per track in the tab and sends the rest when it can. Keep the tab open.
  If Stop can’t finish, you can try again or download the unsaved sound.
  The meeting and list flag gaps even when the transcript is ready.
- Quill warns if it hears only one side. After 15 quiet minutes it warns you
  and keeps going. It never stops by itself. Pauses don’t count. Sound or
  recognized words reset the timer.
- Recorder warnings now appear in the tab title. Turn on **Desktop alerts**
  to get an alert for each new warning, or when another tab stops the call. Alerts leave out
  meeting titles, names and transcript text. We checked the browser events in
  Chromium on Linux, not the desktop banners or a switch from another app.

## 0.1.3 - 2026-08-04

- Fixed macOS route changes silently truncating capture: both tracks now have
  callback-progress health monitoring, route-change observation, and automated
  recovery that restarts a stalled track on the current audio route into a new
  numbered segment without touching audio already written.
- Introduced session metadata schema v2 (`tracks[].segments[]` with monotonic
  session-clock offsets, interruption records, and a
  complete/recovered/incomplete status); v1 sessions remain transcribable.
- Made the menu bar and notifications surface recovering, degraded, and
  incomplete capture instead of always showing a healthy recording, and
  carried the capture status into the readable transcript header.
- Added a deterministic macOS test suite covering the health state machine,
  recovery orchestration, stop races, schema compatibility, and
  offset-preserving transcript merges.
- Organized Quill as a multiplatform repository with native macOS, Windows,
  and Linux platform roots, stable macOS build scripts, and an explicit shared
  architecture boundary.

## 0.1.2 - 2026-08-02

- Made Windows WAV checkpoints durably order PCM and header updates so an
  interrupted recording remains decodable without declaring unwritten audio.
- Added subprocess crash tests that abort at every checkpoint boundary and
  verify the resulting files with an independent WAV decoder.

## 0.1.1 - 2026-08-02

- Fixed Windows capture startup so recording is reported only after the WAV
  file and WASAPI stream are ready.
- Resolved audio renderer processes to their user-facing application roots
  without broadening capture into shell, terminal, or service processes.
- Made process-loopback recording stop with a diagnostic when its target exits
  instead of silently continuing against an obsolete PID.
