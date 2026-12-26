import pytest

from quill_server.features._note_repair import repair
from quill_server.features.actions import parse_item


def test_normalize_each_link_without_moving_exact_matches():
    text, warnings = repair("Double entry [1:01, 0:01:15, 1:05, 9:59:59, 0:07:77].", [61, 62, 75], [65])
    assert text == "Double entry [0:01:01] [0:01:15] [0:01:05]."
    assert warnings == [{"kind": "unknown_time", "line": 1, "detail": t} for t in ["9:59:59", "0:07:77"]]


@pytest.mark.parametrize("times, marks", [([132], []), ([], [132])])
def test_snap_to_only_candidate_and_record_both_times(times, marks):
    text, warnings = repair("## Summary\nPilot [0:02:14]", times, marks)
    assert text == "## Summary\nPilot [0:02:12]"
    assert warnings == [dict(kind="time_moved", line=2, detail="0:02:14", to="0:02:12")]


@pytest.mark.parametrize("times, marks", [([131], []), ([133, 136], []), ([135], [133]), ([133, 133], [])])
def test_no_guess_between_speakers_or_marks(times, marks):
    text, warnings = repair("Pilot [0:02:14].", times, marks)
    assert text == "Pilot." and warnings[0]["kind"] == "unknown_time"


@pytest.mark.parametrize("name", ["Someone", "somebody", "Team", "Everyone", "UNASSIGNED", "TBD"])
def test_placeholders_move_without_rephrasing_and_never_parse_as_people(name):
    for prefix in [f"**{name}**:", f"**{name}:**", f"{name}:"]:
        body = f"{prefix} Ask about access [0:01:00]"
        item = parse_item(body, False)
        assert item and item["owner"] is None
        for existing in ["", "\n## Open questions\n- What else?"]:
            text, warnings = repair(f"## Action items\n- [ ] {body}" + existing, [60], [])
            assert text.count("## Open questions") == 1 and "[ ]" not in text and name not in text
            assert "## Open questions\n- Ask about access [0:01:00]" in text
            assert [w["kind"] for w in warnings] == ["no_owner"]


def test_reopen_checked_tasks_and_remove_only_unsupported_dates():
    body = "**Team Lead Ana**: Send the quote (due 2027-01-02) [0:03:22]"
    item = parse_item(body, False)
    assert item and item["owner"] == "Team Lead Ana"
    assert repair("- [ ] " + body, [202], [], dates={"2027-01-02"}) == ("- [ ] " + body, [])
    text, warnings = repair("- [x] " + body, [202], [])
    assert text == "- [ ] **Team Lead Ana**: Send the quote [0:03:22]"
    assert [w["kind"] for w in warnings] == ["date_removed", "task_reopened"]
    assert warnings[0]["detail"] == "2027-01-02"
