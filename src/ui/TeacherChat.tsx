import { useEffect, useRef, useState, type ComponentRef, type ReactNode } from 'react';
import { AppState, DeviceEventEmitter, Keyboard, Modal, ScrollView, StyleSheet, Switch, Text, TextInput, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { deviceRequest, newId, speak, stopSpeech } from '../classroom/device';
import { ActionButton } from './Controls';

type Teacher = {id: string; name: string};
type Turn = {id: string; text: string; image: string | null; attached: boolean; priorHint: string;
  status: 'pending' | 'failed' | 'done'; reply?: string; error?: string};
type Room = {id: string; teacher: Teacher; question: string; exercise: number; turns: Turn[]; draft: string};
export type AskEntry = {hint: string};
export type ChatEvidence = (kind: 'question' | 'reply', id: string, text: string, source: string, before?: string | null) => void;
type Props = {entry: AskEntry | null; onClose: () => void; sessionId: string; question: string; questionImage?: string; exercise: number;
  capture: () => Promise<string | null>; sharingControl?: ReactNode; onEvidence?: ChatEvidence;
  beforeReply?: () => Promise<string | null>};

export function TeacherChat({entry, onClose, sessionId, question, questionImage, exercise, capture, sharingControl, onEvidence, beforeReply}: Props) {
  const [teachers, setTeachers] = useState<Teacher[]>([]);
  const [rooms, setRooms] = useState<Room[]>([]);
  const [currentId, setCurrentId] = useState('');
  const [picker, setPicker] = useState(false);
  const [attach, setAttach] = useState(true);
  const [hint, setHint] = useState('');
  const [notice, setNotice] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [speaking, setSpeaking] = useState('');
  const scroll = useRef<ComponentRef<typeof ScrollView>>(null);
  const sending = useRef(new Set<string>());
  const shown = useRef(false);
  const [modalShown, setModalShown] = useState(false);
  const [foreground, setForeground] = useState(AppState.currentState === 'active');
  const [prepared, setPrepared] = useState<Record<string, string | null>>({});
  const preparedRef = useRef(prepared);
  preparedRef.current = prepared;
  const replies = useRef(new Map<string, ComponentRef<typeof Text>>());
  const wrapped = useRef(new Map<string, {text: string; y: number; height: number}[]>());
  const recorded = useRef(new Set<string>());
  const viewportCheck = useRef<number | null>(null);
  const room = rooms.find(r => r.id === currentId && r.exercise === exercise);
  const activeRoom = useRef<Room | undefined>(undefined);
  activeRoom.current = room;
  const screen = useRef({entry, room, onEvidence});
  screen.current = {entry, room, onEvidence};
  useEffect(() => {
    if (!beforeReply || !entry || !room || !modalShown || !foreground) return;
    let valid = true;
    for (const turn of room.turns) {
      if (turn.status !== 'done' || !turn.reply || Object.hasOwn(prepared, turn.id)) continue;
      beforeReply().then(image => {
        if (valid) setPrepared(previous => ({...previous, [turn.id]: image}));
      }).catch(() => { if (valid) setNotice('无法冻结回复展示前的草稿，请收起后重新打开对话。'); });
    }
    return () => { valid = false; };
  }, [beforeReply, entry, room, modalShown, foreground, prepared]);
  function readVisible() {
    if (!screen.current.onEvidence || viewportCheck.current !== null) return;
    viewportCheck.current = requestAnimationFrame(() => {
      viewportCheck.current = null;
      const visibleRoom = screen.current.room;
      if (!shown.current || !screen.current.entry || !visibleRoom || AppState.currentState !== 'active') return;
      scroll.current?.measureInWindow((_x, top, _w, height) => {
        if (!height) return;
        for (const turn of visibleRoom.turns) {
          if (!turn.reply || turn.status !== 'done') continue;
          replies.current.get(turn.id)?.measureInWindow((_left, y, _width, textHeight) => {
            if (!textHeight || !shown.current || !screen.current.entry || screen.current.room?.id !== visibleRoom.id ||
                AppState.currentState !== 'active') return;
            const lines = wrapped.current.get(turn.id);
            if (!lines?.length) return;
            // Record only lines actually inside the scroll viewport. A reply can arrive behind a closed dialog.
            let chunk: string[] = [], start = 0;
            function flush() {
              if (!chunk.length) return;
              screen.current.onEvidence?.('reply', turn.id + '-' + start, chunk.join(''),
                'AI 教师回复在前台可见的文字；附图为展示前草稿', preparedRef.current[turn.id]);
              chunk = [];
            }
            lines.forEach((line, index) => {
              const key = turn.id + '/' + index;
              if (y + line.y < top - 1 || y + line.y + line.height > top + height + 1 || recorded.current.has(key)) {
                flush(); return;
              }
              if (!chunk.length) start = index;
              recorded.current.add(key); chunk.push(line.text);
            });
            flush();
          });
        }
      });
    });
  }
  useEffect(() => {
    if (!entry) { shown.current = false; setModalShown(false); return; }
    setForeground(AppState.currentState === 'active');
    const subscription = AppState.addEventListener('change', state => { setForeground(state === 'active'); if (state === 'active') readVisible(); });
    return () => { subscription.remove(); if (viewportCheck.current !== null) cancelAnimationFrame(viewportCheck.current); viewportCheck.current = null; };
  }, [entry]);
  const choose = (teacher: Teacher) => {
    const r: Room = {id: newId(), teacher, question, exercise, turns: [], draft: ''};
    setRooms(previous => [...previous, r]); setCurrentId(r.id);
    setPicker(false); setNotice(''); stopSpeech();
  };
  useEffect(() => {
    if (!entry) return;
    setHint(entry.hint); setPicker(false); setNotice('');
    let live = true;
    deviceRequest<{selectedId: string; teachers: Teacher[]}>('teachers').then(data => {
      if (!live) return;
      setTeachers(data.teachers);
      const teacher = data.teachers.find(t => t.id === data.selectedId) || data.teachers[0];
      if (!activeRoom.current && teacher) choose(teacher);
      if (!teacher) setNotice('电脑还没有可用的老师，请先在教师端创建画像。');
    }).catch(error => { if (live) setNotice(error.message); });
    return () => {live = false; stopSpeech();};
  }, [entry, refresh, exercise]);
  useEffect(() => {
    const end = DeviceEventEmitter.addListener('InkSpeechStopped', (event: {reason: string}) => {
      setSpeaking('');
      if (event.reason === 'error') setNotice('朗读未完成，请检查平板的中文语音引擎。');
    });
    return () => end.remove();
  }, []);

  function changeRoom(id: string, update: (value: Room) => Room) {
    setRooms(previous => previous.map(value => value.id === id ? update(value) : value));
  }
  function changeTurn(roomId: string, turnId: string, extra: Partial<Turn>) {
    changeRoom(roomId, r => ({...r, turns: r.turns.map(t => t.id === turnId ? {...t, ...extra} : t)}));
  }
  async function ask(existing?: Turn) {
    if (!room || sending.current.has(room.id)) return;
    const fixed = room;
    const text = (existing?.text || fixed.draft).trim();
    if (!text) { setNotice('请先输入想问老师的问题。'); return; }
    sending.current.add(fixed.id);
    const turn: Turn = existing || {id: newId(), text, image: null, attached: attach, priorHint: hint, status: 'pending'};
    Keyboard.dismiss(); setNotice('');
    if (existing) changeTurn(fixed.id, turn.id, {status: 'pending', error: undefined});
    else {
      changeRoom(fixed.id, r => ({...r, draft: '', turns: [...r.turns, turn]}));
      setHint('');
    }
    try {
      let image = turn.image;
      if (turn.attached && !image) {
        image = await capture();
        if (!image) throw new Error('未能取得草稿，请返回画布后重试。');
        changeTurn(fixed.id, turn.id, {image});
      }
      onEvidence?.('question', turn.id, text, '学生点击发送的实际提问');
      const response = await deviceRequest<{text: string; teacher: string}>('chat', {
        sessionId, conversationId: fixed.id, messageId: turn.id, teacherId: fixed.teacher.id, question: fixed.question,
        text, image, questionImage, priorHint: turn.priorHint || undefined,
      }, 130_000);
      if (!response.text) throw new Error('没有收到老师回复，请重试。');
      changeTurn(fixed.id, turn.id, {reply: response.text, status: 'done', image: null});
    } catch (error) {
      changeTurn(fixed.id, turn.id, {status: 'failed', error: error instanceof Error ? error.message : '发送失败，请重新发送。'});
    } finally { sending.current.delete(fixed.id); }
  }
  function readReply(turn: Turn) {
    if (speaking === turn.id) { stopSpeech(); setSpeaking(''); return; }
    if (!turn.reply) return;
    setSpeaking(turn.id);
    void speak(turn.reply).catch(error => { setSpeaking(''); setNotice(error.message); });
  }
  if (!entry) return null;
  const last = room?.turns.at(-1);
  const locked = last?.status === 'pending' || last?.status === 'failed';
  const previous = rooms.filter(r => r.exercise === exercise && r.id !== room?.id);
  return <Modal onRequestClose={onClose} onShow={() => { shown.current = true; setModalShown(true); readVisible(); }} statusBarTranslucent navigationBarTranslucent>
    <SafeAreaView style={styles.page}>
      <View style={styles.header}>
        <Text accessibilityRole="header" style={styles.heading}>{room ? '人工智能老师 · ' + room.teacher.name : '问问老师'}</Text>
        <ActionButton label="选择老师" selected={picker} onPress={() => setPicker(value => !value)} />
        {sharingControl}
        <ActionButton label="返回画布" onPress={onClose} />
      </View>
      <Text style={styles.disclosure}>本次对话将在电脑教师端同步显示</Text>
      {picker && <ScrollView style={styles.selection} keyboardShouldPersistTaps="handled">
        <Text style={styles.title}>选一位老师开始对话</Text>
        <View style={styles.row}>{teachers.map(t => <ActionButton key={t.id} label={t.name} primary={t.id === room?.teacher.id}
          onPress={() => { if (t.id === room?.teacher.id) setPicker(false); else choose(t); }} />)}</View>
        {!!previous.length && <><Text style={styles.title}>本题的其他对话</Text>{previous.slice().reverse().map(r =>
          <ActionButton key={r.id} label={r.teacher.name + ' · ' + (r.turns[0]?.text.slice(0, 24) || '新对话')} onPress={() => {
            setCurrentId(r.id); setPicker(false); setHint(''); setNotice(''); stopSpeech();
          }} />)}</>}
      </ScrollView>}
      {!!notice && <View style={styles.row}><Text style={styles.note}>{notice}</Text>
        <ActionButton label="刷新老师列表" onPress={() => setRefresh(n => n + 1)} /></View>}
      <ScrollView ref={scroll} style={styles.messages} contentContainerStyle={styles.feed}
        onScroll={onEvidence ? readVisible : undefined} onLayout={readVisible} scrollEventThrottle={32}
        keyboardShouldPersistTaps="handled" onContentSizeChange={() => { scroll.current?.scrollToEnd({animated: false}); readVisible(); }}>
        {(!!question || !!questionImage) && <Text style={styles.context}>本题：{question}{questionImage ? '（含题图）' : ''}</Text>}
        {!!hint && <Text style={styles.context}>接着这条提示问：{hint}</Text>}
        {room?.turns.map(t => <View key={t.id}>
          <View style={styles.mine}><Text style={styles.author}>我{t.attached ? ' · 已选草稿' : ''}</Text><Text selectable style={styles.body}>{t.text}</Text></View>
          <View style={styles.theirs}><Text style={styles.author}>{room.teacher.name}</Text>
            <Text selectable style={styles.body} ref={node => { if (node) replies.current.set(t.id, node); else replies.current.delete(t.id); }}
              onTextLayout={onEvidence && t.status === 'done' && (!beforeReply || Object.hasOwn(prepared, t.id)) ? event => { wrapped.current.set(t.id, event.nativeEvent.lines); readVisible(); } : undefined}
              key={t.status + (Object.hasOwn(prepared, t.id) ? '-visible' : '')}>{t.status === 'pending' || (t.status === 'done' && beforeReply && !Object.hasOwn(prepared, t.id)) ? '正在准备回复，可以返回画布继续书写。' :
              t.status === 'failed' ? t.error : t.reply}</Text>
            {t.status === 'failed' && <ActionButton label="重新发送" onPress={() => void ask(t)} />}
            {t.status === 'done' && !onEvidence && <ActionButton label={speaking === t.id ? '停止朗读' : '朗读回复'} onPress={() => readReply(t)} />}
          </View></View>)}
      </ScrollView>
      <View style={styles.compose}><View style={styles.row}><Text style={styles.title}>附上当前草稿</Text>
        <Switch accessibilityLabel="附上当前草稿" value={attach} onValueChange={setAttach} />
      </View><View style={styles.row}>
        <TextInput value={room?.draft || ''} editable={!!room} multiline maxLength={4000}
          accessibilityLabel="向老师提问" placeholder="输入想问老师的问题" placeholderTextColor="#626f66"
          style={styles.input} onChangeText={value => { if (room) changeRoom(room.id, r => ({...r, draft: value})); }} />
        <ActionButton label="发送" primary disabled={!room?.draft.trim() || locked} onPress={() => void ask()} />
      </View></View>
    </SafeAreaView>
  </Modal>;
}

const styles = StyleSheet.create({
  page: {flex: 1, backgroundColor: '#f9fbf7'}, header: {paddingHorizontal: 12, flexDirection: 'row', flexWrap: 'wrap', alignItems: 'center', gap: 4},
  heading: {fontSize: 19, color: '#234638', fontWeight: '700', marginRight: 'auto'}, disclosure: {fontSize: 13, color: '#4a6052', paddingHorizontal: 16, paddingBottom: 6},
  selection: {maxHeight: '33%', backgroundColor: '#e9f0e4', paddingHorizontal: 14}, title: {fontSize: 14, color: '#234638', fontWeight: '600'},
  row: {flexDirection: 'row', alignItems: 'center', gap: 8, flexWrap: 'wrap'}, note: {color: '#7f4426', marginHorizontal: 12, flexShrink: 1},
  messages: {flex: 1}, feed: {padding: 12, gap: 8}, context: {color: '#4b6155', fontSize: 14},
  mine: {alignSelf: 'flex-end', backgroundColor: '#e1efdf', maxWidth: '88%', marginVertical: 4, padding: 10, borderRadius: 8},
  theirs: {alignSelf: 'flex-start', maxWidth: '92%', marginVertical: 4, padding: 10, backgroundColor: '#fff', borderRadius: 8},
  author: {fontSize: 12, color: '#4b6859', marginBottom: 3}, body: {fontSize: 16, lineHeight: 24, color: '#20392b'},
  compose: {paddingHorizontal: 12, paddingBottom: 6, borderTopWidth: StyleSheet.hairlineWidth, borderColor: '#becebf', backgroundColor: '#fff'},
  input: {flex: 1, minHeight: 44, maxHeight: 90, borderColor: '#aabdaf', borderWidth: 1, borderRadius: 7, paddingHorizontal: 10, color: '#20392b'},
});
