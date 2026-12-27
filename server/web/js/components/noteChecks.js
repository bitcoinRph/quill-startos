// Render private review data as text, never as HTML or as part of the notes.
import { h, fmtClock } from '../util.js'

export function warningText({ kind, detail, to, times, quote, at_ms, speaker, reason, related_line, related, proposal }) {
  const near = times?.length ? ` near ${times.map(fmtClock).join(', ')}` : ''
  const said = quote ? ` ${speaker || 'Someone'} said at ${fmtClock(at_ms)}: “${quote}”` : ''
  switch (kind) {
    case 'unknown_time': return `The notes linked to ${detail}, which is not in the call. The link was removed.`
    case 'time_moved': return `The link at ${detail} moved to ${to}. Check that it points to the right words.`
    case 'date_removed': return `I couldn't find ${detail} in the meeting. Check the date before you add it back.`
    case 'no_owner': return 'A task had no named owner. It moved to Open questions.'
    case 'task_reopened': return 'The draft marked a task as done. It is now unchecked.'
    case 'no_source': return `No time link for “${detail}”.`
    case 'owner_unknown': return related_line
      ? `Two owners for this task. Compare line ${related_line}: ${related}${said}`
      : `I couldn’t confirm who took this task${near}: ${detail}.${said}`
    case 'name_not_said': return `I couldn’t find the name ${detail} in the call.`
    case 'summary_conflict': return `Compare this with line ${related_line}: ${detail}.${said}`
    case 'settled_question': return `This question may have been settled.${said}`
    case 'withdrawn': return `This may have been turned down.${said}`
    case 'value_rejected': return `Check this figure. It may have been corrected or quoted out of context.${said}`
    case 'range_end': return `The call gives a range. Check whether ${detail} tells the full story.${said}`
    case 'changed_after': return proposal ? `Later in the call: “${proposal}” “${quote}”`
      : `This may have changed after the linked time${near}.${said}`
    case 'other_date_in_line': {
      if (reason === 'several' && said) return `Check which day goes with each part of this task.${said}`
      const why = { past: 'This day has passed', invalid: 'Check this date', ambiguous: 'This could mean two dates',
        disagree: 'Check the weekday and date', several: 'The call mentions more than one day' }
      return `${why[reason] || 'Check the date'}${near}: ${detail}.${said}`
    }
    case 'date_not_in_line':
    case 'number_not_said':
    case 'number_elsewhere': return `I couldn’t find ${detail}${near || ' in the meeting'}.${said}`
    default: return 'Check this draft against the transcript.'
  }
}

export function checkList({ warnings, left_out, left_out_more }, email = false) {
  if (!warnings?.length && !left_out?.length) return null
  return h('ul', { class: 'small' },
    warnings?.map(w => {
      if (w.kind === 'check_unavailable') return h('li', null, 'I couldn’t check this text. Please compare it with the call.')
      const where = email ? (w.line === 1 ? 'Subject' : `Message line ${w.line - 1}`) : `Line ${w.line}`
      return h('li', null, `${where}: ${warningText(w)}`)
    }),
    left_out?.map(item => h('li', null,
      `Said in the call, not found in the notes: ${item.said || item.quote} at ${fmtClock(item.at_ms)} (${item.speaker}).`,
      item.said && item.said !== item.quote ? ` “${item.quote}”` : null)),
    left_out_more ? h('li', null, `${left_out_more} more not shown.`) : null)
}
