// getDisplayMedia alone says nothing about the sound sources in the picker.
// These are hints for the UI. Only the returned stream tells us what was shared.
export function captureChoices({ mediaDevices, userAgent = '', userAgentData }) {
  const platform = userAgentData?.platform || userAgent
  const tab = !!mediaDevices?.getDisplayMedia && /Chrom(e|ium)\//i.test(userAgent)
    && !/Android|iPhone|iPad|Mobile/i.test(userAgent)
  const preferred = tab && /Windows|CrOS|Chrome ?OS/i.test(platform)
  const mac = tab && /macOS|Macintosh|Mac OS X/i.test(platform)
  let system = ''
  if (preferred || mac) {
    system = `${screenHelp} Quill records everything your computer plays, even alerts.`
    if (mac) system += ' You need recent versions of macOS and Chrome. If you can’t share sound, open the call in a tab and use tab audio.'
  }
  return { tab: tab ? tabHelp : '', system, defaultMode: preferred ? 'system' : 'mic' }
}

export function displayOptions(mode) {
  const whole = mode === 'system'
  return {
    video: { displaySurface: whole ? 'monitor' : 'browser' },
    audio: {
      echoCancellation: false, noiseSuppression: false, autoGainControl: false,
      suppressLocalAudioPlayback: false, restrictOwnAudio: true,
    },
    selfBrowserSurface: 'exclude',
    systemAudio: whole ? 'include' : 'exclude',
    monitorTypeSurfaces: whole ? 'include' : 'exclude',
    windowAudio: 'exclude',
  }
}

const tabHelp = 'Pick the tab with your call and turn on “Share tab audio”.'
const screenHelp = 'Pick “Entire screen” and turn on “Share system audio”.'

export function missingAudio(surface, mode) {
  if (surface === 'browser') return `The tab sent no sound. ${tabHelp}`
  if (surface === 'window') return `The window sent no sound. ${mode === 'system' ? screenHelp : tabHelp}`
  if (surface === 'monitor') return `The screen sent no sound. ${mode === 'system' ? screenHelp : tabHelp}`
  return `No sound was shared. ${mode === 'system' ? screenHelp + ' Or try tab audio.' : tabHelp}`
}

export function captureError(ex, mode) {
  if (ex.name === 'NotAllowedError' || ex.name === 'SecurityError') {
    const help = mode === 'system' ? screenHelp : mode === 'tab' ? tabHelp : ''
    return `Recording didn’t start. Allow access to your microphone. Open the site controls beside the address bar, then set Microphone to Allow. ${help}`.trim()
  }
  if (ex.name === 'NotFoundError') return 'No microphone was found on this device.'
  if (ex.name === 'NotReadableError') return 'Could not read the sound. Check your microphone and sharing settings.'
  return ex.message || String(ex)
}
