// The command list: used by the palette, and the source of the shortcut help overlay.
import { THEMES, currentTheme, applyTheme, toast } from '../util.js'
import { newMeetingRoom } from '../flows.js'

export const NAV = [
  { hash: '#/', label: 'Home', icon: 'home', keys: 'g h' },
  { hash: '#/meetings', label: 'Meetings', icon: 'list', keys: 'g m' },
  { hash: '#/ask', label: 'Ask', icon: 'ask', keys: 'g q' },
  { hash: '#/actions', label: 'Actions', icon: 'check', keys: 'g a' },
  { hash: '#/people', label: 'People', icon: 'users', keys: 'g p' },
  { hash: '#/settings', label: 'Settings', icon: 'gear', keys: 'g s' },
]

export function commands({ showHelp }) {
  return [
    { label: 'New meeting room', hint: 'Start a Jitsi room and send the notetaker', keys: 'n', icon: 'video', run: newMeetingRoom },
    { label: 'Record in this browser', hint: 'Microphone and tab audio', keys: 'r', icon: 'mic', run: () => { location.hash = '#/new/recorder' } },
    { label: 'Upload audio', hint: 'Transcribe recordings you already have', keys: 'u', icon: 'download', run: () => { location.hash = '#/new/upload' } },
    { label: 'Send the bot to a meeting link', hint: 'Join an existing Jitsi call', icon: 'link', run: () => { location.hash = '#/new/bot' } },
    ...NAV.map((n) => ({ label: `Go to ${n.label}`, keys: n.keys, icon: n.icon, run: () => { location.hash = n.hash } })),
    { label: 'Change theme', hint: `Now: ${currentTheme()}`, icon: 'sun', run: () => { const t = THEMES[(THEMES.indexOf(currentTheme()) + 1) % THEMES.length]; applyTheme(t); toast(`Theme: ${t}`, 'ok', 1500) } },
    { label: 'Keyboard shortcuts', keys: '?', icon: 'keyboard', run: showHelp },
  ]
}

export const SHORTCUTS = [
  ['Everywhere', [['Ctrl/Cmd + K', 'Open the command palette'], ['/', 'Search'], ['?', 'Show this list'], ['n', 'New meeting room'], ['r', 'Record in this browser'], ['u', 'Upload audio'],
    ['g then h', 'Go to Home'], ['g then m', 'Go to Meetings'], ['g then q', 'Go to Ask'], ['g then a', 'Go to Actions'], ['g then p', 'Go to People'], ['g then s', 'Go to Settings']]],
  ['Meeting page', [['k', 'Play or pause the audio'], ['j / l', 'Back or forward 10 seconds'], ['f', 'Search the transcript'], ['a', 'Ask Quill']]],
  ['Meeting room', [['m', 'Mark a moment']]],
]
