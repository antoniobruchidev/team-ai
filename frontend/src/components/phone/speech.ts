export type SpokenPart = { say: string } | { pause: 'code' | 'table'; n: number }

const FENCE = /^\s*(```|~~~)/
const ROW = /^\s*\|/
/** Longest utterance spoken in one go: iOS Safari and Android Chrome cut off or stall past this. */
const MAX_UTTERANCE = 200

function plain(line: string): string {
  return line
    .replace(/^\s{0,3}#{1,6}\s+/, '')
    .replace(/^\s*>\s?/, '')
    .replace(/^\s*(?:[-*+]|\d+[.)])\s+/, '')
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/`+([^`]*)`+/g, '$1')
    .replace(/(\*\*|__|\*|_|~~)(?=\S)(.+?)(?<=\S)\1/g, '$2')
    .replace(/[*_`#~]/g, '')
    .replace(/\s+/g, ' ')
    .trim()
}

/** Splits markdown into what is read aloud and where to stop: code blocks and tables become pauses. */
export function speakParts(markdown: string): SpokenPart[] {
  const parts: SpokenPart[] = []
  let text: string[] = []
  let code = 0
  let table = 0
  const flush = () => {
    const say = text.join('\n').trim()
    if (say) parts.push({ say })
    text = []
  }
  const lines = markdown.split('\n')
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]
    if (FENCE.test(line)) {
      flush()
      i++
      while (i < lines.length && !FENCE.test(lines[i])) i++
      parts.push({ pause: 'code', n: ++code })
    } else if (ROW.test(line)) {
      flush()
      while (i + 1 < lines.length && ROW.test(lines[i + 1])) i++
      parts.push({ pause: 'table', n: ++table })
    } else {
      const said = plain(line)
      if (said) text.push(said)
    }
  }
  flush()
  return parts
}

export function pauseText(p: { pause: 'code' | 'table'; n: number }): string {
  return `See ${p.pause === 'code' ? 'code block' : 'table'} ${p.n}.`
}

/** Sentence-sized chunks, none longer than MAX_UTTERANCE. */
export function sentences(text: string): string[] {
  const out: string[] = []
  for (const s of text.split(/(?<=[.!?])\s+|\n+/)) {
    let rest = s.trim()
    while (rest.length > MAX_UTTERANCE) {
      let cut = rest.lastIndexOf(' ', MAX_UTTERANCE)
      if (cut <= 0) cut = MAX_UTTERANCE
      out.push(rest.slice(0, cut).trim())
      rest = rest.slice(cut).trim()
    }
    if (rest) out.push(rest)
  }
  return out
}

export function canSpeak(): boolean {
  return typeof speechSynthesis !== 'undefined' && typeof SpeechSynthesisUtterance !== 'undefined'
}

export function cancelSpeech(): void {
  if (canSpeak()) speechSynthesis.cancel()
}

/** Reads `text` one sentence at a time, each started by the previous one's `onend`. Returns a
 *  cancel function; after it runs, no callback fires. */
export function speakText(text: string, onPhrase: (phrase: string) => void, onDone: () => void): () => void {
  const queue = sentences(text)
  let live = true
  const next = () => {
    if (!live) return
    const phrase = queue.shift()
    if (phrase === undefined) {
      onDone()
      return
    }
    onPhrase(phrase)
    const u = new SpeechSynthesisUtterance(phrase)
    u.lang = 'en-US'
    const voice = speechSynthesis.getVoices().find((v) => v.lang.toLowerCase().startsWith('en'))
    if (voice) u.voice = voice
    u.onend = next
    u.onerror = next
    speechSynthesis.speak(u)
  }
  cancelSpeech()
  next()
  return () => {
    live = false
    cancelSpeech()
  }
}
