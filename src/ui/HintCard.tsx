import { ScrollView, StyleSheet, Text, View } from 'react-native';
import { HINT_LEVEL_LABELS, type useHints } from '../hints';
import { ActionButton } from './Controls';
import { STALL_LABEL } from './HistoryView';

export function HintCard({ current, advance, dismiss, ask }: Pick<ReturnType<typeof useHints>, 'current' | 'advance' | 'dismiss'> & { ask: (hint: string) => void }) {
  if (!current) return null;
  return (
    <View style={styles.card}>
      <View style={styles.header}>
        <Text style={styles.title}>{HINT_LEVEL_LABELS[current.level]} · {STALL_LABEL[current.type]}</Text>
        <Text style={styles.source}>{current.source === 'offline' ? '本地提示' : current.source === 'teacher' ? `人工智能提示 · ${current.teacher}风格` : '正在联系教师端'}</Text>
      </View>
      <ScrollView style={styles.scroll} contentContainerStyle={styles.copy}>
        <Text accessibilityLiveRegion="polite" style={styles.text}>{current.text}</Text>
      </ScrollView>
      <View style={styles.actions}>
        <ActionButton label="收起" onPress={dismiss} />
        {current.source !== 'loading' && <ActionButton label="接着问老师" onPress={() => ask(current.text)} />}
        {current.level < 3 && <ActionButton label="再提示一点" primary onPress={advance} disabled={current.source === 'loading'} />}
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  card: { alignSelf: 'center', width: '100%', maxWidth: 540, maxHeight: '94%', padding: 12, gap: 5,
    backgroundColor: '#f1f6f3', borderColor: '#b4c8bb', borderWidth: 1, borderRadius: 9 },
  header: { flexDirection: 'row', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: 4 },
  title: { fontWeight: '700', fontSize: 15, color: '#244636' }, source: { color: '#53705d', fontSize: 12 },
  scroll: { flexGrow: 0, flexShrink: 1 }, copy: { paddingVertical: 3 },
  text: { fontSize: 16, color: '#22392b', lineHeight: 23 },
  actions: { flexDirection: 'row', justifyContent: 'flex-end', gap: 6, flexWrap: 'wrap' },
});
