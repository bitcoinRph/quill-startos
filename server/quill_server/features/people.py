"""People: who the user meets, built from meeting attendees and named speakers.

``Me``, ``Them`` and ``Speaker N`` are placeholders, never people. The same email, or
the same name (case-insensitive) without a conflicting email, is one person.
"""

from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from ..api.deps import get_state, require_auth
from ..errors import ApiError, bad_request, conflict, not_found
from ..meetings import decode_cursor, encode_cursor, normalize_attendees
from ..state import AppState
from ..util import clock, iso, new_id, normalize_id, slug
from ._text import like_pattern

SCHEMA = """
CREATE TABLE people (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT,
    company TEXT,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX people_email ON people(email) WHERE email IS NOT NULL;
CREATE TABLE meeting_people (
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    person_id TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    PRIMARY KEY (meeting_id, person_id)
);
CREATE INDEX meeting_people_person ON meeting_people(person_id);
-- Names and emails a person used to have (a merged duplicate, an old name), so they do not come back as new people.
CREATE TABLE person_aliases (
    alias TEXT PRIMARY KEY,
    person_id TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE
);
"""

PLACEHOLDER = re.compile(r"^(me|them|you|unknown|speaker\s*\d+)$", re.IGNORECASE)

FREE_MAIL = frozenset(
    """
    gmail.com googlemail.com outlook.com hotmail.com live.com msn.com icloud.com me.com mac.com aol.com
    proton.me protonmail.com pm.me mail.com fastmail.com hey.com zoho.com tutanota.com tuta.com
    gmx.com gmx.net gmx.de web.de t-online.de yandex.com yandex.ru qq.com 163.com 126.com
    orange.fr free.fr laposte.net comcast.net verizon.net att.net sbcglobal.net bellsouth.net cox.net
    """.split()
)
FREE_MAIL_PREFIXES = ("yahoo.", "hotmail.", "outlook.", "live.")
_SECOND_LEVEL = frozenset({"co", "com", "org", "net", "ac", "gov", "edu"})


def is_placeholder(name: str, bot_name: str = "") -> bool:
    name = name.strip()
    return not name or bool(PLACEHOLDER.match(name)) or (bool(bot_name) and name.casefold() == bot_name.casefold())


def company_from_email(email: str | None) -> str | None:
    """``ann@mail.acme.co.uk`` is "Acme"; a free-mail address has no company."""
    if not email or "@" not in email:
        return None
    domain = email.rsplit("@", 1)[1].strip().lower()
    if domain in FREE_MAIL or domain.startswith(FREE_MAIL_PREFIXES) or "." not in domain:
        return None
    labels = domain.split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL:
        base = labels[-3]
    else:
        base = labels[-2]
    return base.capitalize() if base else None


def name_from_email(email: str) -> str:
    local = email.split("@", 1)[0].split("+", 1)[0]  # "ann+work@" is still Ann
    words = [w for w in re.split(r"[._\-+]+", local) if w and not w.isdigit()]
    return " ".join(w.capitalize() for w in words) or local


def clean_email(value: str | None) -> str | None:
    value = (value or "").strip().lower()
    return value or None


class PersonPatch(BaseModel):
    name: str | None = Field(None, max_length=200)
    email: str | None = Field(None, max_length=200)
    company: str | None = Field(None, max_length=200)
    notes: str | None = Field(None, max_length=20000)


class MergeIn(BaseModel):
    into: str


class People:
    def __init__(self, state: AppState) -> None:
        self.s = state

    # --- lookup ---

    def get(self, person_id: str) -> dict[str, Any]:
        pid = normalize_id(person_id, "per")
        row = self.s.db.one("SELECT * FROM people WHERE id=?", (pid,)) if pid else None
        if row is None:
            raise not_found("person")
        return row

    def find(self, name: str = "", email: str = "") -> dict[str, Any] | None:
        """The existing person for a name and/or email; never creates one."""
        db, mail, key = self.s.db, clean_email(email), name.strip().casefold()
        if mail:
            row = db.one("SELECT * FROM people WHERE email=?", (mail,)) or db.one(
                "SELECT p.* FROM person_aliases a JOIN people p ON p.id=a.person_id WHERE a.alias=?", (mail,)
            )
            if row:
                return row
        if key:
            rows = db.query(
                "SELECT * FROM people WHERE LOWER(name)=LOWER(?) UNION "
                "SELECT p.* FROM person_aliases a JOIN people p ON p.id=a.person_id WHERE a.alias=? "
                "ORDER BY created_at, id",
                (name.strip(), key),
            )
            for person in rows:
                # Someone with a different email is another person who shares a name.
                if not (mail and person["email"] and person["email"] != mail):
                    return person
        return None

    def upsert(self, name: str, email: str) -> dict[str, Any]:
        mail = clean_email(email)
        name = " ".join(name.split()) or (name_from_email(mail) if mail else "")
        if not name:
            raise bad_request("a person needs a name or an email")
        row = self.find(name, mail or "")
        now = iso()
        if row is None:
            pid = new_id("per")
            self.s.db.execute(
                "INSERT INTO people(id, name, email, company, notes, created_at, updated_at) VALUES (?,?,?,?,'',?,?)",
                (pid, name, mail, company_from_email(mail), now, now),
            )
            return self.get(pid)
        sets: dict[str, Any] = {}
        if mail and not row["email"]:
            sets["email"] = mail
            if not row["company"] and company_from_email(mail):
                sets["company"] = company_from_email(mail)
        if sets:
            sets["updated_at"] = now
            self.s.db.execute(
                f"UPDATE people SET {', '.join(f'{k}=?' for k in sets)} WHERE id=?", (*sets.values(), row["id"])
            )
            row = self.get(row["id"])
        return row

    # --- indexing ---

    def candidates(self, meeting_id: str) -> list[tuple[str, str]]:
        """(name, email) of the people in a meeting: attendees, then named speakers they do not already cover."""
        row = self.s.meetings.require(meeting_id)
        bot = self.s.config.bot_name
        attendees = [
            (a["name"], a["email"])
            for a in normalize_attendees(json.loads(row["attendees_json"]))
            if not is_placeholder(a["name"] or a["email"], bot)
        ]
        found = list(attendees)
        # An upload without a speaker name is labelled with its file name: that is not a person.
        # The stored file is "<track id>-<slug of the file name>.<ext>", so compare slugs.
        file_names = {
            t["speaker"].casefold()
            for t in self.s.meetings.tracks(row["id"])
            if t["kind"] == "upload"
            and any(
                seg["file"].rpartition(".")[0] == f"{t['id']}-{slug(t['speaker'])}" for seg in t["segments"]
            )
        }
        for speaker in self.s.meetings.speakers(row["id"]):
            if is_placeholder(speaker, bot) or speaker.casefold() in file_names:
                continue
            key = speaker.casefold()
            if any(n.casefold() == key for n, _ in found):
                continue
            if " " not in speaker.strip():  # "Ann" on the audio, "Ann Lee" on the invite
                first = [n for n, _ in attendees if " " in n.strip() and n.split()[0].casefold() == key]
                if len(first) == 1:
                    continue
            found.append((speaker, ""))
        return found

    def index_meeting(self, meeting_id: str) -> list[dict[str, Any]]:
        row = self.s.meetings.row(meeting_id)
        if row is None:
            return []
        out = []
        with self.s.db.transaction():  # transcript.ready and notes.ready can index the same meeting at once
            for name, email in self.candidates(row["id"]):
                person = self.upsert(name, email)
                self.s.db.execute(
                    "INSERT OR IGNORE INTO meeting_people(meeting_id, person_id) VALUES (?,?)", (row["id"], person["id"])
                )
                out.append(person)
        return out

    def on_transcript_ready(self, meeting_id: str, **_: Any) -> None:
        self.index_meeting(meeting_id)

    # --- views ---

    def owner_keys(self, person: dict[str, Any]) -> set[str]:
        """What an action item's owner text can say to mean this person: the name, the email, or a first name nobody else shares."""
        keys = {person["name"].casefold()}
        if person["email"]:
            keys.add(person["email"])
        first = person["name"].split()[0].casefold() if person["name"].split() else ""
        if first and " " in person["name"].strip():
            others = self.s.db.scalar(
                "SELECT COUNT(*) FROM people WHERE id<>? AND (LOWER(name)=? OR LOWER(name) LIKE ?)",
                (person["id"], first, first.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + " %"),
            )
            if not others:
                keys.add(first)
        return keys

    _LIST_SQL = (
        "SELECT p.*, COUNT(mp.meeting_id) AS meetings, MAX(COALESCE(m.started_at, m.created_at)) AS last_met "
        "FROM people p LEFT JOIN meeting_people mp ON mp.person_id=p.id LEFT JOIN meetings m ON m.id=mp.meeting_id"
    )

    def search(self, q: str | None, limit: int, cursor: str | None) -> tuple[list[dict[str, Any]], str | None]:
        where, params = ["1=1"], []
        if q and q.strip():
            pattern = like_pattern(q.casefold())
            where.append(
                "(LOWER(p.name) LIKE ? ESCAPE '\\' OR LOWER(IFNULL(p.email,'')) LIKE ? ESCAPE '\\' "
                "OR LOWER(IFNULL(p.company,'')) LIKE ? ESCAPE '\\')"
            )
            params += [pattern] * 3
        offset = decode_cursor(cursor, 1)[0] if cursor else 0
        if not isinstance(offset, int) or offset < 0:
            raise bad_request("invalid cursor", "bad_cursor")
        rows = self.s.db.query(
            f"{self._LIST_SQL} WHERE {' AND '.join(where)} GROUP BY p.id "
            "ORDER BY last_met IS NULL, last_met DESC, LOWER(p.name), p.id LIMIT ? OFFSET ?",
            (*params, limit + 1, offset),
        )
        more = len(rows) > limit
        return rows[:limit], (encode_cursor(offset + limit) if more else None)

    def meetings_of(self, person_id: str, limit: int = 50) -> list[dict[str, Any]]:
        return self.s.db.query(
            "SELECT m.id, m.title, COALESCE(m.started_at, m.created_at) AS started_at, m.status, m.duration_ms "
            "FROM meeting_people mp JOIN meetings m ON m.id=mp.meeting_id WHERE mp.person_id=? "
            "ORDER BY COALESCE(m.started_at, m.created_at) DESC, m.id DESC LIMIT ?",
            (person_id, limit),
        )

    def open_actions(self, person: dict[str, Any], limit: int = 30) -> list[dict[str, Any]]:
        actions = self.s.features.get("actions")
        return actions.open_for_owner(self.owner_keys(person), limit) if actions is not None else []

    def detail(self, person_id: str) -> dict[str, Any]:
        person = self.get(person_id)
        listed = self.s.db.one(f"{self._LIST_SQL} WHERE p.id=? GROUP BY p.id", (person["id"],)) or person
        return {
            **{k: listed[k] for k in ("id", "name", "email", "company", "notes", "created_at", "updated_at", "last_met")},
            "meetings": self.meetings_of(person["id"]),
            "actions": self.open_actions(person),
        }

    # --- changes ---

    def _remember(self, person_id: str, *aliases: str | None) -> None:
        for alias in aliases:
            if alias and alias.strip():
                self.s.db.execute(
                    "INSERT INTO person_aliases(alias, person_id) VALUES (?,?) "
                    "ON CONFLICT(alias) DO UPDATE SET person_id=excluded.person_id",
                    (alias.strip().casefold(), person_id),
                )

    def update(self, person_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        row = self.get(person_id)
        sets: dict[str, Any] = {}
        if fields.get("name") is not None:
            name = " ".join(str(fields["name"]).split())
            if not name:
                raise bad_request("name cannot be empty")
            if name != row["name"]:
                sets["name"] = name
        if "email" in fields:
            email = clean_email(fields["email"])
            if email and "@" not in email:
                raise ApiError(422, "validation_error", "email is not an address")
            clash = self.s.db.one("SELECT id, name FROM people WHERE email=? AND id<>?", (email, row["id"])) if email else None
            if clash:
                raise conflict(f"{clash['name']} already has that email; merge the two people instead", "duplicate_person")
            if email != row["email"]:
                sets["email"] = email
                if email and not row["company"] and "company" not in fields:
                    sets["company"] = company_from_email(email)
        if "company" in fields:
            sets["company"] = (fields["company"] or "").strip() or None
        if fields.get("notes") is not None:
            sets["notes"] = str(fields["notes"])
        if sets:
            if "name" in sets:
                self._remember(row["id"], row["name"])
            if "email" in sets:
                self._remember(row["id"], row["email"])
            sets["updated_at"] = iso()
            self.s.db.execute(
                f"UPDATE people SET {', '.join(f'{k}=?' for k in sets)} WHERE id=?", (*sets.values(), row["id"])
            )
        return self.detail(row["id"])

    def merge(self, duplicate_id: str, into_id: str) -> dict[str, Any]:
        dup, keep = self.get(duplicate_id), self.get(into_id)
        if dup["id"] == keep["id"]:
            raise bad_request("a person cannot be merged into themself")
        with self.s.db.transaction():
            self.s.db.execute(
                "INSERT OR IGNORE INTO meeting_people(meeting_id, person_id) "
                "SELECT meeting_id, ? FROM meeting_people WHERE person_id=?",
                (keep["id"], dup["id"]),
            )
            actions = self.s.features.get("actions")
            if actions is not None:
                keys = sorted({dup["name"].casefold(), *([dup["email"]] if dup["email"] else [])})
                self.s.db.execute(
                    f"UPDATE action_items SET owner=?, updated_at=? WHERE LOWER(owner) IN ({','.join('?' * len(keys))})",
                    (keep["name"], iso(), *keys),
                )
            sets: dict[str, Any] = {"updated_at": iso()}
            if not keep["email"] and dup["email"]:
                sets["email"] = dup["email"]
            if not keep["company"] and dup["company"]:
                sets["company"] = dup["company"]
            if dup["notes"].strip():
                sets["notes"] = (keep["notes"].strip() + "\n\n" + dup["notes"].strip()).strip()
            self.s.db.execute("DELETE FROM person_aliases WHERE person_id=?", (dup["id"],))
            self.s.db.execute("DELETE FROM meeting_people WHERE person_id=?", (dup["id"],))
            self.s.db.execute("DELETE FROM people WHERE id=?", (dup["id"],))
            self.s.db.execute(
                f"UPDATE people SET {', '.join(f'{k}=?' for k in sets)} WHERE id=?", (*sets.values(), keep["id"])
            )
            self._remember(keep["id"], dup["name"], dup["email"])
        return self.detail(keep["id"])

    # --- text for agents ---

    def describe(self, person: dict[str, Any]) -> str:
        detail = self.detail(person["id"])
        head = f"{detail['name']} | {detail['email'] or '-'} | {detail['company'] or '-'} | id {detail['id']}"
        lines = [head]
        if detail["notes"].strip():
            lines.append(f"notes: {detail['notes'].strip()[:500]}")
        lines.append("last meetings:")
        meetings = detail["meetings"][:5]
        lines += [f"- {m['id']} | {(m['started_at'] or '')[:10]} | {m['title']}" for m in meetings] or ["- none"]
        lines.append("open action items:")
        lines += [
            f"- {a['id']} | {a['due'] or '-'} | {a['text']}"
            + (f" | {a['meeting_title']}" + (f" @{clock(a['source_ms'])}" if a["source_ms"] is not None else "") if a["meeting_id"] else "")
            for a in detail["actions"]
        ] or ["- none"]
        return "\n".join(lines)

    def lookup(self, query: str) -> list[dict[str, Any]]:
        """People matching a name, email or company, best match first: exact name or email, then the rest by recency."""
        q = query.strip().casefold()
        if not q:
            return []
        rows, _ = self.search(q, 20, None)
        rows.sort(key=lambda p: (p["name"].casefold() != q and (p["email"] or "") != q,))  # stable: keeps recency order
        return rows


router = APIRouter(prefix="/api/v1/people", tags=["people"], dependencies=[Depends(require_auth)])


def svc(state: AppState) -> People:
    return state.features["people"]


@router.get("")
def list_people(
    q: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = None,
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    rows, nxt = svc(state).search(q, limit, cursor)
    people = [
        {k: r[k] for k in ("id", "name", "email", "company", "notes", "created_at", "updated_at", "meetings", "last_met")}
        for r in rows
    ]
    return {"people": people, "next_cursor": nxt}


@router.get("/{person_id}")
def get_person(person_id: str, state: AppState = Depends(get_state)) -> dict[str, Any]:
    return svc(state).detail(person_id)


@router.patch("/{person_id}")
def patch_person(person_id: str, body: PersonPatch, state: AppState = Depends(get_state)) -> dict[str, Any]:
    return svc(state).update(person_id, {k: getattr(body, k) for k in body.model_fields_set})


@router.post("/{person_id}/merge")
def merge_person(person_id: str, body: MergeIn, state: AppState = Depends(get_state)) -> dict[str, Any]:
    return svc(state).merge(person_id, body.into)


def setup(state: AppState) -> None:
    state.db.apply("people_001", SCHEMA)
    service = People(state)
    state.features["people"] = service
    state.hooks.on("transcript.ready", service.on_transcript_ready)
    state.hooks.on("notes.ready", service.on_transcript_ready)  # names often get fixed before notes are written

    def find_person(query: str) -> str:
        """A person from your meetings by name, email or company: details, their last five meetings and the open action items they own."""
        found = service.lookup(query)
        if not found:
            return "no matching person"
        text = service.describe(found[0])
        if len(found) > 1:
            text += "\nalso matches: " + ", ".join(f"{p['name']} ({p['id']})" for p in found[1:6])
        return text

    state.mcp_tools.append(("find_person", find_person))
