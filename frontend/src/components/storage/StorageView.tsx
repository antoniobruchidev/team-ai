import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import {
  apiMessage, deleteStorageFile, listStorage, storageFileUrl, storageThumbUrl, uploadStorage,
} from '../../api/client'
import { useInView, useQueuedSrc } from '../../api/fileQueue'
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
function TextPreview({ url, group }: { url: string; group: string }) {
  const [text, setText] = useState<string | null>(null)
  const [ref, inView] = useInView<HTMLDivElement>()
  const { src, done } = useQueuedSrc(url, group, inView)
  useEffect(() => {
    if (!src) return
    let live = true
    fetch(src, { headers: { Range: 'bytes=0-2047' } })
      .then((r) => (r.ok ? r.text() : null))
      .then((t) => {
        if (live && t !== null) setText(t.split('\n').slice(0, PREVIEW_LINES).join('\n'))
      })
      .catch(() => undefined)
      .finally(done)
    return () => {
      live = false
    }
  }, [src, done])
  return <div ref={ref}>{text === null ? null : <pre className="storage-text">{text}</pre>}</div>
}

/** Image, video and audio files open full size; SVG is served as a download (it could run script), so it never does. */
function viewable(file: StorageFile): boolean {
  if (file.kind === 'image') return !file.name.toLowerCase().endsWith('.svg')
  return file.kind === 'audio' || file.kind === 'video'
}

/** One file at full size over the page, with a download link. */
function Viewer({ file, url, onClose }: { file: StorageFile; url: string; onClose: () => void }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [onClose])
  return createPortal(
    <div className="storage-viewer" role="dialog" aria-label={file.name} onClick={onClose}>
      <div className="storage-viewer-bar" onClick={(e) => e.stopPropagation()}>
        <span className="storage-viewer-name">{file.name}</span>
        <a href={url} download={file.name.split('/').pop()}>Download</a>
        <button type="button" onClick={onClose}>Close</button>
      </div>
      <div className="storage-viewer-body" onClick={(e) => e.stopPropagation()}>
        {file.kind === 'image' && <img src={url} alt={file.name} />}
        {file.kind === 'video' && <video controls autoPlay src={url} />}
        {file.kind === 'audio' && <audio controls autoPlay src={url} />}
      </div>
    </div>,
    document.body,
  )
}

interface PreviewProps {
  file: StorageFile
  url: string
  thumb: string
  group: string
  onOpen: () => void
}

/** A small JPEG of the file, queued behind the canvas data; the full image opens on click. */
function ImagePreview({ file, thumb, group, onOpen }: PreviewProps) {
  const [ref, inView] = useInView<HTMLImageElement>()
  const { src, done } = useQueuedSrc(thumb, group, inView)
  return (
    <img
      ref={ref}
      className="storage-img storage-open"
      src={src}
      alt={file.name}
      onLoad={done}
      onError={done}
      onClick={onOpen}
    />
  )
}

/** Plays only on click: no download until then, just the poster frame. */
function VideoPreview({ url, thumb, group }: PreviewProps) {
  const [ref, inView] = useInView<HTMLVideoElement>()
  const { src: poster, done } = useQueuedSrc(thumb, group, inView)
  // the poster is a plain image request the element makes itself: free the slot once it has had time to start
  useEffect(() => {
    if (!poster) return
    const img = new Image()
    img.onload = img.onerror = done
    img.src = poster
  }, [poster, done])
  return <video ref={ref} className="storage-video" controls preload="none" poster={poster} src={url} />
}

function Preview(props: PreviewProps) {
  const { file, url, group } = props
  if (file.kind === 'image' && viewable(file)) return <ImagePreview {...props} />
  if (file.kind === 'audio') return <audio controls preload="none" src={url} />
  if (file.kind === 'video') return <VideoPreview {...props} />
  if (file.kind === 'text') return <TextPreview url={url} group={group} />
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
  const [cut, setCut] = useState(false)
  const [filter, setFilter] = useState('')
  const [opened, setOpened] = useState<StorageFile | null>(null)
  const input = useRef<HTMLInputElement>(null)

  const refresh = useCallback(async () => {
    try {
      const r = await listStorage(slug, nodeId)
      setFiles(r.files)
      setTotal(r.total)
      setCut(r.cut)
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

  const needle = filter.trim().toLowerCase()
  const sorted = files && [...files].sort((a, b) => b.modified - a.modified || (a.name < b.name ? 1 : -1))
  const matching = sorted && needle ? sorted.filter((f) => f.name.toLowerCase().includes(needle)) : sorted
  const shown = matching && limit !== undefined ? matching.slice(0, limit) : matching

  return (
    <div className="storage nodrag nowheel">
      <div className="storage-bar">
        {files && (
          <span className="storage-count">
            {needle ? `${matching?.length ?? 0} of ${files.length} shown` : total === 1 ? '1 file' : `${total} files`}
          </span>
        )}
        {managed && (
          <>
            <button type="button" disabled={busy} onClick={() => input.current?.click()}>Upload</button>
            <input ref={input} type="file" multiple hidden onChange={(e) => void upload(e.target.files)} />
          </>
        )}
      </div>
      {limit === undefined && (
        <input
          type="search"
          className="storage-filter"
          placeholder="Filter files"
          aria-label="Filter files"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        />
      )}
      {cut && limit === undefined && (
        <div className="storage-count">Showing the newest {files?.length} of {total} files.</div>
      )}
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
            <Preview
              file={f}
              url={url}
              thumb={storageThumbUrl(slug, nodeId, f.name)}
              group={`${slug}/${nodeId}`}
              onOpen={() => setOpened(f)}
            />
            <div className="storage-actions">
              {viewable(f) && <button type="button" onClick={() => setOpened(f)}>Open</button>}
              <a href={url} download={f.name.split('/').pop()}>Download</a>
              {managed && <button type="button" onClick={() => void remove(f.name)}>Delete</button>}
            </div>
          </div>
        )
      })}
      {opened && <Viewer file={opened} url={storageFileUrl(slug, nodeId, opened.name)} onClose={() => setOpened(null)} />}
    </div>
  )
}
