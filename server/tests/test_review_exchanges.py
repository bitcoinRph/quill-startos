"""Fictional conversations. Check the mark, the usable quote and the saved note together."""
import pytest

from quill_server.features.notecheck import check


CASES = [
    # Source, objection, question, reply, subject, updated note.
    ('The kiln starts at six.', 'Glaze drying.', 'Eight?', 'Eight.', 'kiln', 'Kiln 8:00'),
    ('The coach leaves at 8:15.', 'Traffic peaks,', '8:40?', 'Absolutely.', 'coach', 'Coach leaves 8:40'),
    ('The gates open at noon.', 'Guard detained;', '1 pm?', 'One pm then.', 'gates', 'Gates open 13:00'),
    ('Rehearsal starts at 14:10.', 'Pianist stranded.|Tracks flooded.', 'How about 15:10?', 'Yeah!', 'rehearsal', 'Rehearsal 15:10'),
    ('The launch is at nine.', 'Fog persists —', 'Half past ten?', '10:30.', 'launch', 'Launch at 10:30'),
    ('The hearing is Tuesday.', 'Counsel travels.', 'Thursday?', 'Thursday it is.', 'hearing', 'Hearing Thursday'),
    ('The fair starts Saturday.', 'Wind gusts predicted,', 'Sunday?', 'Yep.', 'fair', 'Fair Sunday'),
    ('The parade starts Monday.', 'Permits stalled.|Police shorthanded.', 'Wednesday?', 'Wednesday.', 'parade', 'Parade Wednesday'),
    ('The concert is on Wednesday.', 'Violinist injured:', 'What about Saturday?', 'Sure thing.', 'concert', 'Concert Saturday'),
    ('The auction starts tomorrow.', 'Registry offline.', 'Sunday?', 'Sunday sounds good.', 'auction', 'Auction Sunday'),
    ('The exam is March 9.', 'Campus shut.', 'March 16?', 'March 16.', 'exam', 'Exam March 16'),
    ('The clinic opens April 23.', 'Staffing shortage,', 'April 28?', 'Of course.', 'clinic', 'Clinic opens April 28'),
    ('The exhibit starts June 10.', 'Freight delayed.|Customs backlog.', 'June 17?', 'June seventeenth.', 'exhibit', 'Exhibit June 17'),
    ('The picnic is on July 3.', 'Wasps everywhere!', 'July 8?', 'All right.', 'picnic', 'Picnic July 8'),
    ('The vote is on August 2.', 'Ballots misprinted —', 'August 12?', 'August 12 works.', 'vote', 'Vote August 12'),
    ('The frame costs $85.', 'Funding frozen.', '$68?', '$68.', 'frame', 'Frame $68'),
    ('The stipend is £1,250.', 'Treasury balks,', '£1,150?', 'Agreed.', 'stipend', 'Stipend £1,150'),
    ('The bond is €460.', 'Lender balked.', '€410?', '€410 then.', 'bond', 'Bond €410'),
    ('The permit costs $52.', 'Competitors cheaper.', 'Forty dollars?', 'Deal!', 'permit', 'Permit $40'),
    ('Rent is $925.', 'Plumbing leaks.|Windows rattle.', '$860?', 'Sounds good.', 'rent', 'Rent $860'),
    ('Pack eighteen lanterns.', 'Batteries scarce.', 'Twelve?', 'Twelve.', 'lanterns', '12 lanterns'),
    ('Load 48 barrels.', 'Axle strain,', '32 barrels?', 'Yes.', 'barrels', '32 barrels'),
    ('Print 240 leaflets.', 'Toner depleted.', '180?', '180 will do.', 'leaflets', '180 leaflets'),
    ('Book nine cabins.', 'Attendance shrank;', 'Six cabins?', 'Six cabins.', 'cabins', '6 cabins'),
    ('Bring 25 towels.', 'Cupboard overflowing.|Laundry piling.', '14?', 'Fine.', 'towels', '14 towels'),
    ('Allow four hours for rigging.', 'Scaffolding rusted.', 'Six hours?', 'Six hours.', 'rigging', 'Rigging 6 hours'),
    ('Set aside 35 minutes for warmup.', 'Athletes exhausted,', '20 minutes?', 'Okay.', 'warmup', 'Warmup 20 minutes'),
    ('Testing takes three weeks.', 'Simulator damaged.', 'Five weeks?', 'Five weeks then.', 'testing', 'Testing 5 weeks'),
    ('Reserve 90 minutes for lunch.', 'Kitchen understaffed —', '60 minutes?', '60 minutes works.', 'lunch', 'Lunch 60 minutes'),
    ('Painting takes 4 days.', 'Humidity rising.', '6 days?', 'Perfect.', 'painting', 'Painting 6 days'),
]


def call(source, reply, answer, speakers=None):
    words = [source, *reply.split('|'), *([answer] if answer else [])]
    speakers = speakers or 'A' + 'B' * (len(words) - 2) + 'A'
    return [dict(speaker=s, start_ms=i * 4000, text=t) for i, (s, t) in enumerate(zip(speakers, words, strict=True))]


def review(rows, note=''):
    return check(note, rows, '2027-03-01', [], '', digest='[0:00] Recap')


@pytest.mark.parametrize('source,reason,question,answer,topic,current', CASES)
def test_exchange(source, reason, question, answer, topic, current):
    rows = call(source, reason + ' ' + question, answer)
    stale = review(rows, source + ' [0:00]')
    warning, = stale['warnings']
    assert (warning['kind'], warning['quote'], warning['at_ms']) == ('changed_after', answer, rows[-1]['start_ms'])
    assert warning['proposal'] == question
    item, = [x for x in review(rows)['left_out'] if not x.get('no_add')]
    assert item in stale['left_out'] and item['at_ms'] > 0
    assert item['quote'].endswith((answer, question)) and item['said'] in item['quote']
    assert topic in (item.get('context', '') + item['quote']).lower()
    assert not any(part in item['quote'] for part in reason.split('|'))
    fresh = review(rows, current + ' [0:00]')
    assert not fresh['warnings'] and not fresh['left_out']


@pytest.mark.parametrize('source,reply,answer,speakers', [
    ('Pack 12 lamps.', 'Van full. 8?', '', 'AB'),
    ('The toll is $50.', 'Bridge damaged. $30?', 'Let me check.', 'ABA'),
    ('The toll is $50.', 'Bridge damaged. $30?', '$30?', 'ABA'),
    ('The toll is $50.', 'Bridge damaged. $30?', '$30 is impossible.', 'ABA'),
    ('The toll is $50.', 'Bridge damaged. $30?', 'Yes, but keep $50.', 'ABA'),
    ('The toll is $50.', 'Bridge damaged. $30?', 'Sure, if repairs finish.', 'ABA'),
    ('The toll is $50.', 'Bridge damaged. $30?', '$30 then.', 'ABB'),
    ('The toll is $50.', 'Bridge damaged. $30?', 'Agreed.', 'ABC'),
    ('The toll is $50.', 'Bridge damaged. $30?', 'Agreed.', 'AAA'),
    ('The toll is $50.', 'Bridge damaged. $30?', 'Yes, $45.', 'ABA'),
    ('The toll is $50.', 'Bridge damaged. $30?', 'Yes, for parking.', 'ABA'),
    ('The toll is $50.', 'Bridge damaged. $30 or $40?', 'Yes.', 'ABA'),
    ('The toll is $50.', 'Bridge damaged. €30?', 'Yes.', 'ABA'),
    ('The toll is $50.', 'Bridge damaged. 30 passes?', 'Agreed.', 'ABA'),
    ('Book 14 booths.', 'The hall is tiny. $10?', 'Agreed.', 'ABA'),
    ('Book 14 booths.', 'The hall is tiny. 10 chairs?', '10 chairs then.', 'ABA'),
    ('Book 14 booths.', 'The hall is tiny. 10 hours?', 'Yes.', 'ABA'),
    ('Book 14 booths.', 'The hall is tiny. At ten?', 'Yes.', 'ABA'),
    ('Book 14 booths.', 'The hall is tiny. 10%?', 'Yes.', 'ABA'),
    ('Allow 4 hours.', 'Busy morning. Six calls?', 'Yes.', 'ABA'),
    ('Allow 4 hours.', 'Busy morning. At six?', 'Yes.', 'ABA'),
    ('The ferry leaves at four.', 'High tide. Six hours?', 'Yes.', 'ABA'),
    ('The ferry leaves at four.', 'High tide. Six trips?', 'Yes.', 'ABA'),
    ('The ferry leaves at four.', 'High tide. Tuesday?', 'Yes.', 'ABA'),
    ('The ferry leaves at four.', 'High tide. When is six?', 'Yes.', 'ABA'),
    ('The ferry leaves at four.', 'High tide. The ferry arrives at six?', 'Six.', 'ABA'),
    ('The ball is Tuesday.', 'Snowstorm. Thursday?', 'Maybe Thursday.', 'ABA'),
    ('The ball is Tuesday.', 'Snowstorm. Thursday?', 'Thursday, let me check.', 'ABA'),
    ('The ball is Tuesday.', 'Snowstorm. Thursday?', 'Thursday or Tuesday.', 'ABA'),
    ('The ball is Tuesday.', 'Snowstorm. The lecture on Thursday?', 'Thursday then.', 'ABA'),
])
def test_no_exchange(source, reply, answer, speakers):
    rows = call(source, reply, answer, speakers)
    assert not review(rows, source + ' [0:00]')['warnings']
