import { useCallback, useEffect, useState } from 'react'
import { ApiError, api, apiMessage } from '../../api/client'
import { useToasts } from '../../store/toasts'
import { humanSize } from './StorageView'

type Volume = { bytes: number | null; cap_bytes: number; used_by: string | null }

const LIVE_REFRESH_MS = 60_000

/** A Storage holding a container's data (size, cap, who uses it), with Delete data. Measured again on
 *  each run status change and, while the run is live, every minute, so a serving container's growth
 *  and Over its cap show without waiting for the run to end. `title` is the Docker box it is wired
 *  into, null when it is not wired; `onGone` is told when the data is deleted. */
export default function VolumeView({ slug, nodeId, title, refreshKey, live = false, onGone }: {
  slug: string; nodeId: string; title: string | null; refreshKey?: string | null; live?: boolean; onGone?: () => void
}) {
  // undefined: not asked yet; null: no volume yet (the first run has not made one)
  const [vol, setVol] = useState<Volume | null | undefined>(undefined)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      setVol(await api.storageVolume(slug, nodeId))
      setError(null)
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) setVol(null)
      else setError(`Could not read the data: ${apiMessage(err)}`)
    }
  }, [slug, nodeId])

  useEffect(() => {
    void load()
  }, [load, refreshKey])

  useEffect(() => {
    if (!live) return
    const timer = setInterval(() => void load(), LIVE_REFRESH_MS)
    return () => clearInterval(timer)
  }, [load, live, refreshKey])

  const remove = async () => {
    if (!vol) return
    const size = vol.bytes === null ? 'size unknown' : humanSize(vol.bytes)
    if (!window.confirm(`Delete the data of this Storage (${size})? It cannot be undone.`)) return
    try {
      await api.deleteStorageVolume(slug, nodeId)
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) useToasts.getState().push('Stop the run and the operator first')
      else if (err instanceof ApiError && err.status === 404) {
        setVol(null)
        onGone?.()
      } else useToasts.getState().push(`Could not delete the data: ${apiMessage(err)}`)
      return
    }
    setVol(null)
    onGone?.()
  }

  const over = vol?.bytes != null && vol.bytes > vol.cap_bytes
  return (
    <div className="storage nodrag">
      <div className="storage-meta">
        <span className="storage-name">
          {vol?.used_by ?? title ? `Used by ${vol?.used_by ?? title}` : 'Not used by a Docker service'}
        </span>
      </div>
      {vol === null && <div className="storage-count">No data yet</div>}
      {vol && (
        <div className="storage-meta">
          <span className="storage-size">
            {vol.bytes === null ? 'size unknown' : humanSize(vol.bytes)} of {humanSize(vol.cap_bytes)}
          </span>
          {over && <span className="storage-over">Over its cap</span>}
          <button type="button" onClick={() => void remove()}>Delete data</button>
        </div>
      )}
      {error && <div className="storage-error">{error}</div>}
    </div>
  )
}
