export type SpokenPart = { say: string } | { pause: 'code' | 'table'; n: number }

const FENCE = /^\s*(```|~~~)/
const ROW = /^\s*\|/
const RULE = /^\s*([-*_])(\s*\1){2,}\s*$/
/** Longest utterance spoken in one go: iOS Safari and Android Chrome cut off or stall past this. */
const MAX_UTTERANCE = 200

// No lookbehind anywhere in this file: iOS Safari before 16.4 throws a SyntaxError on it.
function plain(line: string): string {
  const said = line
    .replace(/^\s{0,3}#{1,6}\s+/, '')
    .replace(/^\s*>\s?/, '')
    .replace(/^\s*(?:[-*+]|\d+[.)])\s+/, '')
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/https?:\/\/\S+/g, 'link')
    .replace(/`+([^`]*)`+/g, '$1')
    .replace(/(\*\*|\*|~~)(?=\S)(.+?)\1/g, '$2')
    .replace(/(^|\W)(__|_)(?=\S)(.+?)\2(?=\W|$)/g, '$1$3')
    .replace(/(\S)\*+/g, '$1')
    .replace(/\*+(\S)/g, '$1')
    .replace(/[`#~|]/g, ' ')
    .replace(/(^|\W)_+/g, '$1')
    .replace(/_+(?=\W|$)/g, '')
    .replace(/\s+/g, ' ')
    .trim()
  return /[\p{L}\p{N}]/u.test(said) ? said : ''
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
    const fence = FENCE.exec(line)
    if (fence) {
      flush()
      i++
      while (i < lines.length && !lines[i].trimStart().startsWith(fence[1])) i++
      parts.push({ pause: 'code', n: ++code })
    } else if (ROW.test(line)) {
      flush()
      while (i + 1 < lines.length && ROW.test(lines[i + 1])) i++
      parts.push({ pause: 'table', n: ++table })
    } else if (!RULE.test(line)) {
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
  for (const s of text.replace(/([.!?])\s+/g, '$1\n').split(/\n+/)) {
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

function pickVoice(): SpeechSynthesisVoice | undefined {
  const voices = speechSynthesis.getVoices()
  const en = (v: SpeechSynthesisVoice) => v.lang.replace('_', '-').toLowerCase()
  return voices.find((v) => en(v) === 'en-us') ?? voices.find((v) => en(v).startsWith('en'))
}

// Chrome may garbage-collect an utterance that nothing references before it fires onend.
let current: SpeechSynthesisUtterance | null = null

/** Reads `text` one sentence at a time, each started by the previous one's `onend`. The first
 *  utterance waits one tick after `cancel()`, which Safari needs. Returns a cancel function; after
 *  it runs, no callback fires. A speech error calls `onError` once and ends the chain. */
export function speakText(
  text: string,
  onPhrase: (phrase: string) => void,
  onDone: () => void,
  onError: () => void,
): () => void {
  const queue = sentences(text)
  let live = true
  let timer: ReturnType<typeof setTimeout> | null = null
  const next = () => {
    timer = null
    if (!live) return
    const phrase = queue.shift()
    if (phrase === undefined) {
      onDone()
      return
    }
    onPhrase(phrase)
    const u = new SpeechSynthesisUtterance(phrase)
    u.lang = 'en-US'
    const voice = pickVoice()
    if (voice) u.voice = voice
    u.onend = () => current === u && next()
    u.onerror = () => {
      if (!live) return
      live = false
      onError()
    }
    current = u
    speechSynthesis.speak(u)
  }
  cancelSpeech()
  timer = setTimeout(next, 0)
  return () => {
    live = false
    if (timer !== null) clearTimeout(timer)
    cancelSpeech()
  }
}
