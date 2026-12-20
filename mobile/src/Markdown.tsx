import { memo, useMemo } from 'react';
import { ScrollView, StyleSheet, Text, View } from 'react-native';
import { blocks, blocksOf, type Block, type Span } from '@/markdown';
import { MONO } from '@/mono';
import { colors } from '@/theme';

/** Text an agent wrote, as native text. It is untrusted: nothing here loads from the network or can
 * be tapped (see `blocks`); the text can be selected and copied. `whole`: however long it is. */
export const Markdown = memo(function Markdown({ text, whole = false }: { text: string; whole?: boolean }) {
  const drawn = useMemo(() => (whole ? blocks(text, Infinity) : blocksOf(text)), [text, whole]);
  return <View style={styles.root}>{drawn.map((b, i) => renderBlock(b, i))}</View>;
});

function Spans({ spans, style }: { spans: Span[]; style?: object }) {
  return (
    <Text selectable style={[styles.text, style]}>
      {spans.map((s, i) => (
        <Text
          key={i}
          style={[s.bold && styles.bold, s.italic && styles.italic, s.code && styles.inlineCode]}
        >
          {s.text}
        </Text>
      ))}
    </Text>
  );
}

const HEADING_SIZE = [0, 22, 19, 17, 16, 15, 15];

function renderBlock(b: Block, key: number): React.ReactNode {
  switch (b.type) {
    case 'paragraph':
      return <Spans key={key} spans={b.spans} />;
    case 'heading':
      return (
        <Spans key={key} spans={b.spans} style={{ fontSize: HEADING_SIZE[b.level] ?? 15, fontWeight: '700' }} />
      );
    case 'code':
      return (
        <ScrollView key={key} horizontal style={styles.codeBox}>
          <Text selectable style={styles.code}>
            {b.text.replace(/\n$/, '')}
          </Text>
        </ScrollView>
      );
    case 'quote':
      return (
        <View key={key} style={styles.quote}>
          {b.blocks.map((x, i) => renderBlock(x, i))}
        </View>
      );
    case 'list':
      return (
        <View key={key} style={styles.list}>
          {b.items.map((item, i) => (
            <View key={i} style={styles.item}>
              <Text style={[styles.text, styles.marker]}>{b.ordered ? `${b.start + i}.` : '•'}</Text>
              <View style={styles.itemBody}>{item.map((x, j) => renderBlock(x, j))}</View>
            </View>
          ))}
        </View>
      );
    case 'rule':
      return <View key={key} style={styles.rule} />;
    case 'table':
      return (
        <ScrollView key={key} horizontal>
          <View>
            {b.rows.map((row, i) => (
              <View key={i} style={styles.row}>
                {row.map((cell, j) => (
                  <View key={j} style={styles.cell}>
                    <Spans spans={cell} style={i === 0 ? styles.bold : undefined} />
                  </View>
                ))}
              </View>
            ))}
          </View>
        </ScrollView>
      );
  }
}

const styles = StyleSheet.create({
  root: { gap: 8 },
  text: { color: colors.text, fontSize: 15, lineHeight: 21 },
  bold: { fontWeight: '700' },
  italic: { fontStyle: 'italic' },
  inlineCode: { fontFamily: MONO, backgroundColor: colors.panel2 },
  codeBox: { backgroundColor: colors.panel2, borderRadius: 6, padding: 8, flexGrow: 0 },
  code: { color: colors.text, fontFamily: MONO, fontSize: 13 },
  quote: { borderLeftWidth: 3, borderLeftColor: colors.border, paddingLeft: 10, gap: 6 },
  list: { gap: 4 },
  item: { flexDirection: 'row', gap: 8 },
  marker: { minWidth: 18 },
  itemBody: { flex: 1, gap: 4 },
  rule: { height: 1, backgroundColor: colors.border, marginVertical: 4 },
  row: { flexDirection: 'row' },
  cell: { minWidth: 90, padding: 6, borderWidth: StyleSheet.hairlineWidth, borderColor: colors.border },
});
