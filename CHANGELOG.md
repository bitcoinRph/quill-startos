# Changelog

## Unreleased

- Added **Any meeting app** to the browser recorder. It asks for computer sound
  and keeps it separate from your mic. If there’s no audio track, Quill tells
  you how to try again. We tested a shared tab in Chromium on Linux with a test
  mic, not whole-computer sound or a desktop meeting app.
- Quill warns if it hears your mic but not the call. If all tracks stay quiet,
  it warns after 10 minutes and stops and saves after 15. Pauses don’t count.
  You can open the meeting from the stop notice on any page.
- Recorder warnings now appear in the tab title. Turn on **Desktop alerts**
  to get an alert for each new warning and automatic stop. Alerts leave out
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
