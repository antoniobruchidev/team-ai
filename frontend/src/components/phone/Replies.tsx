import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { api, type OperatorReply } from '../../api/client'
import { connectReplies } from '../../api/ws'
import { canSpeak, cancelSpeech, pauseText, speakParts, speakText, type SpokenPart } from './speech'

const KEEP = 50
const replyKey = (r: OperatorReply) => `${r.id}:${r.at}`
const storeKey = (slug: string) => `harness.heard.${slug}`

function readHeard(slug: string): string[] {
  try {
    const v: unknown = JSON.parse(localStorage.getItem(storeKey(slug)) ?? '[]')
    return Array.isArray(v) ? v.filter((k): k is string => typeof k === 'string') : []
  } catch {
    return []
  }
}

function writeHeard(slug: string, keys: string[]) {
  try {
    localStorage.setItem(storeKey(slug), JSON.stringify(keys.slice(-KEEP)))
  } catch {
    // private window: heard lasts until the page closes
  }
}

function ageText(at: number): string {
  const s = Math.max(0, Math.round(Date.now() / 1000 - at))
  if (s < 90) return `${s} s`
  const m = Math.round(s / 60)
  return m < 90 ? `${m} min` : `${Math.round(m / 60)} h`
}

interface Play {
  reply: OperatorReply
  parts: SpokenPart[]
  i: number
  phrase: string
  waiting: boolean
}

/** Shows "New reply · ▶ Listen" for the newest unheard notable reply and reads it aloud on tap.
 *  Playback controls render into `slot` (the phone footer); `onListening` tells the view when to show it. */
export default function Replies(props: { slug: string; slot: HTMLElement | null; disabled: boolean; onListening: (on: boolean) => void }) {
  return <RepliesFor key={props.slug} {...props} />
}

function RepliesFor({
  slug,
  slot,
  disabled,
  onListening,
}: {
  slug: string
  slot: HTMLElement | null
  disabled: boolean
  onListening: (on: boolean) => void
}) {
  const [replies, setReplies] = useState<OperatorReply[]>([])
  const [heard, setHeard] = useState<string[]>(() => readHeard(slug))
  const [play, setPlay] = useState<Play | null>(null)
  const [failedKey, setFailedKey] = useState<string | null>(null)
  const [offline, setOffline] = useState(false)
  const [, tick] = useState(0)
  const stop = useRef<() => void>(() => {})
  const cur = useRef<Play | null>(null)

  useEffect(() => {
    let live = true
    const refetch = () =>
      api
        .replies(slug)
        .then((rows) => live && setReplies(rows))
        .catch(() => {})
    void refetch()
    const conn = connectReplies(
      slug,
      (r) => setReplies((rows) => (rows.some((x) => replyKey(x) === replyKey(r)) ? rows : [...rows, r])),
      () => void refetch(),
      (reason) => reason === 'gave_up' && live && setOffline(true),
    )
    const timer = setInterval(() => tick((n) => n + 1), 5000)
    return () => {
      live = false
      conn.close()
      clearInterval(timer)
      stop.current()
      cancelSpeech()
    }
  }, [slug])

  const listening = play !== null
  useEffect(() => {
    onListening(listening)
    return () => onListening(false)
  }, [listening, onListening])

  const markHeard = useCallback(
    (r: OperatorReply) => {
      setHeard((h) => {
        const next = h.includes(replyKey(r)) ? h : [...h, replyKey(r)].slice(-KEEP)
        writeHeard(slug, next)
        return next
      })
    },
    [slug],
  )

  const close = useCallback(() => {
    stop.current()
    const p = cur.current
    cur.current = null
    setPlay(null)
    if (p) markHeard(p.reply)
  }, [markHeard])

  const run = useCallback(
    function run(reply: OperatorReply, parts: SpokenPart[], i: number) {
      stop.current()
      if (i >= parts.length) {
        close()
        return
      }
      const part = parts[i]
      const fail = () => {
        stop.current()
        cur.current = null
        setPlay(null)
        setFailedKey(replyKey(reply))
      }
      const set = (phrase: string, waiting: boolean) => {
        cur.current = { reply, parts, i, phrase, waiting }
        setPlay(cur.current)
      }
      set('', false)
      if ('say' in part) {
        stop.current = speakText(part.say, (ph) => set(ph, false), () => run(reply, parts, i + 1), fail)
      } else {
        const text = pauseText(part)
        stop.current = speakText(text, (ph) => set(ph, false), () => set(text, true), fail)
      }
    },
    [close],
  )

  const listen = (r: OperatorReply) => {
    setFailedKey(null)
    run(r, speakParts(r.text), 0)
  }
  const step = (to: number) => cur.current && run(cur.current.reply, cur.current.parts, to)

  // Only the newest notable reply counts: closing it must not bring back an older one.
  const newest = [...replies].reverse().find((r) => r.notable)
  const banner = newest && !heard.includes(replyKey(newest)) ? newest : undefined
  const shown = play?.reply ?? banner
  if (!shown && !offline) return null
  const failed = shown !== undefined && failedKey === replyKey(shown)

  return (
    <>
      {offline && <div className="rec-hint">live replies stopped — reload</div>}
      {shown && (
      <div className="reply-banner">
        {play ? (
          <span className="reply-phrase">{play.phrase ? `🔊 "${play.phrase}"` : '🔊'}</span>
        ) : (
          <>
            <span>{failed ? "Couldn't play the reply" : `New reply · ${ageText(shown.at)}`}</span>
            {canSpeak() ? (
              <button type="button" disabled={disabled} onClick={() => listen(shown)}>
                ▶ Listen
              </button>
            ) : (
              <>
                <span className="opnode-note">no voice on this browser</span>
                <button type="button" disabled>
                  ▶ Listen
                </button>
                <button type="button" onClick={() => markHeard(shown)}>
                  Close
                </button>
              </>
            )}
          </>
        )}
      </div>
      )}
      {play &&
        slot &&
        createPortal(
          <div className="reply-controls">
            <button type="button" onClick={() => step(0)}>
              ↺ Replay
            </button>
            <button type="button" disabled={!play.waiting} onClick={() => step(play.i + 1)}>
              Continue
            </button>
            <button type="button" onClick={() => step(play.i + 1)}>
              Skip
            </button>
            <button type="button" onClick={close}>
              Close
            </button>
          </div>,
          slot,
        )}
    </>
  )
}
