import { useCallback, useEffect, useState } from 'react'
import { ApiError, api, apiMessage } from '../../api/client'
import { useToasts } from '../../store/toasts'
import { humanSize } from './StorageView'

type Volume = { bytes: number | null; cap_bytes: number; used_by: string | null }

/** A Storage wired into a Docker service: the container's data (size, cap, who uses it), with Delete data. */
export default function VolumeView({ slug, nodeId, title, refreshKey }: {
  slug: string; nodeId: string; title: string; refreshKey?: string | null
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

  const remove = async () => {
    if (!vol) return
    const size = vol.bytes === null ? 'size unknown' : humanSize(vol.bytes)
    if (!window.confirm(`Delete the data of this Storage (${size})? It cannot be undone.`)) return
    try {
      await api.deleteStorageVolume(slug, nodeId)
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) useToasts.getState().push('Stop the run and the operator first')
      else if (err instanceof ApiError && err.status === 404) setVol(null)
      else useToasts.getState().push(`Could not delete the data: ${apiMessage(err)}`)
      return
    }
    setVol(null)
  }

  const over = vol?.bytes != null && vol.bytes > vol.cap_bytes
  return (
    <div className="storage nodrag">
      <div className="storage-meta">
        <span className="storage-name">Used by {vol?.used_by ?? title}</span>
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
