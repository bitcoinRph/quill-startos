// Multi-step actions that several places start: the palette, the sidebar, Home and the shortcuts.
import { api } from './api.js'
import { toast, setPref } from './util.js'

export const roomHash = (domain, room, meetingId) => `#/room/${encodeURIComponent(domain)}/${encodeURIComponent(room)}${meetingId ? `?m=${encodeURIComponent(meetingId)}` : ''}`

export function parseJitsiUrl(url) {
  try { const u = new URL(url); const room = decodeURIComponent(u.pathname.replace(/^\/+/, '').split('/')[0] || ''); return room ? { domain: u.host, room } : null } catch { return null }
}

// Remember which room belongs to a meeting, so a live meeting can link back to its room.
export const rememberRoom = (meetingId, hash) => setPref(`room.${meetingId}`, hash)

// One click: create a room, send the notetaker, open the room.
export async function newMeetingRoom() {
  let room
  try { room = await api.post('/jitsi/rooms', {}) } catch (e) {
    toast(e.status === 404 || e.status === 405 ? 'Meeting rooms are not available on this server yet. Update Quill in StartOS.' : e.message, 'error')
    return
  }
  let hash = roomHash(room.domain, room.room)
  try {
    const m = await api.post('/bot/join', { url: room.url })
    const id = m.meeting_id || m.id
    hash = roomHash(room.domain, room.room, id)
    rememberRoom(id, hash)
  } catch (e) { toast(`The room is ready, but the notetaker could not join: ${e.message}`, 'error') }
  location.hash = hash
}

// Join an existing Jitsi URL (a calendar event) with the notetaker and open its room.
export async function joinWithBot(url, title) {
  const m = await api.post('/bot/join', { url, title: title || undefined })
  const id = m.meeting_id || m.id
  const j = parseJitsiUrl(url)
  if (!j) return `#/meeting/${encodeURIComponent(id)}`
  const hash = roomHash(j.domain, j.room, id)
  rememberRoom(id, hash)
  return hash
}
