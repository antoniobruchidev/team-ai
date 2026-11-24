import { useEffect, useState, type FormEvent } from 'react'
import { errorCode, shellApi } from '../../api/client'
import { useShell } from '../../store/shell'
import { message } from '../settings/WebhooksTab'

/** Every shell refusal, in plain words. */
export const SHELL_MESSAGES: Record<string, string> = {
  shell_wrong: 'Wrong password.',
  shell_locked_out:
    'Too many wrong passwords: clear it in Settings → Devices from this machine or another unlocked device.',
  shell_host_limit: 'Too many wrong passwords on this machine in the last hour.',
  shell_no_password: 'No shell password is set: run scripts/shell-password.sh on this machine.',
  shell_off: 'Shell handoffs are off: set HARNESS_SHELL_HANDOFF=1 in .env and restart TeamAI.',
  shell_counters_corrupt:
    'The wrong-password counter file in ~/.config/harness is damaged, so remote unlocks are refused: delete shell_unlock_failures.json on this machine.',
  shell_counters_unwritable:
    'The wrong-password counter in ~/.config/harness cannot be saved, so remote unlocks are refused: fix that folder on this machine.',
  shell_no_device: 'This browser has no device record (device approval is off), so it cannot unlock the shell.',
  shell_own_lockout:
    'A device cannot clear its own lockout: clear it in Settings → Devices from this machine or another unlocked device.',
  shell_locked: 'Unlock the shell first.',
}

/** A shell refusal's plain message, or the usual error text. */
export function shellMessage(err: unknown): string {
  const code = errorCode(err)
  return (code && SHELL_MESSAGES[code]) || message(err)
}

/** The shell password prompt. A good password puts the unlock in page memory, then `onUnlocked` runs. */
export default function ShellUnlock({ onUnlocked }: { onUnlocked?: () => void }) {
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setErr(null)
    try {
      useShell.getState().setUnlock(await shellApi.unlock(password))
      setPassword('')
      onUnlocked?.()
    } catch (e) {
      setErr(shellMessage(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="shell-unlock" onSubmit={(e) => void submit(e)}>
      <input
        type="password"
        aria-label="Shell password"
        placeholder="Shell password"
        autoComplete="off"
        value={password}
        onChange={(e) => setPassword(e.target.value)}
      />
      <button type="submit" disabled={busy || !password}>Unlock</button>
      {err && <div className="settings-err" role="alert">{err}</div>}
    </form>
  )
}

const HIDDEN_LOCK_MS = 30_000

/** The page hidden for 30 s ends this tab's unlock, here and on the server; leaving the page ends it
 *  on the server. Mounted once, by App. */
export function useShellAutoLock() {
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | null = null
    const onChange = () => {
      if (timer !== null) clearTimeout(timer)
      timer = null
      if (document.visibilityState !== 'hidden') return
      timer = setTimeout(() => {
        timer = null
        const { unlock, setUnlock } = useShell.getState()
        if (unlock === null) return
        setUnlock(null)
        void shellApi.lock(unlock).catch(() => {})
      }, HIDDEN_LOCK_MS)
    }
    // A reload or a closed tab: the server ends this tab's unlock now rather than after 10 minutes
    // idle. A beacon cannot set headers, so the token rides in the query (masked in the server log).
    const onHide = () => {
      const { unlock } = useShell.getState()
      if (unlock === null || typeof navigator.sendBeacon !== 'function') return
      navigator.sendBeacon(`/api/shell/lock?unlock=${encodeURIComponent(unlock)}`)
    }
    document.addEventListener('visibilitychange', onChange)
    window.addEventListener('pagehide', onHide)
    return () => {
      window.removeEventListener('pagehide', onHide)
      document.removeEventListener('visibilitychange', onChange)
      if (timer !== null) clearTimeout(timer)
    }
  }, [])
}
