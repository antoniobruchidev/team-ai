/** A state machine over MediaRecorder: idle -> recording -> stopped (a clip) or cancelled. */

export const MAX_RECORD_MS = 5 * 60 * 1000
const MIME_TYPES = ['audio/webm;codecs=opus', 'audio/mp4', 'audio/webm']

/** The first container the browser can record, or undefined to let it choose. */
export function pickMime(): string | undefined {
  if (typeof MediaRecorder.isTypeSupported !== 'function') return undefined
  return MIME_TYPES.find((t) => MediaRecorder.isTypeSupported(t))
}

export class ClipRecorder {
  private stream: MediaStream | null = null
  private rec: MediaRecorder | null = null
  private chunks: Blob[] = []
  private limit: ReturnType<typeof setTimeout> | null = null
  private dead = false
  private done: ((clip: Blob | null) => void) | null = null

  private onLimit: () => void
  private onFail: (clip: Blob | null) => void
  /** onLimit runs at the 5:00 cap (the owner then calls stop()); onFail runs when the browser
   *  ends the recording itself, with whatever was captured (null if nothing). */
  constructor(onLimit: () => void, onFail: (clip: Blob | null) => void) {
    this.onLimit = onLimit
    this.onFail = onFail
  }

  get active(): boolean {
    return this.rec !== null
  }

  async start(): Promise<void> {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
    if (this.dead) {
      stream.getTracks().forEach((t) => t.stop())
      return
    }
    this.stream = stream
    const mimeType = pickMime()
    const rec = new MediaRecorder(stream, mimeType ? { mimeType } : undefined)
    this.rec = rec
    this.chunks = []
    rec.ondataavailable = (e) => {
      if (e.data.size > 0) this.chunks.push(e.data)
    }
    rec.onstop = () => {
      const type = rec.mimeType || mimeType || 'audio/webm'
      const clip = this.dead ? null : new Blob(this.chunks, { type })
      this.release()
      this.done?.(clip)
      this.done = null
    }
    rec.onerror = () => this.fail()
    stream.getTracks().forEach((t) => t.addEventListener('ended', () => this.fail()))
    rec.start(1000) // a timeslice, so audio already captured survives a recording the browser ends
    this.limit = setTimeout(this.onLimit, MAX_RECORD_MS)
  }

  /** Stops recording and the microphone; answers the clip. */
  stop(): Promise<Blob | null> {
    const rec = this.rec
    if (!rec || rec.state === 'inactive') return Promise.resolve(null)
    return new Promise((resolve) => {
      this.done = resolve
      rec.stop()
    })
  }

  private fail(): void {
    const rec = this.rec
    if (!rec || this.dead) return
    const type = rec.mimeType || 'audio/webm'
    const clip = this.chunks.length ? new Blob(this.chunks, { type }) : null
    rec.onstop = null
    rec.onerror = null
    if (rec.state !== 'inactive') rec.stop()
    this.release()
    if (this.done) {
      // A stop() is already waiting for the clip; it handles the result.
      this.done(clip)
      this.done = null
    } else this.onFail(clip)
  }

  /** Throws the recording away and releases the microphone. */
  dispose(): void {
    this.dead = true
    const rec = this.rec
    if (rec && rec.state !== 'inactive') rec.stop()
    this.release()
  }

  private release(): void {
    if (this.limit) clearTimeout(this.limit)
    this.limit = null
    this.stream?.getTracks().forEach((t) => t.stop())
    this.stream = null
    this.rec = null
  }
}
