import { useCallback, useEffect, useRef, useState } from 'react'
import { apiMessage, deleteStorageFile, listStorage, storageFileUrl, uploadStorage } from '../../api/client'
import type { StorageFile } from '../../types'

const PREVIEW_LINES = 5

/** 1536 -> "1.5 KB". */
export function humanSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let v = bytes / 1024
  let i = 0
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024
    i++
  }
  return `${v >= 10 ? Math.round(v) : Math.round(v * 10) / 10} ${units[i]}`
}

/** The first lines of a text file, fetched as plain text (never as HTML). */
function TextPreview({ url }: { url: string }) {
  const [text, setText] = useState<string | null>(null)
  useEffect(() => {
    let live = true
    fetch(url, { headers: { Range: 'bytes=0-2047' } })
      .then((r) => (r.ok ? r.text() : null))
      .then((t) => {
        if (live && t !== null) setText(t.split('\n').slice(0, PREVIEW_LINES).join('\n'))
      })
      .catch(() => undefined)
    return () => {
      live = false
    }
  }, [url])
  return text === null ? null : <pre className="storage-text">{text}</pre>
}

function Preview({ file, url }: { file: StorageFile; url: string }) {
  // SVG is served as a download (it could run script), so it never previews
  if (file.kind === 'image' && !file.name.toLowerCase().endsWith('.svg')) {
    return <img className="storage-img" src={url} alt={file.name} />
  }
  if (file.kind === 'audio') return <audio controls preload="none" src={url} />
  if (file.kind === 'video') return <video className="storage-video" controls preload="metadata" src={url} />
  if (file.kind === 'text') return <TextPreview url={url} />
  return null
}

interface Props {
  slug: string
  nodeId: string
  managed: boolean
  /** Show only the newest `limit` files, with a count. */
  limit?: number
  /** Bump to list again (the run finished). */
  refreshKey?: unknown
}

/** A Storage node's files, newest first: previews, download links, and (managed) upload and delete. */
export default function StorageView({ slug, nodeId, managed, limit, refreshKey }: Props) {
  const [files, setFiles] = useState<StorageFile[] | null>(null)
  const [total, setTotal] = useState(0)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const input = useRef<HTMLInputElement>(null)

  const refresh = useCallback(async () => {
    try {
      const r = await listStorage(slug, nodeId)
      setFiles(r.files)
      setTotal(r.total)
      setError(null)
    } catch (err) {
      setError(`Could not list the files: ${apiMessage(err)}`)
    }
  }, [slug, nodeId])

  useEffect(() => {
    void refresh()
  }, [refresh, refreshKey])

  const upload = async (chosen: FileList | null) => {
    if (!chosen || chosen.length === 0) return
    setBusy(true)
    try {
      for (const f of Array.from(chosen)) await uploadStorage(slug, nodeId, f)
      setError(null)
    } catch (err) {
      setError(`Could not upload: ${apiMessage(err)}`)
    } finally {
      setBusy(false)
      if (input.current) input.current.value = ''
      await refresh()
    }
  }

  const remove = async (name: string) => {
    if (!window.confirm(`Delete ${name}?`)) return
    try {
      await deleteStorageFile(slug, nodeId, name)
    } catch (err) {
      setError(`Could not delete: ${apiMessage(err)}`)
      return
    }
    await refresh()
  }

  const shown = files && limit !== undefined ? files.slice(0, limit) : files

  return (
    <div className="storage nodrag nowheel">
      <div className="storage-bar">
        {files && <span className="storage-count">{total === 1 ? '1 file' : `${total} files`}</span>}
        {managed && (
          <>
            <button type="button" disabled={busy} onClick={() => input.current?.click()}>Upload</button>
            <input ref={input} type="file" multiple hidden onChange={(e) => void upload(e.target.files)} />
          </>
        )}
      </div>
      {error && <div className="storage-error">{error}</div>}
      {shown?.map((f) => {
        const url = storageFileUrl(slug, nodeId, f.name)
        return (
          <div key={f.name} className="storage-row">
            <div className="storage-meta">
              <span className="storage-name" title={f.name}>{f.name}</span>
              <span className="storage-size">{humanSize(f.size)}</span>
              <span className="storage-time">{new Date(f.modified * 1000).toLocaleString()}</span>
            </div>
            <Preview file={f} url={url} />
            <div className="storage-actions">
              <a href={url} download={f.name.split('/').pop()}>Download</a>
              {managed && <button type="button" onClick={() => void remove(f.name)}>Delete</button>}
            </div>
          </div>
        )
      })}
    </div>
  )
}
