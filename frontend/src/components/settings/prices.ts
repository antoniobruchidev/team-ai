import type { ModelPrices, PerSecond, ServiceEntry, ServiceFields } from '../../types'

/** Display helpers for model media prices and service prices, shared by Settings, the node details and proposals. */

const money = (v: number | null) => (v === null ? '—' : v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 6 }))

export type Media = Pick<ModelPrices, 'per_image' | 'per_input_image' | 'per_second'>

/** A new model's prices: none yet. */
export const NO_PRICES: ModelPrices = {
  input_per_m: null,
  output_per_m: null,
  cache_write_per_m: null,
  cache_read_per_m: null,
  per_image: null,
  per_input_image: null,
  per_second: null,
}

export const MEDIA_LABELS = { per_image: 'Per image', per_input_image: 'Per input image', per_second: 'Per second' } as const

/** `0.2`, or `480p 0.115, 720p 0.249` for a price per resolution. */
export const perSecondText = (v: PerSecond) =>
  v === null || typeof v === 'number' ? money(v) : Object.entries(v).map(([res, p]) => `${res} ${money(p)}`).join(', ')

/** The media prices that are set, as label and text. */
export const mediaLines = (m: Media): [string, string][] => [
  ...(m.per_image !== null ? [[MEDIA_LABELS.per_image, money(m.per_image)] as [string, string]] : []),
  ...(m.per_input_image !== null ? [[MEDIA_LABELS.per_input_image, money(m.per_input_image)] as [string, string]] : []),
  ...(m.per_second !== null ? [[MEDIA_LABELS.per_second, perSecondText(m.per_second)] as [string, string]] : []),
]

export const SERVICE_KEY_CHIP: Record<ServiceEntry['key_state'], { text: string; cls: string }> = {
  set: { text: 'key set', cls: 'settings-chip-ok' },
  none: { text: 'no key', cls: 'settings-chip-err' },
  not_needed: { text: 'no key needed', cls: '' },
}

export const dollars = (v: number) => `$${v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 6 })}`

/** `$1.50 per 1000 page`, `$0.40 per hour`, or `no price`. */
export function servicePrice(s: ServiceFields): string {
  if (s.price === null || s.price === undefined) return 'no price'
  if (s.charge === 'hour') return `${dollars(s.price)} per hour`
  const per = s.per !== undefined && s.per !== 1 ? `${s.per} ` : ''
  return `${dollars(s.price)} per ${per}${s.unit ?? 'unit'}`
}
