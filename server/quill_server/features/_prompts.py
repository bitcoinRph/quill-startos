"""Every prompt the intelligence features send, in one place so they are easy to review.

(The notes templates and the notes system prompt stay in ``notes.py``: they are
user-visible data, stored in the database and editable.)
"""

from __future__ import annotations

GROUNDING = (
    "Use only what the transcript and notes say. Never invent facts, names, numbers or dates; "
    "if the material does not say it, say that it does not."
)

ASK_SYSTEM = """You answer questions about the user's meetings from the material in <context>: meeting notes, moments the user marked, and transcript passages written as [m:ss] Speaker: text.
- Answer only from that material. If it does not contain the answer, say so plainly.
- Be concise. Use short bullets for lists.
- Cite the moment behind each claim as [Meeting title, m:ss], with the meeting title exactly as written in the context and a time that appears in it.
- "[...]" marks a gap in the transcript. Do not guess what was said in a gap.
Today is {today}."""

ASK_USER = "<context>\n{context}\n</context>\n\nQuestion: {question}"

NO_CONTEXT = "(nothing in the meetings matched the question)"

FOLLOW_UP_SYSTEM = """You write the user's follow-up email after a meeting.
Reply with a first line "Subject: <subject>", a blank line, then the email body in markdown.
Thank people briefly, recap the decisions, list the action items (owner and due date only when stated), and end with the next steps.
Plain and warm, under 200 words, no timestamps. End with a short sign-off; add a name only if the user's name is in the context below."""

FOLLOW_UP_QUESTION = "Write the follow-up email for this meeting."

TITLE_SYSTEM = """You title meetings. Reply with the title only: at most 8 words, naming the topic, no date, no quotes, no trailing period."""

BRIEF_SYSTEM = """You prepare the user for a meeting from the notes of related earlier meetings, in markdown:
## Context (2-3 sentences)
## Open items (unfinished action items and open questions, with who owns them)
## Last time (what was decided)
## Suggested topics
Omit any section that would be empty. Name the earlier meeting for each point. Today is {today}."""

BRIEF_USER = "Upcoming meeting: {title}\nAttendees: {attendees}\n\nEarlier meetings:\n\n{material}"

# Recipes: saved prompts. The server treats the text as the user's question.
BUILTIN_RECIPES: list[tuple[str, str, str, str]] = [
    # (slug, name, scope, prompt)
    (
        "catch-me-up", "Catch me up", "meeting",
        "Catch me up on this meeting in at most 6 bullets: what it was about, what was decided, and what is still open.",
    ),
    (
        "decisions", "Decisions", "meeting",
        "List every decision made in this meeting, one bullet each, with who made or agreed to it. If none, say so.",
    ),
    (
        "action-items", "Action items", "meeting",
        "List the action items from this meeting as '- [ ] **Owner**: task (due YYYY-MM-DD) [m:ss]'. "
        "Leave out the owner or the date when it was not stated.",
    ),
    (
        "open-questions", "Open questions", "meeting",
        "List the questions that were raised in this meeting but not answered, with who raised each.",
    ),
    (
        "follow-up-email", "Follow-up email", "meeting",
        "Draft a short follow-up email to the attendees: thanks, decisions, action items with owners, next steps.",
    ),
    (
        "coach-me", "Coach me", "meeting",
        "Coach me on how I did in this meeting. I am the speaker labelled Me, or the name given in the context. "
        "Give 3 specific things that worked and 3 to improve, each tied to a moment.",
    ),
    (
        "what-changed", "What changed since last time", "meeting",
        "Compare this meeting with the previous related meeting given under 'Previous meeting': new or changed decisions, "
        "action items that were done or are new, and shifts in position. If no previous meeting is given, say so.",
    ),
]
WHAT_CHANGED = "what-changed"
