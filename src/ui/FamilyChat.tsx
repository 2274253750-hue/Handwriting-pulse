import { useEffect, useRef, useState, type ComponentRef, type ReactNode } from 'react';
import { Keyboard, Modal, ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { deviceRequest, newId, speak, stopSpeech } from '../classroom/device';
import type { FamilyRoom } from '../classroom/useCompanion';
import { ActionButton } from './Controls';

type Turn = {id: string; text: string; status: 'pending' | 'failed' | 'done'; reply?: string; error?: string};
type Props = {
  room: FamilyRoom; expanded: boolean; ready: boolean; openError: string; readAloud: boolean;
  onClose: () => void; onRetry: () => void; sharingControl: ReactNode;
};

export function FamilyChat({room, expanded, ready, openError, readAloud, onClose, onRetry, sharingControl}: Props) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [draft, setDraft] = useState('');
  const [notice, setNotice] = useState('');
  const request = useRef<AbortController | null>(null);
  const active = useRef(true);
  const reading = useRef(false);
  reading.current = expanded && readAloud;
  const scroll = useRef<ComponentRef<typeof ScrollView>>(null);
  useEffect(() => {
    active.current = true;
    return () => { active.current = false; request.current?.abort(); stopSpeech(); };
  }, []);
  async function send(retry?: Turn) {
    if (!expanded || !ready || request.current) return;
    const text = (retry ? retry.text : draft).trim();
    if (!text) return;
    const turn: Turn = {id: retry?.id || newId(), text, status: 'pending'};
    const controller = new AbortController();
    request.current = controller;
    setNotice(''); Keyboard.dismiss(); stopSpeech();
    if (!retry) setDraft('');
    setTurns(items => retry ? items.map(item => item.id === turn.id ? turn : item) : [...items, turn]);
    try {
      const response = await deviceRequest<{text: string; conversationId: string; messageId: string}>('companion/chat', {
        shareId: room.shareId, conversationId: room.id, messageId: turn.id, careId: room.care?.id,
        exercise: room.exercise, question: room.question, text,
      }, 125000, controller.signal);
      if (!active.current) return;
      if (response.conversationId !== room.id || response.messageId !== turn.id || !response.text) throw new Error('本轮回复未完成，请重新发送。');
      setTurns(items => items.map(item => item.id === turn.id ? {...item, status: 'done', reply: response.text} : item));
      if (reading.current) void speak(response.text).catch(error => { if (active.current) setNotice(error.message); });
    } catch (error) {
      if (active.current) setTurns(items => items.map(item => item.id === turn.id ? {...item, status: 'failed',
        error: error instanceof Error ? error.message : '暂时无法回复，请重新发送。'} : item));
    } finally { if (request.current === controller) request.current = null; }
  }
  if (!expanded) return null;
  const last = turns.at(-1);
  const family = room.family || '家人';
  return <Modal onRequestClose={onClose} statusBarTranslucent navigationBarTranslucent>
    <SafeAreaView style={styles.page}>
      <View style={styles.header}>
        <Text accessibilityRole="header" style={styles.heading}>家人陪伴 · {family}风格</Text>
        {sharingControl}
        <ActionButton label="收起对话" onPress={onClose} />
      </View>
      <Text style={styles.disclosure}>本机 AI 按家人画像回复。收起后可以继续书写。</Text>
      <ScrollView ref={scroll} style={styles.feed} contentContainerStyle={styles.content}
        keyboardShouldPersistTaps="handled" onContentSizeChange={() => scroll.current?.scrollToEnd({animated: false})}>
        {room.care && <View style={styles.theirs}><Text style={styles.author}>{family}风格</Text>
          <Text selectable style={styles.body}>{room.care.text}</Text></View>}
        {turns.map(turn => <View key={turn.id}>
          <View style={styles.mine}><Text style={styles.author}>我</Text><Text selectable style={styles.body}>{turn.text}</Text></View>
          <View style={styles.theirs}><Text style={styles.author}>{family}风格</Text>
            <Text accessibilityLiveRegion="polite" selectable style={styles.body}>
              {turn.status === 'pending' ? '正在回复…' : turn.status === 'failed' ? turn.error : turn.reply}
            </Text>
            {turn.status === 'failed' && <ActionButton label="重新发送" disabled={!ready} onPress={() => { void send(turn); }} />}
          </View></View>)}
        {!!notice && <Text accessibilityLiveRegion="polite" style={styles.disclosure}>{notice}</Text>}
      </ScrollView>
      <View style={styles.compose}>
        {!ready && <View style={styles.row}><Text accessibilityLiveRegion="polite" style={styles.disclosure}>
          {openError || '正在连接家人对话…'}</Text>{!!openError && <ActionButton label="重试连接" onPress={onRetry} />}</View>}
        <View style={styles.row}>
          <TextInput accessibilityLabel="和家人聊聊" placeholder="说说你现在想聊的事" placeholderTextColor="#726958"
            multiline maxLength={2000} style={styles.input} value={draft} onChangeText={setDraft} />
          <ActionButton label="发送" primary disabled={!ready || !draft.trim() || last?.status === 'pending' || last?.status === 'failed'}
            onPress={() => { void send(); }} />
        </View>
      </View>
    </SafeAreaView>
  </Modal>;
}

const styles = StyleSheet.create({
  page: {flex: 1, backgroundColor: '#fcfaf4'},
  header: {flexDirection: 'row', flexWrap: 'wrap', alignItems: 'center', gap: 6, paddingHorizontal: 14, paddingVertical: 5},
  heading: {fontSize: 20, fontWeight: '700', color: '#453d2e', marginRight: 'auto'},
  disclosure: {fontSize: 13, color: '#695e4b', marginHorizontal: 14, paddingVertical: 5, flexShrink: 1},
  feed: {flex: 1}, content: {paddingHorizontal: 14, paddingVertical: 10, gap: 8},
  theirs: {alignSelf: 'flex-start', maxWidth: '88%', backgroundColor: '#f2ebd8', padding: 12, marginVertical: 4, borderRadius: 10},
  mine: {alignSelf: 'flex-end', maxWidth: '88%', backgroundColor: '#e3eddf', padding: 12, marginVertical: 4, borderRadius: 10},
  author: {fontSize: 13, fontWeight: '600', color: '#65593f', marginBottom: 4},
  body: {fontSize: 17, lineHeight: 25, color: '#352f24'},
  compose: {paddingHorizontal: 12, paddingVertical: 8, backgroundColor: '#fff', borderTopWidth: StyleSheet.hairlineWidth, borderColor: '#d7cdb8'},
  row: {flexDirection: 'row', alignItems: 'center', gap: 7},
  input: {flex: 1, minHeight: 46, maxHeight: 100, borderWidth: 1, borderColor: '#bfb498', borderRadius: 8, color: '#352f24', paddingHorizontal: 10},
});
