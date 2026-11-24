import { useEffect } from 'react'
import { api } from '../api/client'

const POLL_MS = 5000

/** Shown in place of the app while the owner has not allowed this device (or has denied it). A pending
 * device polls a cheap read every 5 s and calls `onAllowed` once it goes through; a denied one stays put. */
export default function DeviceWaiting({ reason, onAllowed }: {
  reason: 'device_pending' | 'device_denied'
  onAllowed: () => void
}) {
  useEffect(() => {
    if (reason !== 'device_pending') return
    let stopped = false
    const every = setInterval(() => {
      api.workflows().then(
        () => {
          if (stopped) return
          stopped = true
          clearInterval(every)
          onAllowed()
        },
        () => {}, // still waiting
      )
    }, POLL_MS)
    return () => {
      stopped = true
      clearInterval(every)
    }
  }, [reason, onAllowed])

  return (
    <div className="canvas login-needed">
      <div className="login-panel" data-testid="device-waiting">
        {reason === 'device_denied' ? (
          <h2>This device was denied.</h2>
        ) : (
          <>
            <h2>Waiting for the owner</h2>
            <p>Allow this device in Settings → Devices on this machine or another allowed device.</p>
          </>
        )}
      </div>
    </div>
  )
}
