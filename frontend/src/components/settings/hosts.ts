/**
 * Client mirror of backend/app/providers/hosts.py `is_local_url`. It only defaults
 * the "this machine only" switch and shows the public-repo note; the server decides.
 * Keep the two in step: loopback, 10/8, 172.16/12, 192.168/16, fc00::/7 and the
 * .lan / .local / .internal name suffixes.
 */
const LOCAL_SUFFIXES = ['.lan', '.local', '.internal']

/** What urlsplit(url).hostname gives: lower-cased, no brackets, no userinfo, no port. */
function hostnameOf(url: string): string | null {
  const m = /^(?:[A-Za-z][A-Za-z0-9+.-]*:)?\/\/([^/?#]*)/.exec(url)
  if (!m) return null
  let netloc = m[1]
  netloc = netloc.slice(netloc.lastIndexOf('@') + 1)
  let host: string
  if (netloc.startsWith('[')) {
    const end = netloc.indexOf(']')
    if (end < 0) return null
    host = netloc.slice(1, end)
    if (!parseV6(host)) return null // a bracketed host must be IPv6, as in ipaddress
  } else {
    host = netloc.split(':')[0]
  }
  return host === '' ? null : host.toLowerCase()
}

function parseV4(s: string): number[] | null {
  const parts = s.split('.')
  if (parts.length !== 4) return null
  const out: number[] = []
  for (const p of parts) {
    if (!/^(0|[1-9]\d{0,2})$/.test(p)) return null // no leading zeros, like ipaddress
    const n = Number(p)
    if (n > 255) return null
    out.push(n)
  }
  return out
}

/** Eight 16-bit groups, or null when it is not an IPv6 address. */
function parseV6(raw: string): number[] | null {
  const s = raw.split('%')[0]
  const halves = s.split('::')
  if (halves.length > 2) return null
  const side = (part: string): number[] | null => {
    if (part === '') return []
    const groups: number[] = []
    const bits = part.split(':')
    for (let i = 0; i < bits.length; i++) {
      const g = bits[i]
      if (i === bits.length - 1 && g.includes('.')) {
        const v4 = parseV4(g)
        if (!v4) return null
        groups.push(v4[0] * 256 + v4[1], v4[2] * 256 + v4[3])
      } else if (/^[0-9a-f]{1,4}$/.test(g)) groups.push(parseInt(g, 16))
      else return null
    }
    return groups
  }
  const head = side(halves[0])
  if (!head) return null
  if (halves.length === 1) return head.length === 8 ? head : null
  const tail = side(halves[1])
  if (!tail || head.length + tail.length > 7) return null
  return [...head, ...new Array(8 - head.length - tail.length).fill(0), ...tail]
}

const v4Local = ([a, b]: number[]): boolean =>
  a === 127 || a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168)

export function isLocalUrl(url: string | null | undefined): boolean {
  if (!url) return false
  const host = hostnameOf(url.trim())?.replace(/\.+$/, '')
  if (!host) return false
  if (host === 'localhost' || LOCAL_SUFFIXES.some((s) => host.endsWith(s))) return true
  const v4 = parseV4(host)
  if (v4) return v4Local(v4)
  const v6 = parseV6(host)
  if (!v6) return false
  if (v6.slice(0, 7).every((g, i) => g === 0 && i < 7) && v6[7] === 1) return true // ::1
  if ((v6[0] & 0xfe00) === 0xfc00) return true // fc00::/7
  if (v6.slice(0, 5).every((g) => g === 0) && v6[5] === 0xffff) {
    return v6[6] >> 8 === 127 // ::ffff:127.x.x.x, loopback like Python 3.13
  }
  return false
}
