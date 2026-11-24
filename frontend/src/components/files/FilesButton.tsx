import { useEffect, useState } from 'react'
import { connectHanded } from '../../api/ws'
import { useHanded } from '../../store/handed'
import { usePhone } from '../phone/usePhone'
import FileWindow from './FileWindow'
import FilesModal from './FilesModal'

/** The Files button, its list, and the windows of the files that are open. Not on the phone. */
export default function FilesButton({ slug }: { slug: string }) {
  const { phone } = usePhone()
  if (phone) return null
  return <Files slug={slug} />
}

function Files({ slug }: { slug: string }) {
  const [listOpen, setListOpen] = useState(false)
  const files = useHanded((s) => s.files)
  const open = useHanded((s) => s.open)

  useEffect(() => {
    useHanded.setState({ files: [], open: [] })
    const refetch = () => void useHanded.getState().load(slug).catch(() => {})
    refetch()
    const conn = connectHanded(slug, (f) => useHanded.getState().received(f), refetch)
    return () => conn.close()
  }, [slug])

  return (
    <div className="runs-menu files-menu">
      <button type="button" onClick={() => setListOpen((o) => !o)} aria-haspopup="menu" aria-expanded={listOpen}>
        Files
        {files.length > 0 && <span className="files-count">{files.length}</span>}
      </button>
      {listOpen && <FilesModal onClose={() => setListOpen(false)} />}
      {open.map((id) => {
        const file = files.find((f) => f.id === id)
        return file ? <FileWindow key={id} slug={slug} file={file} /> : null
      })}
    </div>
  )
}
