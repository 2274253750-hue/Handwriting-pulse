import {useCallback, useEffect, useRef, useState, type ReactNode} from 'react';
import {Alert, AppState, Modal, ScrollView, StyleSheet, Text, View} from 'react-native';
import {SafeAreaView} from 'react-native-safe-area-context';
import {GestureHandlerRootView} from 'react-native-gesture-handler';
import {newId} from '../classroom/device';
import {ActionButton} from '../ui/Controls';
import {AssessmentWork} from './AssessmentWork';
import {startAttempt, type Attempt, type Inbox, type Mode, type Task} from './model';
import {hasQueuedTask, inboxRequest, onQueueChange, queueRows, retryHeld, reviewReason, syncPending, type QueueRow} from './outbox';

type Props = {visible: boolean; onClose: () => void; sharingControl?: ReactNode};
export const messageOf = (error: unknown) => error instanceof Error ? error.message : '暂时未能完成，请重试。';

export function AssessmentHub({visible, onClose, sharingControl}: Props) {
  const [inbox, setInbox] = useState<Inbox | null>(null);
  const [rows, setRows] = useState<QueueRow[]>([]);
  const [attempt, setAttempt] = useState<Attempt | null>(null);
  const [studentName, setStudentName] = useState('');
  const [note, setNote] = useState('');
  const [working, setWorking] = useState(false);
  const [mode, setMode] = useState<Mode>('assisted');
  const generation = useRef(0);
  const active = useRef(false);
  const sealing = useRef(false);
  const refreshRows = useCallback(() => {
    if (active.current) void queueRows().then(value => { if (active.current) setRows(value); })
      .catch(error => { if (active.current) setNote(messageOf(error)); });
  }, []);
  useEffect(() => {
    const transfer = () => {
      if (AppState.currentState === 'active') void syncPending().catch(() => {});
    };
    transfer();
    const interval = setInterval(transfer, 30000);
    const subscription = AppState.addEventListener('change', state => { if (state === 'active') transfer(); });
    const unwatch = onQueueChange(refreshRows);
    return () => { clearInterval(interval); subscription.remove(); unwatch(); };
  }, [refreshRows]);
  const refreshInbox = useCallback(async () => {
    const request = ++generation.current;
    setWorking(true); setInbox(null);
    try {
      const found = await inboxRequest();
      if (generation.current === request) { setInbox(found); setNote(found.student ? '' : '请老师先在教师端把这台平板绑定到你的学生代号。'); }
    } catch (error) {
      if (generation.current === request) setNote(messageOf(error));
    } finally { if (generation.current === request) setWorking(false); }
  }, []);
  useEffect(() => {
    active.current = visible;
    if (visible) { refreshRows(); void refreshInbox(); }
    return () => { active.current = false; ++generation.current; };
  }, [visible, refreshInbox, refreshRows]);
  async function begin(task: Task | null) {
    if (working || !inbox?.student) return;
    const request = ++generation.current;
    setWorking(true);
    try {
      if (task && await hasQueuedTask(inbox.siteId, inbox.student.id, task.id)) {
        if (generation.current === request) setNote('本机已有这项任务的提交，请查看下方同步状态。');
        return;
      }
      const confirmed = await inboxRequest();
      if (generation.current !== request) return;
      setInbox(confirmed);
      if (confirmed.siteId !== inbox.siteId || confirmed.student?.id !== inbox.student.id) {
        setNote('学生或教师电脑绑定已变更，请按当前列表重新选择。'); return;
      }
      const latest = task ? confirmed.tasks.find(t => t.id === task.id) : null;
      if (task && !latest) { setNote('这项任务已经撤下，请刷新列表。'); return; }
      const next = startAttempt(confirmed, latest ?? null, newId(), mode, Date.now());
      setStudentName(confirmed.student.name); setAttempt(next); setNote('');
    } catch (error) { if (generation.current === request) setNote(messageOf(error)); }
    finally { if (generation.current === request) setWorking(false); }
  }
  async function synchronize(reviewId?: string) {
    if (working) return;
    setWorking(true);
    try {
      if (reviewId) await retryHeld(reviewId);
      const result = await syncPending();
      if (active.current) setNote(result || '同步完成。');
    } catch (error) { if (active.current) setNote(messageOf(error)); }
    finally { if (active.current) { setWorking(false); refreshRows(); } }
  }
  function leave() {
    if (sealing.current) return;
    if (!attempt) { onClose(); return; }
    Alert.alert('退出本题？', '这次尚未提交，退出会放弃当前评测草稿。', [
      {text: '继续作答', style: 'cancel'}, {text: '放弃本题', style: 'destructive', onPress: () => setAttempt(null)},
    ]);
  }
  if (!visible) return null;
  return <Modal onRequestClose={leave} statusBarTranslucent navigationBarTranslucent>
    <GestureHandlerRootView style={s.page}><SafeAreaView style={s.page}>
      {attempt ? <AssessmentWork key={attempt.attemptId} initial={attempt} studentName={studentName} onBack={leave} onBusy={value => { sealing.current = value; }}
        onSaved={() => { setAttempt(null); setInbox(value => value ? {...value, tasks: value.tasks.filter(t => t.id !== attempt.taskId)} : value);
          setNote('本题已存入平板，正在同步到教师端。'); refreshRows(); void syncPending()
          .then(result => { if (active.current) setNote(result || '本题已提交，收件状态见下方记录。'); })
          .catch(() => { if (active.current) setNote('本题已保存在本机，USB 恢复后会自动补传。'); }); }} /> : <>
        <View style={s.header}><Text accessibilityRole="header" style={s.heading}>学习评测</Text>
          <ActionButton label="返回自由白板" onPress={onClose} /></View>
        <ScrollView contentContainerStyle={s.body} keyboardShouldPersistTaps="handled">
          {sharingControl}
          <View style={s.section}><View style={s.row}><Text style={s.title}>{inbox?.student ? '学生 · ' + inbox.student.name : '学生绑定'}</Text>
            <ActionButton label={working ? '处理中…' : '刷新任务'} disabled={working} onPress={() => void refreshInbox()} /></View>
            {note ? <Text accessibilityLiveRegion="polite" style={s.note}>{note}</Text> : null}</View>
          <View style={s.section}><Text style={s.title}>老师布置的任务</Text>
            {inbox?.student && !inbox.tasks.length && <Text style={s.muted}>暂时没有已发布的任务。</Text>}
            {inbox?.tasks.map(task => <View key={task.id} style={s.task}>
              <Text style={s.title}>{task.phase} · {task.mode === 'independent' ? '独立作答' : '可用帮助'}</Text>
              <Text style={s.text}>{task.question}</Text>
              {!!task.criteria && <Text style={s.muted}>{task.criteria}</Text>}
              <ActionButton label="领取并开始" primary disabled={working || !inbox.student} onPress={() => void begin(task)} /></View>)}
          </View>
          <View style={s.section}><Text style={s.title}>自选题目</Text>
            <Text style={s.muted}>输入题目或选择题图，在本题专用草稿纸上作答。</Text>
            <View style={s.row}><ActionButton label="可用帮助" selected={mode === 'assisted'} onPress={() => setMode('assisted')} />
              <ActionButton label="独立作答" selected={mode === 'independent'} onPress={() => setMode('independent')} />
              <ActionButton label="开始自选题" primary disabled={working || !inbox?.student} onPress={() => void begin(null)} /></View>
          </View>
          <View style={s.section}><View style={s.row}><Text style={s.title}>本机提交记录</Text>
            <ActionButton label="立即同步" disabled={working} onPress={() => void synchronize()} /></View>
            {!rows.length && <Text style={s.muted}>还没有已提交的作答。</Text>}
            {rows.map(row => <View key={row.id} style={s.row}><Text selectable style={s.text}>{row.id} · {
              row.state === 'received' ? '教师已收件' : row.state === 'review' ? '待核对' : '待同步'}</Text>
              {row.state === 'review' && <><Text style={s.muted}>{reviewReason(row.id)}</Text>
                <ActionButton label="重新同步" disabled={working} onPress={() => void synchronize(row.id)} /></>}</View>)}
          </View>
        </ScrollView></>}
    </SafeAreaView></GestureHandlerRootView>
  </Modal>;
}

const s = StyleSheet.create({
  page: {flex: 1, backgroundColor: '#f2f5ef'}, header: {paddingHorizontal: 18, paddingVertical: 6, flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between'},
  heading: {fontSize: 22, color: '#20392b', fontWeight: '700'}, body: {padding: 16, gap: 12},
  section: {padding: 15, borderRadius: 10, gap: 8, backgroundColor: '#fff'},
  task: {paddingVertical: 8, borderTopWidth: StyleSheet.hairlineWidth, borderColor: '#d3dfd5', gap: 6},
  title: {fontSize: 17, fontWeight: '700', color: '#294835'}, row: {flexDirection: 'row', alignItems: 'center', flexWrap: 'wrap', gap: 8},
  text: {fontSize: 16, color: '#253d2d'}, muted: {color: '#52665c'}, note: {color: '#744a29', fontSize: 15},
});
