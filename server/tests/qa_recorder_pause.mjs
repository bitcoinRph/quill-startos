// Drives the web app's recorder (web/js/recorder.js) in Node with a fake socket, and prints what it
// sent to the server, in order, as one JSON line. Run by test_qa_recorder_pause.py.
import { pathToFileURL } from 'node:url'

const sent = []
class FakeSocket {
  static OPEN = 1
  constructor() {
    this.readyState = FakeSocket.OPEN
    this.bufferedAmount = 0
    FakeSocket.last = this
  }
  send(data) {
    if (typeof data === 'string') {
      const msg = JSON.parse(data)
      sent.push(msg.track_id ? `${msg.type}:${msg.track_id}` : msg.type)
    } else {
      const bytes = new Uint8Array(data.buffer || data)
      sent.push('audio:' + new TextDecoder().decode(bytes.subarray(1, 1 + bytes[0])))
    }
  }
  close() {}
}
globalThis.WebSocket = FakeSocket
globalThis.document = { baseURI: 'http://quill.test/', visibilityState: 'visible', addEventListener() {} }
globalThis.window = { addEventListener() {} }

const { recorder } = await import(pathToFileURL(process.argv[2]).href)
recorder.phase = 'recording'
recorder.meetingId = 'not_aaaaaaaaaaaaaa'
recorder.tracks = [
  { track_id: 'mic', kind: 'mic', speaker: 'me', label: '', sample_rate: 16000, active: true },
  { track_id: 'tab', kind: 'system', speaker: 'them', label: '', sample_rate: 16000, active: true },
]
recorder.connect()
FakeSocket.last.onopen()
const frame = (id) => recorder.onFrame({ id, pcm: new ArrayBuffer(3200), rms: 0.01 })

frame('mic')
frame('tab')
recorder.setPaused(true)
frame('mic') // captured while paused: not sent
recorder.setPaused(false)
frame('mic')
frame('tab')

console.log(JSON.stringify(sent))
process.exit(0)
