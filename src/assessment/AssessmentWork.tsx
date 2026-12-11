import {useCallback, useEffect, useRef, useState} from 'react';
import {AppState, Image, Modal, Pressable, ScrollView, StyleSheet, Switch, Text, TextInput, View, useWindowDimensions} from 'react-native';
import {SafeAreaView} from 'react-native-safe-area-context';
import {InkCanvas, type InkCanvasHandle, type InkTool} from '../capture';
import type {QuestionImage} from '../classroom/device';
import {useHints} from '../hints';
import {DEFAULT_THRESHOLDS, type StallEvent} from '../stalls';
import {BoardPanel, BrushOptions, PEN_COLORS, PEN_WIDTHS, ToolDock} from '../ui/BoardTools';
import {ActionButton} from '../ui/Controls';
import {HintCard} from '../ui/HintCard';
import {QuestionEditor} from '../ui/QuestionEditor';
import {TeacherChat, type AskEntry, type ChatEvidence} from '../ui/TeacherChat';
import {EvidenceLog, type Attempt, type Submission} from './model';
import {saveFrozen} from './outbox';

type Props = {initial: Attempt; studentName: string; onBack: () => void; onSaved: () => void; onBusy: (busy: boolean) => void};
type Panel = 'question' | 'brush' | 'action' | 'submit' | null;
const noop = () => {};

export function AssessmentWork({initial, studentName, onBack, onSaved, onBusy}: Props) {
  const {width} = useWindowDimensions();
  const [question, setQuestion] = useState(initial.question);
  const [photo, setPhoto] = useState<QuestionImage | null>(null);
  const [panel, setPanel] = useState<Panel>(initial.question ? null : 'question');
  const [tool, setTool] = useState<InkTool>('pen');
  const [color, setColor] = useState<string>(PEN_COLORS[0].value);
  const [penWidth, setPenWidth] = useState<number>(PEN_WIDTHS[0].value);
  const [history, setHistory] = useState({canUndo: false, canRedo: false});
  const [focused, setFocused] = useState(false);
  const [chat, setChat] = useState<AskEntry | null>(null);
  const [action, setAction] = useState('');
  const [method, setMethod] = useState('');
  const [reflection, setReflection] = useState('');
  const [helpComplete, setHelpComplete] = useState(false);
  const [busy, setBusy] = useState(false);
  const lock = useRef(false);
  const [note, setNote] = useState('');
  const [active, setActive] = useState(AppState.currentState === 'active');
  const [evidence] = useState(() => new EvidenceLog());
  const canvas = useRef<InkCanvasHandle>(null);
  const independent = initial.mode === 'independent';
  const {sessionId, current, advance, dismiss, trigger} = useHints(question, photo?.image);
  const [prepared, setPrepared] = useState<{key: string; before: string | null} | null>(null);
  const capture = useCallback(async () => {
    if (!canvas.current) throw new Error('本题画布尚未就绪，请稍后重试。');
    return canvas.current.assessmentImage();
  }, []);
  const compact = useCallback(async () => {
    if (!canvas.current) throw new Error('本题画布尚未就绪。');
    return canvas.current.assessmentImage(true);
  }, []);
  const updateHistory = useCallback((canUndo: boolean, canRedo: boolean) => setHistory({canUndo, canRedo}), []);
  const brush = {color, width: penWidth, onColor: (value: string) => { setColor(value); setTool('pen'); },
    onWidth: (value: number) => { setPenWidth(value); setTool('pen'); }};
  useEffect(() => {
    const listener = AppState.addEventListener('change', state => setActive(state === 'active'));
    return () => listener.remove();
  }, []);
  const onStall = useCallback((event: StallEvent, image: string | null) => {
    if (!independent && !lock.current) trigger(event, image);
  }, [independent, trigger]);
  const hintKey = !independent && !panel && !chat && active && current && current.source !== 'loading'
    ? current.eventId + '-' + current.level : null;
  const visibleKey = useRef(hintKey);
  visibleKey.current = hintKey;
  useEffect(() => {
    setPrepared(null);
    if (!hintKey) return;
    let valid = true;
    compact().then(before => { if (valid) setPrepared({key: hintKey, before}); }).catch(() => {
      if (valid) { dismiss(); setNote('未能保存展示前的草稿，此条提示已收起。'); }
    });
    return () => { valid = false; };
  }, [hintKey, compact, dismiss]);
  function shownHint() {
    if (!hintKey || visibleKey.current !== hintKey || prepared?.key !== hintKey || !current ||
        current.source === 'loading' || AppState.currentState !== 'active') return;
    const before = prepared.before;
    const source = current.source === 'offline' ? '本地提示' : 'AI 教师提示';
    evidence.add('hint-' + hintKey, 'hint', current.text, source + ' · 第' + current.level + '层，前台展示；附图为展示前草稿',
      () => Promise.resolve(before));
  }
  function ask(text = '') { if (!independent) { dismiss(); setChat({hint: text}); } }
  const chatEvidence = useCallback<ChatEvidence>((kind, id, text, source, before) => {
    if (!independent) evidence.add(kind + '-' + id, kind, text, source, before === undefined ? compact : () => Promise.resolve(before));
  }, [independent, evidence, compact]);
  function recordAction() {
    if (!action.trim()) return;
    evidence.add('action-' + (++actionSerial.current), 'action', action.trim(), '学生主动记录的困难、行动或检查；附图为记录时画布', compact);
    setAction(''); setPanel(null); setNote('已将这条记录加入本题。');
  }
  const actionSerial = useRef(0);
  async function submit() {
    if (lock.current) return;
    lock.current = true; onBusy(true); setBusy(true); setNote('');
    try {
      const finalImage = await capture();
      const events = await evidence.freeze();
      const packet: Submission = {...initial, question: question.trim(), questionImage: photo?.image, finalImage: finalImage ?? '',
        submittedAt: Date.now(), method: method.trim(), reflection: reflection.trim(), events, helpComplete};
      await saveFrozen(packet);
      onBusy(false); onSaved();
    } catch (error) {
      evidence.resume(); lock.current = false; onBusy(false); setBusy(false);
      setNote(error instanceof Error ? error.message : '保存失败，请检查剩余空间。');
    }
  }
  return <View style={s.page}>
    {!focused && <View style={s.header}><View style={s.row}><Text accessibilityRole="header" style={s.title}>{studentName} · {independent ? '独立作答' : '可用帮助'}</Text>
      <ActionButton label="退出本题" onPress={onBack} /></View>
      <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={s.actions}>
        <ActionButton label="编辑题干" onPress={() => setPanel('question')} />
        <ActionButton label="记录过程" onPress={() => setPanel('action')} />
        {!independent && <ActionButton label="问问老师" onPress={() => ask()} />}
        <ActionButton label="提交本题" primary onPress={() => { dismiss(); setNote(''); setPanel('submit'); }} />
      </ScrollView>
      <Pressable accessibilityRole="button" accessibilityLabel="查看或校对本题题干" style={s.strip} onPress={() => setPanel('question')}>
        {photo && <Image style={s.thumb} resizeMode="contain" source={{uri: 'data:image/jpeg;base64,' + photo.image}} />}
        <Text numberOfLines={3} style={s.question}>{question || (photo ? '查看题图' : '添加本题题干')}</Text>
      </Pressable></View>}
    {!!note && panel !== 'submit' && <Text accessibilityLiveRegion="polite" style={s.note}>{note}</Text>}
    <View style={s.paper}><InkCanvas ref={canvas} tool={tool} penColor={color} penWidth={penWidth} thresholds={DEFAULT_THRESHOLDS}
      onStall={onStall} onHistoryChange={updateHistory} onDiagnostics={noop} />
      {hintKey && current && prepared?.key === hintKey && <View key={hintKey} onLayout={shownHint} style={s.hint} pointerEvents="box-none">
        <HintCard current={current} advance={advance} dismiss={dismiss} ask={ask} /></View>}
    </View>
    <ToolDock {...brush} {...history} tool={tool} onTool={setTool} wide={width >= 760} focused={focused}
      onFocus={() => setFocused(v => !v)} onSettings={() => setPanel('brush')}
      undo={() => { void canvas.current?.undo(); }} redo={() => { void canvas.current?.redo(); }} />
    {panel === 'brush' && <BoardPanel title="画笔设置" onClose={() => setPanel(null)}><BrushOptions stacked {...brush} /></BoardPanel>}
    {panel === 'question' && <QuestionEditor question={question} photo={photo} onClose={() => setPanel(null)}
      onSave={(value, image) => { dismiss(); setQuestion(value); setPhoto(image); setPanel(null); }} />}
    {!independent && <TeacherChat entry={chat} sessionId={sessionId} question={question} questionImage={photo?.image}
      exercise={0} capture={capture} onClose={() => setChat(null)} onEvidence={chatEvidence} beforeReply={compact} />}
    {(panel === 'submit' || panel === 'action') && <Modal onRequestClose={() => { if (!busy) setPanel(null); }} statusBarTranslucent navigationBarTranslucent>
      <SafeAreaView style={s.page}><ScrollView contentContainerStyle={s.form} keyboardShouldPersistTaps="handled">
        <Text accessibilityRole="header" style={s.title}>{panel === 'action' ? '记录本题过程' : '提交本题作答'}</Text>
        {panel === 'action' ? <>
          <Text style={s.label}>遇到了什么困难，你做了什么，或者检查后发现了什么？</Text>
          <TextInput style={s.input} multiline maxLength={3000} value={action} onChangeText={setAction} accessibilityLabel="过程记录" />
          <View style={s.actions}><ActionButton label="返回作答" onPress={() => setPanel(null)} />
            <ActionButton label="保存记录" primary disabled={!action.trim()} onPress={recordAction} /></View></> : <>
          <Text style={s.label}>解题方法或答案（选填）</Text>
          <TextInput editable={!busy} style={s.input} multiline maxLength={4000} value={method} onChangeText={setMethod} accessibilityLabel="解题方法或答案" />
          <Text style={s.label}>感受或反思（选填）</Text>
          <TextInput editable={!busy} style={s.input} multiline maxLength={4000} value={reflection} onChangeText={setReflection} accessibilityLabel="感受或反思" />
          <View style={s.row}><Text style={s.label}>{independent ? '我确认独立完成，未使用其他帮助' : '我确认本题使用的帮助均已记录'}</Text>
            <Switch value={helpComplete} disabled={busy} onValueChange={setHelpComplete} accessibilityLabel="确认帮助记录完整" /></View>
          <Text style={s.muted}>未确认时会标记帮助条件未知。提交后将封存本题题干、最终草稿与过程记录，断开 USB 时保存在平板上。</Text>
          {!!note && <Text accessibilityLiveRegion="polite" style={s.note}>{note}</Text>}
          <View style={s.actions}><ActionButton label="继续作答" disabled={busy} onPress={() => setPanel(null)} />
            <ActionButton label={busy ? '正在保存…' : '确认提交'} primary disabled={busy} onPress={() => void submit()} /></View></>}
      </ScrollView></SafeAreaView></Modal>}
  </View>;
}

const s = StyleSheet.create({
  page: {flex: 1, backgroundColor: '#f4f6f0'}, header: {paddingHorizontal: 12, paddingTop: 4},
  row: {flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', gap: 6, flexWrap: 'wrap'},
  actions: {flexDirection: 'row', alignItems: 'center', gap: 6}, strip: {flexDirection: 'row', alignItems: 'center', gap: 8, paddingVertical: 4},
  thumb: {width: 50, height: 32}, question: {color: '#244333', flex: 1, fontSize: 15},
  title: {color: '#213f2f', fontSize: 19, fontWeight: '700'}, paper: {flex: 1, backgroundColor: 'white'},
  hint: {position: 'absolute', bottom: 8, left: 8, right: 8, maxHeight: '75%'},
  form: {padding: 18, gap: 12}, input: {minHeight: 80, padding: 10, textAlignVertical: 'top', borderWidth: 1,
    borderColor: '#a9bbae', borderRadius: 8, backgroundColor: 'white', color: '#223c2c'},
  label: {fontSize: 16, color: '#2b4634'}, muted: {color: '#54675b'}, note: {color: '#85512c', paddingHorizontal: 8, paddingVertical: 4},
});
