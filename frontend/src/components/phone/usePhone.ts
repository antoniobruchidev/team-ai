import { useEffect, useState } from 'react'

const QUERY = '(max-width: 640px)'

const isPhone = () => typeof window.matchMedia === 'function' && window.matchMedia(QUERY).matches

/** Whether the screen is phone width; the phone always gets the phone layout. */
export function usePhone(): { phone: boolean } {
  const [phone, setPhone] = useState(isPhone)

  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return
    const mq = window.matchMedia(QUERY)
    const onChange = () => setPhone(mq.matches)
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [])

  return { phone }
}
