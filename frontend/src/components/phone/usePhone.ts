import { useCallback, useEffect, useState } from 'react'

export type PhoneViewName = 'phone' | 'canvas'

const QUERY = '(max-width: 640px)'
const KEY = 'harness.phoneView'

const isPhone = () => typeof window.matchMedia === 'function' && window.matchMedia(QUERY).matches

function remembered(): PhoneViewName {
  try {
    return localStorage.getItem(KEY) === 'canvas' ? 'canvas' : 'phone'
  } catch {
    return 'phone'
  }
}

/** Whether the screen is phone width, and which layout the owner chose there. */
export function usePhone(): { phone: boolean; view: PhoneViewName; setView: (v: PhoneViewName) => void } {
  const [phone, setPhone] = useState(isPhone)
  const [view, setViewState] = useState<PhoneViewName>(remembered)

  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return
    const mq = window.matchMedia(QUERY)
    const onChange = () => setPhone(mq.matches)
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [])

  const setView = useCallback((v: PhoneViewName) => {
    setViewState(v)
    try {
      localStorage.setItem(KEY, v)
    } catch {
      // private window: the choice lasts until the page closes
    }
  }, [])

  return { phone, view, setView }
}
