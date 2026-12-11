import { afterEach, expect, test } from 'vitest'
import { handedFileUrl, setMediaResolver, storageFileUrl, storageThumbUrl } from './client'

afterEach(() => setMediaResolver(null))

test('without a resolver the URLs are the desktop ones', () => {
  expect(storageThumbUrl('wf', 'n1', 'a b/c.png')).toBe('/api/workflows/wf/storage/n1/thumbs/a%20b/c.png')
  expect(storageFileUrl('wf', 'n1', 'c.png')).toBe('/api/workflows/wf/storage/n1/files/c.png')
  expect(handedFileUrl('wf', 'f1')).toBe('/api/workflows/wf/files/f1')
})

test('a resolver answer is used, and a null falls back to the URL', () => {
  setMediaResolver((kind, _s, a, b) => (kind === 'thumb' ? `data:image/jpeg;base64,${a}${b}` : null))
  expect(storageThumbUrl('wf', 'n1', 'c.png')).toBe('data:image/jpeg;base64,n1c.png')
  expect(storageFileUrl('wf', 'n1', 'c.png')).toBe('/api/workflows/wf/storage/n1/files/c.png')
  expect(handedFileUrl('wf', 'f1')).toBe('/api/workflows/wf/files/f1')
})
