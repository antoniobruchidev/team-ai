import { useEffect } from 'react'
import { followSuperStatus, useSuperStatus } from '../store/superStatus'

/** "Dogs out" while the reviewer decides approvals in edit workflows. On the desktop the Super button
 * already polls the status; `follow` makes the badge poll it itself where nothing else does (the phone). */
export default function DogsBadge({ follow = false }: { follow?: boolean }) {
  const on = useSuperStatus((s) => s.status?.dogs === true)
  useEffect(() => (follow ? followSuperStatus() : undefined), [follow])
  if (!on) return null
  return (
    <span className="chip dogs-badge" title="The reviewer is deciding approvals in edit workflows">
      Dogs out
    </span>
  )
}
