import type { NodeTypeInfo, WfNode } from '../types'

/** What an approval surface says of a node that asks for the network; nothing when it does not. */
export function networkLines(network?: boolean, lan?: boolean, hostPorts?: number[]): string[] {
  if (!network) return []
  const lines = lan ? ['network: on', 'home network: on'] : ['network: on']
  return hostPorts?.length ? [...lines, `this machine's ports: ${hostPorts.join(', ')}`] : lines
}

/** The same from the code texts of a proposal: a Python node's text carries `network:on` and `lan:on` lines. */
export function networkLinesOfTexts(texts: string[] | null | undefined): string[] {
  const lines = (texts ?? []).flatMap((t) => t.split('\n'))
  return networkLines(lines.includes('network:on'), lines.includes('lan:on'))
}

/** The same for a node on the canvas: a Python node's config, or a library node's spec. */
export function networkLinesOfNode(node: WfNode | undefined, info: NodeTypeInfo | undefined): string[] {
  if (info?.library) return networkLines(info.library.network, info.library.lan, info.library.host_ports)
  const c = node?.config ?? {}
  return networkLines(c.network === true, c.lan === true)
}

export function NetworkLines({ lines }: { lines: string[] }) {
  return lines.length ? (
    <div className="pp-network">
      {lines.map((l) => (
        <div key={l}>{l}</div>
      ))}
    </div>
  ) : null
}
