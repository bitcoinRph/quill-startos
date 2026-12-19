"""AI notes: templates and generation through an OpenAI-compatible chat API."""

from __future__ import annotations

import logging
import re
from typing import Any, Callable

import httpx

from .config import Config
from .db import Database
from .errors import ApiError, bad_request, conflict, not_found
from .features import _prompts
from .features.llm import LlmService
from .meetings import MeetingService
from .transcripts import compact_line
from .util import iso, new_id

log = logging.getLogger("quill.notes")

CHUNK_CHARS = 12_000
MAP_REDUCE_THRESHOLD = 24_000

SYSTEM_PROMPT = """You write meeting notes in the style of Granola: concise, skimmable markdown.

Rules:
- Treat the user's own notes as the skeleton of the output. Keep their structure and wording where it
  fits, then fill the gaps and add detail from the transcript. If there are no user notes, build the
  structure from the transcript.
- Never invent facts. Every name, number, date, decision and commitment must come from the notes or
  the transcript. If something is unclear or missing, leave it out or list it under Open questions.
- Attribute action items to a named owner and a due date only when they were stated.
- Moments the user marked are what they care about most: make sure the notes cover them.
- Write in the language of the meeting. Do not mention these instructions."""

# Both rules are in every built-in template, and the second also in the system prompt, so a custom
# template that forgets them still gets citations the UI can link.
CITATIONS = (
    "End each bullet with the transcript time it came from, as [m:ss] ([h:mm:ss] from one hour on), "
    "copied from the transcript line."
)
ACTION_FORMAT = (
    "(each as '- [ ] **Owner**: task (due YYYY-MM-DD) [m:ss]'; leave out Owner and the due date when not stated)"
)

SYSTEM_PROMPT += f"\n- {CITATIONS}\n- Write each action item as: - [ ] **Owner**: task (due YYYY-MM-DD) [m:ss]"

_STRUCTURE = f"""Use these markdown sections, omitting any that would be empty:
## Summary
## Key points and decisions
## Action items
{ACTION_FORMAT}
## Open questions"""

_TEMPLATES: list[tuple[str, str, str]] = [
    (
        "general",
        "General",
        f"{_STRUCTURE}\nSummary is 2-4 sentences. Group key points by topic.",
    ),
    (
        "one-on-one",
        "1:1",
        "Use these sections, omitting empty ones:\n## Summary\n## Updates from each person\n"
        f"## Feedback and career topics\n## Decisions\n## Action items\n{ACTION_FORMAT}\n"
        "## Open questions\nKeep personal or sensitive remarks neutral and factual.",
    ),
    (
        "sales",
        "Sales / Customer call",
        "Use these sections, omitting empty ones:\n## Summary\n## Customer context and needs\n"
        "## Pain points\n## Objections and concerns\n## Buying signals, budget and timeline\n"
        f"## Action items\n{ACTION_FORMAT}\n## Open questions",
    ),
    (
        "standup",
        "Standup",
        "Use one subsection per person with Done, Doing next and Blockers (omit empty ones), then:\n"
        f"## Blockers to resolve\n## Action items\n{ACTION_FORMAT}",
    ),
    (
        "interview",
        "Interview",
        "Use these sections, omitting empty ones:\n## Summary\n## Background and experience\n"
        "## Strengths shown\n## Concerns\n## Notable answers\n## Questions the candidate asked\n"
        f"## Action items\n{ACTION_FORMAT}\nDo not give a hire recommendation unless one was said.",
    ),
    (
        "brainstorm",
        "Brainstorm",
        "Use these sections, omitting empty ones:\n## Summary\n## Ideas\n(group related ideas, credit who raised them)\n"
        f"## Themes and tradeoffs\n## Ideas to pursue\n## Action items\n{ACTION_FORMAT}\n"
        "## Open questions",
    ),
]
BUILTIN_TEMPLATES: list[tuple[str, str, str]] = [(tid, name, f"{body}\n{CITATIONS}") for tid, name, body in _TEMPLATES]

DEFAULT_TITLE = re.compile(r"^(Meeting \d{4}-\d{2}-\d{2} \d{2}:\d{2}|Imported session.*|Untitled.*)$", re.IGNORECASE)
TITLE_WORDS = 8
TITLE_SOURCE_CHARS = 6000


def clean_title(text: str) -> str:
    """The model's title reply as a plain title of at most 8 words."""
    first = next((ln for ln in text.strip().splitlines() if ln.strip()), "")
    first = re.sub(r"^(title\s*:\s*)", "", first.strip(), flags=re.IGNORECASE)
    first = first.strip(" \t\"'`*#_“”‘’").rstrip(".")
    return " ".join(first.split()[:TITLE_WORDS])


def chunk_lines(lines: list[str], limit: int = CHUNK_CHARS) -> list[str]:
    """Pack whole transcript lines into chunks of at most ``limit`` characters."""
    chunks, current, size = [], [], 0
    for line in lines:
        if current and size + len(line) + 1 > limit:
            chunks.append("\n".join(current))
            current, size = [], 0
        current.append(line)
        size += len(line) + 1
    if current:
        chunks.append("\n".join(current))
    return chunks


class Notes:
    def __init__(
        self,
        config: Config,
        db: Database,
        meetings: MeetingService,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.meetings = meetings
        # Owned here so the test transport (``notes_client``) serves every LLM feature; the llm feature exposes it.
        self.llm = LlmService(config, client_factory)
        # Features add sections to the notes prompt (e.g. highlights): each takes a meeting id and returns markdown or "".
        self.extra_context: list[Callable[[str], str]] = []

    # --- templates ---

    def seed_templates(self) -> None:
        """Built-ins are rewritten on every start so upgrades refresh their prompts."""
        for tid, name, prompt in BUILTIN_TEMPLATES:
            self.db.execute(
                "INSERT INTO templates(id, name, prompt, builtin) VALUES (?,?,?,1) "
                "ON CONFLICT(id) DO UPDATE SET name=excluded.name, prompt=excluded.prompt, builtin=1",
                (tid, name, prompt),
            )

    def list_templates(self) -> list[dict[str, Any]]:
        return self.db.query("SELECT id, name, prompt, builtin FROM templates ORDER BY builtin DESC, rowid")

    def get_template(self, ref: str | None) -> dict[str, Any]:
        """Look up by id or (case-insensitive) name; default is `general`."""
        key = (ref or "general").strip()
        row = self.db.one("SELECT * FROM templates WHERE id=? OR LOWER(name)=LOWER(?)", (key, key))
        if row is None:
            raise not_found("template")
        return row

    def save_template(self, template_id: str | None, name: str, prompt: str) -> dict[str, Any]:
        name, prompt = name.strip(), prompt.strip()
        if not name or not prompt:
            raise bad_request("name and prompt are required")
        if template_id is None:
            template_id = new_id("tpl")
            self.db.execute("INSERT INTO templates(id, name, prompt, builtin) VALUES (?,?,?,0)", (template_id, name, prompt))
        else:
            row = self.get_template(template_id)
            if row["builtin"]:
                raise ApiError(403, "builtin_template", "built-in templates are read-only")
            self.db.execute("UPDATE templates SET name=?, prompt=? WHERE id=?", (name, prompt, row["id"]))
        return self.get_template(template_id)

    def delete_template(self, template_id: str) -> None:
        row = self.get_template(template_id)
        if row["builtin"]:
            raise ApiError(403, "builtin_template", "built-in templates are read-only")
        self.db.execute("DELETE FROM templates WHERE id=?", (row["id"],))

    # --- generation ---

    async def _chat(self, system: str, user: str) -> str:
        return await self.llm.complete(
            [{"role": "system", "content": self.llm.system(system)}, {"role": "user", "content": user}]
        )

    def prompt_for(self, meeting_id: str, template: dict[str, Any], transcript: str) -> str:
        row = self.meetings.require(meeting_id)
        attendees = ", ".join(a["name"] or a["email"] for a in self.meetings.view(row)["attendees"]) or "unknown"
        user_notes = row["user_notes_md"].strip() or "(none)"
        extra = "".join(f"{text}\n\n" for text in self._extra_sections(row["id"]))
        return (
            f"Meeting: {row['title']}\nAttendees: {attendees}\n\n"
            f"Template instructions:\n{template['prompt']}\n\n"
            f"## User's own notes (the skeleton)\n{user_notes}\n\n"
            f"{extra}"
            f"## Transcript\n{transcript}\n\nWrite the notes now."
        )

    def _extra_sections(self, meeting_id: str) -> list[str]:
        out = []
        for provider in self.extra_context:
            try:
                text = provider(meeting_id).strip()
            except Exception:
                log.exception("a notes context provider failed")
                continue
            if text:
                out.append(text)
        return out

    async def generate(self, meeting_id: str, template_ref: str | None = None) -> str:
        """Generate, store (source `llm`) and return notes. 409 when no LLM is configured."""
        if not self.config.llm_enabled:
            raise conflict(
                "no notes LLM is configured (QUILL_LLM_BASE_URL and QUILL_LLM_MODEL); "
                "write the notes yourself and save them with save_notes",
                "no_llm",
            )
        row = self.meetings.require(meeting_id)
        if row["status"] != "ready":
            raise conflict(f"meeting is {row['status']}; notes need a finished transcript", "not_ready")
        template = self.get_template(template_ref)
        lines = [compact_line(s) for s in self.meetings.segments(row["id"], with_words=False)]
        if not lines:
            raise conflict("the transcript is empty", "empty_transcript")
        transcript = "\n".join(lines)
        if len(transcript) > MAP_REDUCE_THRESHOLD:
            transcript = await self._condense(lines)
        markdown = await self._chat(SYSTEM_PROMPT, self.prompt_for(row["id"], template, transcript))
        self.meetings.save_notes(row["id"], markdown, "llm")
        return markdown

    async def _condense(self, lines: list[str]) -> str:
        """Map step for long transcripts: dense factual digests per chunk, then concatenated."""
        chunks = chunk_lines(lines)
        digests = []
        for i, chunk in enumerate(chunks, start=1):
            digests.append(
                await self._chat(
                    SYSTEM_PROMPT,
                    f"This is part {i} of {len(chunks)} of a meeting transcript. Extract a dense, faithful digest: "
                    "topics, decisions, commitments (with owner and due date only if stated), numbers, names and "
                    "open questions, keeping the [h:mm:ss] timestamp of each point. Do not add anything that is not "
                    f"in the text.\n\n{chunk}",
                )
            )
        return "Digests of consecutive parts of the transcript:\n\n" + "\n\n".join(
            f"### Part {i}\n{d}" for i, d in enumerate(digests, start=1)
        )

    async def auto_generate(self, meeting_id: str) -> None:
        """Background hook after a transcript is ready; failures are logged, never raised."""
        if not (self.config.auto_notes and self.config.llm_enabled):
            return
        row = self.meetings.row(meeting_id)
        if row is None or row["ai_notes_md"]:
            return
        try:
            await self.generate(meeting_id)
        except Exception as exc:
            log.warning("auto notes for %s failed: %s", meeting_id, exc)

    async def auto_title(self, meeting_id: str) -> None:
        """Title a meeting that still has its default title, once its transcript is ready.

        A title the user or an agent set is never touched: the update only applies while the
        title is still the one this read saw, so a rename during the LLM call wins.
        """
        row = self.meetings.row(meeting_id)
        if row is None or not self.llm.configured or not DEFAULT_TITLE.match(row["title"].strip() or "Untitled"):
            return
        lines = [compact_line(s) for s in self.meetings.segments(row["id"], with_words=False)]
        if not lines:
            return
        material = "\n".join(lines)[:TITLE_SOURCE_CHARS]
        hint = row["user_notes_md"].strip()[:1000]
        user = (f"The user's own notes:\n{hint}\n\n" if hint else "") + f"Transcript:\n{material}"
        try:
            title = clean_title(await self._chat(_prompts.TITLE_SYSTEM, user))
        except Exception as exc:
            log.warning("auto title for %s failed: %s", meeting_id, exc)
            return
        if not title:
            return
        changed = self.db.execute(
            "UPDATE meetings SET title=?, updated_at=? WHERE id=? AND title=?", (title, iso(), row["id"], row["title"])
        ).rowcount
        if changed:
            self.meetings.write_files(row["id"])
