import { useEffect, useState } from 'react'
import { handedFileUrl } from '../../api/client'
import { useHandedStore, type HandedFile } from '../../store/handed'
import FloatingWindow from '../FloatingWindow'
import HtmlFrame from '../HtmlFrame'
import Markdown from '../Markdown'

/** The file's bytes as text, for the kinds that render from text. */
function useText(slug: string, id: string, wanted: boolean): { text: string | null; error: boolean } {
  const [state, setState] = useState<{ text: string | null; error: boolean }>({ text: null, error: false })
  useEffect(() => {
    if (!wanted) return
    let live = true
    fetch(handedFileUrl(slug, id))
      .then((res) => (res.ok ? res.text() : Promise.reject(new Error(String(res.status)))))
      .then((text) => live && setState({ text, error: false }))
      .catch(() => live && setState({ text: null, error: true }))
    return () => {
      live = false
    }
  }, [slug, id, wanted])
  return state
}

function Body({ slug, file }: { slug: string; file: HandedFile }) {
  const isImage = file.kind === 'image'
  const { text, error } = useText(slug, file.id, !isImage)
  if (isImage) return <img className="file-img" src={handedFileUrl(slug, file.id)} alt={file.title} />
  if (error) return <p className="file-note">Could not load this file.</p>
  if (text === null) return <p className="file-note">Loading…</p>
  if (file.kind === 'md') return <Markdown text={text} />
  if (file.kind === 'html') return <HtmlFrame html={text} title={file.title} />
  return <pre className="file-text">{text}</pre>
}

/** One handed file in a floating window. `_` puts it back in Files; `×` removes it. */
export default function FileWindow({ slug, file }: { slug: string; file: HandedFile }) {
  const store = useHandedStore()
  const hide = store((s) => s.hide)
  const remove = store((s) => s.remove)
  const [removeFailed, setRemoveFailed] = useState(false)
  return (
    <FloatingWindow
      title={file.title}
      subtitle={file.path}
      onClose={() => hide(file.id)}
      closeLabel="_"
      closeTitle="Back to Files"
      className="file-window"
      actions={
        <button type="button" title="Remove from Files" onClick={() => {
            setRemoveFailed(false)
            remove(slug, file.id).catch(() => setRemoveFailed(true))
          }}>
          ×
        </button>
      }
    >
      {removeFailed && <p className="file-note" role="alert">Could not remove this file.</p>}
      <Body slug={slug} file={file} />
    </FloatingWindow>
  )
}
