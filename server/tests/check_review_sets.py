"""Offline comparison: python -m tests.check_review_sets PATH_TO_SYNTHETIC_QA.

Use the saved drafts and the human labels, never regenerate either. Count useful
entries by distinct transcript times, as in partA/tally.py.
"""
import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path

from quill_server.features._text import parse_clock
from quill_server.features.notecheck import preview


def measure(root):
    labels = json.loads((root / 'partA/reading.json').read_text())
    total = Counter()
    for path in sorted((root / 'gate-gemma').glob('*-1.md')):
        name = path.name.removesuffix('-1.md')
        notes = path.read_text().strip()
        if notes == '(too_short)':
            print(name, notes)
            continue
        key = labels['calls'][name]
        source = root / 'round1'
        call = source / ('evidence/call.txt' if name.startswith('00') else f'calls/{name}.txt')
        sheet = source / 'scoring/call.answers.json' if name.startswith('00') else call.with_suffix('.answers.json')
        day = date.fromisoformat(json.loads(sheet.read_text())['meeting_date'])
        rows = []
        for line in call.read_text().splitlines():
            if line.strip():
                stamp, words = line.split(' ', 1)
                speaker, text = words.split('|', 1)
                rows.append(dict(start_ms=parse_clock(stamp), speaker=speaker, text=text))
        _, result, _ = preview(notes, rows, day, {s['speaker'] for s in rows}, '')
        marked = {w['line'] for w in result['warnings']}
        wanted = {item['line'] for category in ('harmful', 'doubtful') for item in key[category]}
        times = {item['at_ms'] for item in result['left_out']}
        useful = set(map(parse_clock, labels['left_out_useful'].get(name, [])))
        counts = dict(marks=len(marked), needless=len(marked - wanted), useful=len(times & useful),
                      left=len(result['left_out']) + result['left_out_more'], opened=len(result.get('following', {})),
                      lines=sum(bool(s.strip()) and not s.startswith('#') for s in notes.splitlines()))
        total.update(counts)
        print(name, counts)
    print('Total', dict(total))
    if total['opened'] > 55:
        raise SystemExit('Too many context windows')


if __name__ == '__main__':
    measure(Path(sys.argv[1]))
