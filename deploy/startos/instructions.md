# Quill

Quill records meetings and transcribes them on your own server. Audio and transcripts stay on this machine unless you point Quill at a remote engine or LLM yourself. This page covers first steps, the ways to capture a meeting, what Quill does with a meeting, how to connect AI agents, and what to check when something does not work.

## First steps

1. Run **Set Admin Password** and copy the password. StartOS also shows this as a task, and Quill does not start until you do it.
2. Start the service. On the first start Quill downloads the speech model (about 490 MB from GitHub). The **Speech Model** health check shows the download until it is ready; recording and uploads work once it reads ready. Quill then downloads two small voice models (about 47 MB) for speaker recognition.
3. Open the **Web UI** from the Interfaces tab and sign in with the admin password. Use an **HTTPS** address (a `.local` or domain address, not a plain `http://` IP address): the browser recorder only works in a secure context.
4. Optional: run **Configure Profile** to set your name and email. Your name labels your own voice in browser recordings.

## Capturing a meeting

### 1. The Jitsi bot

The bot joins a meeting on your own Jitsi server as a participant and transcribes each person on a separate track, named by their Jitsi display name.

1. Run **Configure Jitsi Bot** and add the host names of your Jitsi servers (for example `meet.example.com`). The bot only joins `https` links on these hosts. Leave the list empty and the bot stays off.
2. In the web app choose **New meeting**, paste the meeting link and send the bot. Agents can do the same with the `join_meeting` MCP tool.
3. The bot posts a recording notice in the meeting chat. Keep this on: recording people without telling them is unlawful in many places. It leaves after the meeting ends, after nobody else has been there for the configured time, or at the maximum length.

**Waiting for a host.** If a host must open the room, Quill tries again for up to 30 minutes. This includes calendar meetings. Change **Wait for the host** in **Configure Jitsi Bot** (1 to 1440 minutes). The meeting time limit still applies. You can stop the bot while it waits. If Jitsi rejects a token, Quill stops right away.

**Local audio.** Leave **Local Jitsi media address mappings** empty unless Quill cannot reach the public address of a Jitsi bridge on the same server. Enter one pair per line, such as `203.0.113.10=10.0.3.1`. Put the IPv4 address Jitsi gives browsers first and the address Quill can reach second. Each first address must be unique. Quill keeps saved pairs when you update.

**Start a room from Quill.** The **New meeting room** button creates a room with a random name on your Jitsi server, opens it inside Quill and sends the bot to it. The live transcript and your notes sit beside the call. Set the default server under **Settings > General** when you have more than one.

**Chat commands.** Anyone in the meeting can type these in the Jitsi chat:

| Command | Effect |
| --- | --- |
| `/quill help` | Lists the commands |
| `/quill pause`, `/quill resume` | Stops and continues the recording. Nothing is recorded while paused. |
| `/quill mark <text>` | Saves a highlight at this moment |
| `/quill link` | Posts the address of this meeting in Quill |
| `/quill stop` | The bot leaves and Quill finishes the meeting |

`!quill` works in place of `/quill`. To turn chat commands off, clear **Let participants control the bot from the chat** in **Configure Jitsi Bot**.

If the connection to the meeting drops, the bot tries to join again three times (after 5, 15 and 45 seconds).

Only add hosts you control. The bot opens the meeting page in a browser on this server, which can reach your local network.

### 2. The browser recorder

Open Quill over HTTPS. Quill does not join the call, so no one else sees it.

Tell everyone first. Click **Record a call** in the top bar. Quill uses your last choice.
The first time, it uses **Any meeting app** if offered, or the mic alone. Turn on sound
in the share window and allow the mic. Under **More ways to record** on Home you can
choose what to record, then click **Start recording**:

- **Microphone only:** Record what your mic hears.
- **Microphone + tab audio:** Open the call in a tab in Chrome or Edge. Pick that tab and turn on **Share tab audio**.
- **Any meeting app:** Pick **Entire screen**, not a window. Turn on **Share system audio**. This records your mic and everything your computer plays, even alerts. Quill drops the picture right away. If you share a tab with sound instead, you get just that tab and your mic.

Quill picks **Any meeting app** first in Chrome or Edge on Windows and ChromeOS. On a Mac, you need recent versions of macOS and Chrome. If you can’t share computer sound, try the call in a tab with tab audio. You won’t see **Any meeting app** on Linux, in Firefox or in Safari.

Use headphones so the other side is not recorded twice. Check both sound bars when the call starts. If Quill hears just one side, it warns you. If the mic cuts out, Quill tries to open it again.

If all tracks stay quiet, Quill warns you after 15 minutes and keeps going. Check your sound. Press **Stop recording** when the call ends, even if the room is quiet.

If your sign-in ends, the tab keeps recording. Sign in again in that tab to see the call and its Stop button. Keep the tab open. If the link also drops, the same 10-minute limit below applies.

**If the connection drops, keep the tab open.** The tab can hold 10 minutes of unsaved sound per track. After that, new sound can be lost. Closing or reloading the tab can lose what’s left in it. If the server ends the meeting after a long drop, look for a second meeting marked **(continued)**.

**Stop recording** waits for the server to save the last part. If it can’t, choose **Try again** or **Download the unsaved audio**. **Sign out** stops and saves first. A ready transcript can still have gaps. Check the warning on the meeting or the meeting list.

**Warnings outside Quill.** Check the title of the Quill tab for warnings. To get desktop alerts too, turn on **Desktop alerts** before you start. Allow alerts if your browser asks. Quill remembers your choice in this browser. You can turn it off with the same switch.

Quill asks for one silent alert when a warning starts or someone stops the call in another tab. Alerts can show on a shared screen. They don’t include the meeting title, names or what anyone said. Click an alert to return to Quill. The stop alert also opens the meeting. Your browser or computer may hide alerts or keep Quill in the background. The tab still shows warnings.

**What we tested:** We checked shared tab sound in Chromium on Linux with a test mic. We haven’t tested whole-computer sound, desktop meeting apps, or this mode on Windows, ChromeOS or macOS. Try a short call and play it back first.

In a Linux test without a desktop, Chromium reported both the quiet alert and the stop alert. We tested the stop link with a simulated click. We did not check a real desktop alert or a switch from another app.

### 3. Upload

Drop audio files into **New meeting**. Anything ffmpeg can read works. Each file becomes one track and is transcribed in the background.

## Live transcript

During a bot meeting or a browser recording the transcript appears while people speak. Grey text is a first draft of the sentence in progress, usually 1.5 to 2 seconds behind the speaker. Quill replaces it with the final text when the speaker pauses. Press **Mark moment**, or the `M` key in a meeting room, to save a highlight at that moment.

## Speakers and voices

- In a bot meeting each person has a separate track, so names come from Jitsi.
- In an upload, or in the shared sound of a browser recording, several people share one track. Quill separates them by voice and names them **Speaker 1**, **Speaker 2** and so on. Rename a speaker in the meeting's **Speakers** panel.
- Press **Remember this voice** for a speaker with the right name. Quill stores a voice print for that name and uses it to name the same person in later meetings. Quill never stores a voice print unless you ask. Delete voice prints under **Settings > Voices**.
- Voice separation is not exact. Short remarks, crosstalk and similar voices cause mistakes, and a person who says very little can be missed. Check the names in important transcripts.
- Turn speaker recognition off under **Settings > Voices** if you do not want it.

Add names, product words and jargon that the speech model gets wrong under **Settings > Vocabulary**. Quill corrects them in new transcripts.

## Notes, questions and action items

These features need a notes LLM (see **Optional services**) or a connected agent.

- **Notes.** Quill writes notes with a link from each point to the moment in the recording. Click a time such as `[12:40]` to hear it. Write your own notes during the meeting: Quill uses them to decide what matters. Choose a template for the layout under **Settings > Templates**.
- **Ask Quill.** Ask a question about one meeting or about all of them. Answers name their sources. **Recipes** are saved prompts, for example "list the decisions" or "draft a follow-up email". Add your own under **Settings > Recipes**.
- **Action items.** Quill extracts tasks with an owner and a due date when the notes say so. The **Actions** page lists the open tasks of every meeting.
- **People.** The **People** page shows who you met, when, and what is still open with each person.
- **Agent brief.** Under **Settings > Agent brief**, tell Quill about your work and the people in it. Quill gives this text to the LLM and to agents.

A language model writes these texts. It can leave things out or state them wrongly. Follow the time links to check.

## Calendar

Under **Settings > Calendar**, add the ICS address of a calendar (most calendar services offer a private ICS link). Quill reads it every 5 minutes and shows the coming meetings on the home page. With **Auto-join meetings from this feed** on, the bot joins each event that has a link to one of your Jitsi servers when the event starts. You can turn auto-join on or off for a single event.

The ICS address is a secret: anyone who has it can read that calendar. Quill stores it on this server only.

## Sharing and sending notes

- **Share link.** In a meeting choose **Share**. Quill creates a link that shows the notes, and the transcript when you allow it, without a sign-in. The link never gives access to the audio or to your private notes. Set an expiry, and revoke the link at any time. Anyone who has the link can read the page, so send it only to people who should see it.
- **Destinations.** Under **Settings > Destinations**, add a chat webhook (Slack, Mattermost, or Discord with `/slack` at the end of the address) or email addresses. An active destination receives the notes of every meeting. You can also send one meeting from its page.
- **Email.** Run **Configure Email** first. Choose the StartOS system SMTP account or enter one for Quill.
- **Export.** **Export everything** under **Settings > General** downloads every meeting as a zip file of Markdown and JSON.

## Connecting AI agents

Quill exposes an MCP endpoint and a REST API, both authenticated with the service API key.

1. Run **Get API Credentials**. It shows the key, the MCP URL and two ready-made snippets.
2. For Claude Code, copy the **Claude Code command** and run it in a terminal. Other clients (Codex, Hermes Agent, OpenClaw and others) take the **MCP JSON configuration** or the MCP URL plus the header `Authorization: Bearer <key>`.
3. Agents can then list and search meetings, read transcripts in windows, follow a live meeting, save notes back with `save_notes`, read and close action items, look a person up, see the coming calendar meetings and add highlights.

The `skills/` folder of the Quill repository holds ready-made agent skills: meeting notes, meeting prep, follow-up, recall and a live copilot.

The REST API lives at `/api/v1` on the same address, with an OpenAPI document at `/openapi.json`. It also serves an OpenAI-compatible `/v1/audio/transcriptions` endpoint and a Granola-compatible API (`/v1/notes`, `/v1/folders`, `/v1/webhook-endpoints`). Tools built for the Granola API work after two changes: set the base URL (`https://public-api.granola.ai` becomes your Quill address) and use your Quill API key. Run **Configure Profile** so notes carry your name and email as their owner.

**Rotate API Key** replaces the service key. Anything using the old key stops working until you update it. Keys you create in the web app under Settings are separate and are not affected.

## Optional services

- **OpenWhispr** transcribes in 99 languages instead of the built-in engine's 25 European ones. Install OpenWhispr, run its **Get API Credentials** action, then run Quill's **Configure Transcription**, choose **OpenWhispr service**, and paste the token. Quill cannot read the token from another service. StartOS then shows OpenWhispr as a running dependency of Quill.
- **Ollama** can write notes with a local model. Install Ollama and pull a model in it, then run **Configure Notes LLM**, choose **Ollama service** and enter the exact model tag. Check **Write notes automatically**. New installs start with it on. Version 0.2.2 saved it as off even if you never opened the form. An update leaves it off until you turn it on. Home lists your private drafts. Check the text and title before you click **Save reviewed notes** to publish.
- **Ollama transcription (experimental).** Ollama 0.20 and later can transcribe with an audio-capable model. Pull one in Ollama first, for example `gemma4:e2b` or `gemma4:e4b`. Then run **Configure Transcription**, choose **Ollama service (experimental)** and enter the model tag. Read these limits before you use it:
  - Ollama returns text only. Quill keeps the timing of each speech segment, but not of each word.
  - A language model writes the text. It can reword, skip or invent speech, and the audio itself can steer it. Check important transcripts.
  - On a server without a GPU it is usually much slower than the built-in engine.
- **Configure Transcription** also offers Parakeet v2 (English only), Parakeet 110M and any other OpenAI-compatible transcription server. A server outside your network receives your audio.
- **Low-memory model.** Parakeet 110M is for servers that are short of RAM. It understands English only, uses about a quarter of the memory of the other built-in models and makes somewhat more mistakes. Quill downloads it on first start after you choose it (about 110 MB).
- **Memory.** Quill uses about 0.1 GB of RAM when it has no work. For a 10-minute recording it uses up to about 1.3 GB with the default model, and up to about 0.7 GB with Parakeet 110M. A longer recording needs more: about 0.5 GB more for one hour. Quill returns that memory after the work: the voice models within a minute, the speech model after 10 minutes.
- **Configure Notes LLM** also accepts any OpenAI-compatible chat server. A remote one receives your transcripts.

With no notes LLM, an MCP agent writes the notes itself and saves them to the meeting.

## Privacy

Everything runs on this server. Quill sends nothing to the cloud except the one-time model download from GitHub and anything you configure yourself: a custom transcription or LLM server, a calendar address, a destination, or the Jitsi server of a room. **Configure Retention** deletes audio after a number of days while keeping transcripts and notes, and compresses finished recordings to save space.

Tell people when you record them. Quill does not collect consent for you; the bot's chat notice is the only built-in notice.

## Backups

Backups include the `main` volume: the database, every meeting's audio, transcripts and notes, voice prints, and the service settings. The downloaded speech models are not included. After a restore Quill downloads them again.

## Troubleshooting

- **Speech Model stays on loading.** The server cannot reach GitHub or the disk is full. Check the logs; a half-downloaded file is discarded and retried on the next start.
- **The service will not start and asks for the admin password.** Run **Set Admin Password**.
- **The browser recorder gets no sound.** Use HTTPS and allow mic access. For a tab, turn on **Share tab audio**. For a desktop call, pick **Entire screen** and turn on **Share system audio**. If there is no such switch, try the call in a browser tab.
- **The bot says the host is not allowed.** Add the host to **Configure Jitsi Bot**. The match is exact and only `https` links work.
- **The Speech Model check reports an integrity (SHA-256) error.** Neither download source served a model file that Quill accepts. Update Quill: each release lists the files it accepts.
- **The first words after a quiet period arrive about 3 seconds late.** Quill unloads the speech model after 10 minutes without work, which frees about 1 GB of RAM. The next speech loads it again.
- **Quiet recordings.** Quill raises quiet audio before it looks for speech, so a distant or quiet voice is transcribed. Very low background noise can then give a short wrong word, such as "Yeah.", in a silent recording.
- **Transcription is slow.** On a small CPU raise **CPU threads** in **Configure Transcription**, or send audio to the OpenWhispr service.
- **Quill fails to start after choosing OpenWhispr or Ollama.** That service must be installed and running. StartOS shows the dependency on the Dashboard.
- **Notes fail with a 409 error.** No notes LLM is set. Run **Configure Notes LLM**, or let an agent write the notes.
- **Ask Quill says that no LLM is set.** Same cause. Search, transcripts and action items that you add by hand work without an LLM.
- **Speakers are not separated or not named.** Open **Settings > Voices**. The page shows whether the voice models are ready and why the last match was not complete. Tracks longer than 60 minutes are separated by utterance only, which is less exact.
- **A calendar event is not joined.** The event needs a link to a host from **Configure Jitsi Bot**, and auto-join must be on for the calendar or the event. Quill can start a join up to 10 minutes after the event starts. Once it starts, the host wait applies.
- **Email fails with "no SMTP".** Run **Configure Email**.
- **The room does not open inside Quill.** The Jitsi server must allow embedding. Use **Open the room in a new tab**. The bot still records the meeting.
