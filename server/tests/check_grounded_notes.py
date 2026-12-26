"""Manual test only. Run from server with python -m tests.check_grounded_notes (see --help)."""

import argparse
import asyncio
import json
import tempfile
import time
from pathlib import Path

from quill_server.config import Config
from quill_server.errors import ApiError
from quill_server.features.llm import default_client
from quill_server.notes import DIGEST_HEADER, estimate_tokens
from quill_server.state import AppState
from quill_server.transcripts import compact_line


def segment(second, speaker, text):
    return dict(track_id="", speaker=speaker, start_ms=second * 1000, end_ms=second * 1000 + 900, text=text)


def sales_call(sample):
    for line in sample.read_text().splitlines():
        when, rest = line.split(" ", 1)
        minutes, seconds = map(int, when.split(":"))
        speaker, text = rest.split("|", 1)
        yield segment(minutes * 60 + seconds, speaker, text)


def branch_review():
    yield segment(0, "Rey", "Decision: cancel the Elm lease. We will not renew it, even at a discount.")
    for i, (place, count, limit, owner) in enumerate([
        ("North", 19, 350, "Bo"), ("South", 28, 680, "Ari"), ("East", 31, 830, "Dee"), ("West", 46, 920, "Jo"),
    ]):
        start = 10 + i * 360
        yield segment(start, owner, f"At {place} we missed {count} calls. The monthly approval limit here is ${limit}.")
        for j in range(12):
            when = start + 10 + j * 25
            yield segment(when, "Rey", "Could you walk us through the process you use to prepare the weekly report? "
                          "I'm especially interested in what happens between the end of the day and the time the office opens again.")
            yield segment(when + 12, owner, "We check the phone records against the log. The office staff look through the list "
                          "and mark the calls we returned. We check for duplicates and then go over the report together before filing it.")
        yield segment(start + 325, owner, f"I'll send the {place} log tomorrow. Who checks the invoices?")
    yield segment(1450, "Rey", "I will send the Cedar launch invite on Wednesday. The launch is June 8. No weekend support.")


async def run(args):
    segments = list(sales_call(args.sample) if args.sample else branch_review())
    expected = [compact_line(s) for s in segments]
    sent, answered = [], []
    print(args.model, len(expected), "lines,", len("\n".join(expected).encode()), "bytes")

    def client():
        http = default_client()
        start = time.monotonic()

        async def request(req):
            body = json.loads(req.content)
            size = sum(estimate_tokens(m["content"]) for m in body["messages"])
            assert size + 256 + body["max_tokens"] <= 4096
            user = body["messages"][-1]["content"]
            # Ignore the overlap and all write-ups, even verbatim digest quotes.
            source = user.split("## Transcript\n", 1)[-1]
            if source.startswith("Context (already covered):"):
                source = source.split("\n\n", 1)[1]
            lines = [] if source.startswith(DIGEST_HEADER) else [s.removeprefix("> ") for s in source.splitlines()]
            assert lines == expected[len(sent):len(sent) + len(lines)]
            sent.extend(lines)
            req.extensions["source_count"] = len(lines)
            print("Request:", size, "estimated tokens,", len(lines), "source lines")

        async def response(resp):
            print("Response:", resp.status_code, f"{time.monotonic() - start:.1f}s")
            if resp.is_success:
                await resp.aread()
                data = resp.json()
                choice = data["choices"][0]
                answered.append(resp.request.extensions["source_count"])
                print(data.get("usage"), choice.get("finish_reason"))
                print(choice["message"].get("content"))

        http.event_hooks = {"request": [request], "response": [response]}
        return http

    with tempfile.TemporaryDirectory() as tmp:
        cfg = Config(data_dir=Path(tmp), models_dir=Path(tmp) / "models", llm_base_url=args.endpoint,
                     llm_model=args.model, auto_notes=False, compress_audio=False)
        state = AppState.create(cfg, notes_client=client)
        state.bus.bind(asyncio.get_running_loop())
        state.notes.seed_templates()
        mid = state.meetings.create("Sales call" if args.sample else "Branch review", "api")["id"]
        state.meetings.replace_segments(mid, segments)
        state.meetings.complete(mid, engine="fixture", model="none")
        start = time.monotonic()
        try:
            draft = await state.notes.generate_draft(mid, "sales" if args.sample else "general")
            result = draft["markdown"]
            state.meetings.publish_draft(mid, draft["version"], result)
            row = state.meetings.require(mid)
            assert result == row["ai_notes_md"] == (state.meetings.session_path(row) / "notes.md").read_text()
            assert sent == expected and sum(answered) == len(expected)
            print("Saved and read back")
        except ApiError as exc:
            print(exc.status, exc.code, exc.message)
            assert not state.meetings.require(mid)["ai_notes_md"]
            raise SystemExit(1) from None
        finally:
            print(f"Total {time.monotonic() - start:.1f}s; {len(answered)} replies; {sum(answered)} source lines answered;",
                  f"sent {len(sent)}/{len(expected)}; exact order={sent == expected}")
            await state.hooks.drain()
            state.db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Send a fictional branch review or a fictional sales fixture to a local model.")
    parser.add_argument("endpoint", help="Local OpenAI-compatible /v1 URL")
    parser.add_argument("model")
    parser.add_argument("--sample", type=Path, help="Fictional data only: one m:ss Speaker|text per line")
    asyncio.run(run(parser.parse_args()))
