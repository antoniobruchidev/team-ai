import { useCallback, useEffect, useRef, useState } from 'react'
import { isShellLocked, shellApi } from '../../api/client'
import { connectShellHandoffs, openShellSocket } from '../../api/ws'
import { isLive, useHandoffStore, useShell, type Handoff } from '../../store/shell'
import FloatingWindow from '../FloatingWindow'
import { usePhone } from '../phone/usePhone'
import XtermView, { type Xterm } from '../XtermView'
import ShellUnlock, { shellMessage } from './ShellUnlock'

export const SHELL_TITLE = 'Command from the Operator'
export const PHONE_LINE = 'A command from the Operator is waiting: open TeamAI on a desktop.'
const GONE = 'This session is gone: TeamAI restarted or it was dropped.'

/** The end marker: `exit N`, `cancelled`, `closed` or `expired`; null while it is live. */
export function endMarker(h: Handoff): string | null {
  if (isLive(h.state)) return null
  return h.state === 'exited' ? `exit ${h.exit ?? '?'}` : h.state
}

/** The reason, where it runs and the whole command, as plain text: the owner reads all of it here,
 * however long, before pressing Enter. Never markup, never through the terminal. */
function Detail({ d }: { d: Handoff }) {
  const command = d.command ?? ''
  return (
    <div className="shell-detail">
      <div className="shell-reason">{d.reason}</div>
      <div className="shell-where">
        in <code>{d.cwd}</code> · {[...command].length} characters
      </div>
      <pre className="shell-cmd" data-testid="shell-command">{command}</pre>
    </div>
  )
}

/** One handed-over command: Locked and the unlock prompt on a locked remote device; otherwise the
 * full command as text above its terminal, where only a bare Enter runs it (the backend's rule). */
export function ShellWindow({ slug, h, title = SHELL_TITLE }: { slug: string; h: Handoff; title?: string }) {
  const handoffStore = useHandoffStore()
  const status = useShell((s) => s.status)
  const unlock = useShell((s) => s.unlock)
  const local = !!status?.local
  const allowed = status !== null && (local || unlock !== null)
  // The stream belongs to one unlock: a new one is a new socket.
  const stream = local ? 'local' : unlock
  const live = isLive(h.state)
  const liveRef = useRef(live)
  useEffect(() => {
    liveRef.current = live
  }, [live])
  const fitRef = useRef<() => void>(() => {})
  const [detail, setDetail] = useState<Handoff | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)

  const lapsed = useCallback(() => {
    // this machine never needs an unlock, so a refusal there is only a note
    if (useShell.getState().status?.local) setNote('The shell refused this machine.')
    else useShell.getState().setUnlock(null)
  }, [])

  useEffect(() => {
    setDetail(null)
    setNote(null)
    if (!allowed) return
    let on = true
    shellApi.get(slug, h.id).then(
      (d) => on && !d.locked && setDetail(d),
      (e) => {
        if (!on) return
        if (isShellLocked(e)) lapsed()
        else setNote(`Could not load the command, so it cannot be run here: ${shellMessage(e)}`)
      },
    )
    return () => {
      on = false
    }
  }, [slug, h.id, allowed, stream, lapsed])

  const attach = useCallback(
    (t: Xterm) => {
      let replayed = false // the scrollback was drawn for the session's size: fit only after it
      const sock = openShellSocket(h.id, local ? null : unlock, {
        output: (data) => {
          if (replayed) t.write(data)
          else
            t.write(data, () => {
              replayed = true
              fitRef.current()
            })
        },
        size: (cols, rows) => t.resize(cols, rows),
        locked: lapsed,
        closed: (code) => setNote(code === 4404 ? GONE : 'Disconnected.'),
      })
      fitRef.current = () => {
        if (!replayed) return
        const size = t.fit()
        if (size) sock.resize(size[0], size[1])
      }
      // once it has ended the window is read-only: nothing typed is sent
      t.onData((d) => {
        if (liveRef.current) sock.keys(d)
      })
      return () => sock.close()
    },
    [h.id, local, unlock, lapsed],
  )

  const close = async () => {
    const hide = () => handoffStore.getState().hide(h.id)
    if (!allowed || !live) return hide()
    if (!window.confirm(h.state === 'running' ? 'Stop the command?' : 'Close it without running it?')) return
    setErr(null)
    try {
      handoffStore.getState().received(await shellApi.close(slug, h.id))
      hide()
    } catch (e) {
      if (isShellLocked(e)) lapsed()
      setErr(shellMessage(e))
    }
  }

  const lockNow = async () => {
    const token = useShell.getState().unlock
    useShell.getState().setUnlock(null)
    await shellApi.lock(token).catch(() => {})
  }

  const marker = endMarker(h)
  return (
    <FloatingWindow
      title={title}
      subtitle={live ? h.state : undefined}
      onClose={() => void close()}
      closeTitle={live ? 'Close: a waiting command never runs, a running one is stopped' : 'Close the window'}
      className="shell-window"
      actions={
        !local && unlock !== null ? (
          <button type="button" title="End this device's shell unlock" onClick={() => void lockNow()}>
            Lock
          </button>
        ) : undefined
      }
    >
      {marker && <div className="shell-end">{marker}</div>}
      {err && <div className="settings-err" role="alert">{err}</div>}
      {status === null ? (
        <p className="file-note">Loading…</p>
      ) : !allowed ? (
        <div className="shell-lockbox">
          <p className="shell-locked">Locked</p>
          <p className="file-note">Unlock the shell to see and run this command.</p>
          <ShellUnlock />
        </div>
      ) : (
        <>
          {note && <p className="file-note" role="status">{note}</p>}
          {/* The terminal (and so Enter) only once the whole command is on screen to read. */}
          {detail && (
            <>
              <Detail d={detail} />
              <XtermView
                key={String(stream)}
                className="shell-term"
                onOpen={attach}
                onBoxResize={() => fitRef.current()}
                readOnly={!live}
              />
            </>
          )}
        </>
      )}
    </FloatingWindow>
  )
}

/** The open workflow's handed-over commands: the list, the bus, and a window per open one. On the
 * phone no window opens: one line says a command is waiting. */
export default function ShellWindows({ slug, title }: { slug: string; title?: string }) {
  const { phone } = usePhone()
  const handoffStore = useHandoffStore()
  const handoffs = handoffStore((s) => s.handoffs)
  const open = handoffStore((s) => s.open)

  useEffect(() => {
    const device = useShell.getState()
    const store = handoffStore.getState()
    handoffStore.setState({ handoffs: [], open: [] })
    shellApi.state().then(device.setStatus, () =>
      // unknown: treat it as a locked remote device, never as this machine
      device.setStatus({ on: false, local: false, unlocked: false, has_password: false }),
    )
    const refetch = () => void shellApi.list(slug).then(store.loaded).catch(() => {})
    refetch()
    const conn = connectShellHandoffs(slug, (h) => h.slug === slug && store.received(h), refetch)
    return () => conn.close()
  }, [slug, handoffStore])

  if (phone) {
    return handoffs.some((h) => h.slug === slug && h.state === 'waiting') ? (
      <div className="shell-phone-note" role="status">{PHONE_LINE}</div>
    ) : null
  }
  return (
    <>
      {open.map((id) => {
        const h = handoffs.find((x) => x.id === id)
        return h ? <ShellWindow key={id} slug={slug} h={h} title={title} /> : null
      })}
    </>
  )
}
