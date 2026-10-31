import { useEffect, useState } from 'react'
import { getSandbox } from '../api/client'

/** In the top bar when code (or network) nodes cannot run here. Asked once on load; a failed call shows nothing. */
export default function SandboxNotice() {
  const [text, setText] = useState<string | null>(null)
  useEffect(() => {
    let live = true
    getSandbox().then(
      (s) => {
        if (!live) return
        if (!s.available) setText(`Code nodes cannot run: ${s.reason ?? 'the sandbox is unavailable'}`)
        else if (!s.network) setText(`Network nodes cannot run: ${s.network_reason ?? 'install passt'}`)
      },
      () => undefined,
    )
    return () => {
      live = false
    }
  }, [])
  return text ? <span className="topbar-error" title={text}>{text}</span> : null
}
