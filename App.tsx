import { useCallback, useMemo, useRef, useState } from 'react';
import { Image, Pressable, StatusBar, StyleSheet, Text, View, useWindowDimensions, type LayoutChangeEvent, type LayoutRectangle } from 'react-native';
import { useSharedValue } from 'react-native-reanimated';
import { GestureHandlerRootView } from 'react-native-gesture-handler';
import { SafeAreaProvider, SafeAreaView } from 'react-native-safe-area-context';
import { InkCanvas, type Diagnostics, type InkCanvasHandle, type InkTool } from './src/capture';
import { copyToFolder, ExportError, saveSnapshot } from './src/export';
import { useHints } from './src/hints';
import { DEFAULT_THRESHOLDS, type StallEvent } from './src/stalls';
import { ActionButton } from './src/ui/Controls';
import { BoardButton, BoardIcon, BoardPanel, BrushOptions, MenuAction, PEN_COLORS, PEN_WIDTHS, ToolDock } from './src/ui/BoardTools';
import { DiagnosticsPanel } from './src/ui/DiagnosticsPanel';
import { ExportDialog, type ExportResult } from './src/ui/ExportDialog';
import { FamilyChat } from './src/ui/FamilyChat';
import { HintCard } from './src/ui/HintCard';
import { PauseTimer, type PauseTimerHandle } from './src/ui/PauseTimer';
import { HistoryView } from './src/ui/HistoryView';
import { QuestionEditor } from './src/ui/QuestionEditor';
import { TeacherChat, type AskEntry } from './src/ui/TeacherChat';
import { useCompanion } from './src/classroom/useCompanion';
import { useLiveClassroom } from './src/classroom/useLiveClassroom';
import type { QuestionImage } from './src/classroom/device';
import type { InkCursor } from './src/capture/liveInk';
import { AssessmentHub } from './src/assessment/AssessmentHub';

export default function App() {
  return (
    <GestureHandlerRootView style={styles.sheet}>
      <SafeAreaProvider><Workspace /></SafeAreaProvider>
    </GestureHandlerRootView>
  );
}

function Workspace() {
  const { width, height } = useWindowDimensions();
  const canvas = useRef<InkCanvasHandle>(null);
  const pauseTimer = useRef<PauseTimerHandle>(null);
  const timerBounds = useSharedValue<LayoutRectangle | null>(null);
  const measureTimer = useCallback((event: LayoutChangeEvent) => {
    const {x, y, width, height} = event.nativeEvent.layout;
    timerBounds.value = {x, y, width, height};
  }, [timerBounds]);
  const fileOperation = useRef(false);
  const [saving, setSaving] = useState(false);
  const [copying, setCopying] = useState(false);
  const [result, setResult] = useState<ExportResult | null>(null);
  const [diagnostics, setDiagnostics] = useState<Diagnostics>({
    rate: 0, delta: null, pauseMs: 0, rewritten: false, speedRatio: null, cooldownMs: 0, lastStall: null,
  });
  const [thresholds, setThresholds] = useState(DEFAULT_THRESHOLDS);
  const [tool, setTool] = useState<InkTool>('pen');
  const [penColor, setPenColor] = useState<string>(PEN_COLORS[0].value);
  const [penWidth, setPenWidth] = useState<number>(PEN_WIDTHS[0].value);
  const [history, setHistory] = useState({canUndo: false, canRedo: false});
  const updateHistory = useCallback((canUndo: boolean, canRedo: boolean) => {
    setHistory(prev => prev.canUndo === canUndo && prev.canRedo === canRedo ? prev : {canUndo, canRedo});
  }, []);
  const [focused, setFocused] = useState(false);
  const [question, setQuestion] = useState('');
  const [questionPhoto, setQuestionPhoto] = useState<QuestionImage | null>(null);
  const questionThumbnail = useMemo(() => questionPhoto ? {uri: 'data:image/jpeg;base64,' + questionPhoto.image} : undefined, [questionPhoto]);
  const [exercise, setExercise] = useState(0);
  const [chat, setChat] = useState<AskEntry | null>(null);
  const [assessmentOpen, setAssessmentOpen] = useState(false);
  const started = useRef(false);
  const latestDiagnostics = useRef(diagnostics);
  const showLiveReadouts = useRef(false);
  const recentStall = useRef(0);
  const capture = useCallback(async () => (await canvas.current?.draftImage()) ?? null, []);
  const changedDraft = useCallback(async (cursor: InkCursor | null) => (await canvas.current?.changedDraft(cursor)) ?? null, []);
  const readInk = useCallback(async (cursor: InkCursor | null) => (await canvas.current?.liveBatch(cursor)) ?? null, []);
  const recordDiagnostics = useCallback((data: Diagnostics, lastTouch: number) => {
    const first = !started.current;
    started.current = true;
    latestDiagnostics.current = data;
    pauseTimer.current?.update(data.pauseMs, lastTouch);
    if (first || showLiveReadouts.current) setDiagnostics(data);
  }, []);
  const [view, setView] = useState<'question' | 'history' | 'more' | 'brush' | 'diagnostics' | null>(null);
  const [events, setEvents] = useState<StallEvent[]>([]);
  const { sessionId, current, advance, dismiss, trigger } = useHints(question, questionPhoto?.image);
  const classroom = useLiveClassroom(sessionId, question, readInk, questionPhoto?.image);
  const companion = useCompanion(sessionId, classroom.cameraPhase === 'on' ? classroom.shareId : null,
    {question, exercise, diagnostics, started: started.current,
    lastStallAt: recentStall.current, onCanvas: !assessmentOpen && !chat && !view && !result, changedDraft});
  showLiveReadouts.current = view === 'diagnostics' || companion.phase === 'on';
  const cameraBusy = classroom.cameraPhase === 'starting' || classroom.cameraPhase === 'pausing';
  const cameraLabel = { off: '开启摄像头', starting: '正在开启摄像头…', on: '暂停摄像头', pausing: '正在暂停摄像头…' };
  const sharingControl = classroom.phase !== 'off' ? <View style={styles.sharing}>
    <BoardButton icon="join" label={classroom.phase === 'on' ? '退出课堂' : '取消进入课堂'}
      text={classroom.phase === 'on' ? '共享中 · 退出' : '连接中 · 取消'} selected
      onPress={() => classroom.stop('已退出课堂。')} />
    {classroom.phase === 'on' && classroom.canUseCamera && <BoardButton icon={classroom.cameraPhase === 'on' ? 'camera' : 'cameraOff'}
      label={cameraLabel[classroom.cameraPhase]} text={cameraLabel[classroom.cameraPhase]}
      disabled={cameraBusy} selected={classroom.cameraPhase === 'on'} onPress={() => {
        if (classroom.cameraPhase === 'on') { void classroom.pauseCamera(); }
        else { void classroom.resumeCamera(); }
      }} />}
  </View> : undefined;
  const notice = classroom.notice || companion.notice;
  const ask = (hint = '') => { companion.dismiss(); dismiss(); setChat({hint}); };
  function openAssessment() {
    setView(null); dismiss(); companion.dismiss();
    if (companion.phase !== 'off') companion.stop();
    setAssessmentOpen(true);
  }
  const brush = {color: penColor, width: penWidth,
    onColor: (value: string) => { setPenColor(value); setTool('pen'); },
    onWidth: (value: number) => { setPenWidth(value); setTool('pen'); }};
  const tablet = width >= 680;
  const onStall = useCallback((event: StallEvent, image: string | null) => {
    recentStall.current = Date.now();
    setEvents(previous => [...previous, event]);
    trigger(event, image);
  }, [trigger]);

  async function exportInk() {
    if (fileOperation.current || !canvas.current) return;
    fileOperation.current = true;
    setSaving(true);
    try {
      const { strokes, stallEvents } = await canvas.current.snapshot();
      const receipt = await saveSnapshot(strokes, stallEvents);
      setResult({ kind: 'saved', receipt });
    } catch (error) {
      setResult({ kind: 'error', message: error instanceof ExportError ? error.message : '无法保存笔迹，请检查设备剩余空间后重试。' });
    } finally {
      fileOperation.current = false;
      setSaving(false);
    }
  }

  async function saveCopy() {
    if (result?.kind !== 'saved' || fileOperation.current) return;
    fileOperation.current = true;
    setCopying(true);
    const saved = { ...result, copyError: undefined };
    try {
      const uri = await copyToFolder(saved.receipt);
      setResult(uri ? { ...saved, copyUri: uri } : saved);
    } catch (error) {
      const reason = error instanceof ExportError ? error.message : '请检查所选文件夹的写入权限和剩余空间。';
      setResult({ ...saved, copyError: '另存失败。' + reason + '原件已保存在应用文档目录中。' });
    } finally {
      fileOperation.current = false;
      setCopying(false);
    }
  }

  return (
    <SafeAreaView style={styles.sheet}>
      <StatusBar hidden />
      {(!focused || sharingControl) && <View style={[styles.topbar, !tablet && styles.narrowHeader]}>
        {!focused && <View style={styles.brand}>
          <View style={styles.brandMark}><BoardIcon name="pen" color="#effad6" size={23} /></View>
          {(tablet || !sharingControl) && <Text accessibilityRole="header" numberOfLines={1} style={styles.title}>笔迹脉搏</Text>}
        </View>}
        <View style={styles.topActions}>
          {!focused && <BoardButton icon="history" label="学习评测" text={tablet ? '学习评测' : undefined} onPress={openAssessment} />}
          {!focused && <BoardButton icon="question" label={question || questionPhoto ? '查看题干' : '题干'}
            text={tablet ? '题干' : undefined} onPress={() => setView('question')} />}
          {!focused && <BoardButton icon="chat" label="问问老师" text={tablet ? '问问老师' : undefined} onPress={() => ask()} />}
          {sharingControl || <BoardButton icon="join" label="进入课堂" text="进入课堂" primary
            onPress={() => { void classroom.join(() => pauseTimer.current?.startClassroom()); }} />}
          {(!focused || companion.phase !== 'off') && <BoardButton icon={companion.phase === 'on' ? 'family' : 'more'}
            label="更多工具" text={companion.phase === 'on' ? '陪伴中' : undefined} selected={companion.phase === 'on'}
            onPress={() => setView('more')} />}
        </View>
      </View>}
      {(!!question || !!questionPhoto) && !focused && <Pressable style={styles.questionStrip} accessibilityRole="button"
        accessibilityLabel={questionPhoto ? '查看图文题干' : '编辑当前题干'} onPress={() => setView('question')}>
        <Text style={styles.questionTitle}>题干</Text>
        {questionThumbnail && <Image source={questionThumbnail} resizeMode="contain" style={styles.questionThumbnail} />}
        <Text numberOfLines={2} style={styles.questionText}>{question || '查看题目图片'}</Text>
      </Pressable>}
      {!!notice && <View style={styles.notice}><Text accessibilityLiveRegion="polite" style={styles.noticeText}>{notice}</Text>
        <ActionButton label="知道了" onPress={classroom.notice ? classroom.clearNotice : companion.clearNotice} /></View>}
      <View style={[styles.paper, tablet && !focused && styles.framedPaper]}>
        <View style={styles.writingArea}>
          <InkCanvas ref={canvas} tool={tool} penColor={penColor} penWidth={penWidth} onHistoryChange={updateHistory}
            excludedStartBounds={timerBounds} thresholds={thresholds} onStall={onStall} onDiagnostics={recordDiagnostics} />
          <PauseTimer ref={pauseTimer} classroomActive={classroom.phase !== 'off'} onLayout={measureTimer} />
        </View>
        {!started.current && !history.canUndo && !focused && <View pointerEvents="none" style={styles.emptyPaper}>
          <BoardIcon name="pen" size={25} color="#a4b4a6" />
          <Text style={styles.emptyText}>在这里写下第一笔</Text>
        </View>}
        {companion.care ? <View pointerEvents="box-none" style={styles.hintSpace}><View style={styles.care}>
          <Text style={styles.title}>AI 家人关心 · {companion.care.family}风格</Text>
          <Text accessibilityLiveRegion="polite" style={styles.careText}>{companion.care.text}</Text>
          <View style={styles.tools}><ActionButton label="聊一会儿" primary onPress={() => companion.openChat(companion.care || undefined)} />
            <ActionButton label="我还好" onPress={() => companion.feedback('okay')} />
            <ActionButton label="继续做题" onPress={() => companion.feedback('continue')} />
            <ActionButton label="问问老师" onPress={() => ask()} /></View>
        </View></View> : current && <View pointerEvents="box-none" style={[styles.hintSpace, { maxHeight: height < 400 ? '94%' : '68%' }]}>
          <HintCard current={current} advance={advance} dismiss={dismiss} ask={ask} />
        </View>}
      </View>
      <ToolDock {...brush} {...history} tool={tool} onTool={setTool} wide={width >= 760} focused={focused}
        onFocus={() => setFocused(value => !value)} onSettings={() => setView('brush')}
        undo={() => { void canvas.current?.undo(); }} redo={() => { void canvas.current?.redo(); }} />
      {view === 'more' && <BoardPanel title="更多工具" onClose={() => setView(null)} sharingControl={sharingControl}>
        <MenuAction icon="question" label="学习评测" onPress={openAssessment} />
        <MenuAction icon="history" label="书写历史" onPress={() => setView('history')} />
        <MenuAction icon="export" label={saving ? '正在导出…' : '导出笔迹'} disabled={saving}
          onPress={() => { setView(null); void exportInk(); }} />
        <MenuAction icon="diagnostics" label="采样诊断与调参"
          onPress={() => { setDiagnostics(latestDiagnostics.current); setView('diagnostics'); }} />
        {classroom.cameraPhase === 'on' && <View style={styles.familyActions}>
          <MenuAction icon="family" label={companion.phase === 'off' ? '开启家人陪伴' : companion.phase === 'on' ? '停止陪伴' : '取消开启陪伴'}
            onPress={() => {setView(null); if (companion.phase === 'off') companion.confirmStart(); else companion.stop();}} />
          {companion.phase === 'on' && <MenuAction icon="speaker" label={companion.readAloud ? '关心朗读：开' : '关心朗读：关'} onPress={companion.toggleRead} />}
          {companion.phase === 'on' && <MenuAction icon="chat" label="聊一会儿" onPress={() => {
            setView(null); companion.openChat(companion.care || undefined);
          }} />}
        </View>}
      </BoardPanel>}
      {view === 'brush' && <BoardPanel title="画笔设置" onClose={() => setView(null)} sharingControl={sharingControl}>
        <BrushOptions {...brush} stacked />
      </BoardPanel>}
      {view === 'diagnostics' && <DiagnosticsPanel data={diagnostics} thresholds={thresholds} onChange={setThresholds}
        sharingControl={sharingControl} onClose={() => setView(null)} />}
      <TeacherChat entry={chat} onClose={() => setChat(null)} sessionId={sessionId} question={question} questionImage={questionPhoto?.image}
        exercise={exercise} capture={capture} sharingControl={sharingControl} />
      {companion.room && classroom.cameraPhase === 'on' && companion.room.exercise === exercise && <FamilyChat key={companion.room.id}
        room={companion.room} expanded={companion.expanded} ready={companion.ready} openError={companion.openError}
        onRetry={() => companion.openChat()} readAloud={companion.readAloud} sharingControl={sharingControl} onClose={companion.closeChat} />}
      {view === 'question' && <QuestionEditor question={question} photo={questionPhoto} sharingControl={sharingControl} onClose={() => setView(null)}
        onSave={(value, photo) => {
          if (value !== question || photo !== questionPhoto) { dismiss(); companion.dismiss(); setExercise(n => n + 1); recentStall.current = 0; }
          setQuestion(value); setQuestionPhoto(photo); setView(null);
        }} />}
      {view === 'history' && <HistoryView events={events} sharingControl={sharingControl} onClose={() => setView(null)} />}
      {result && (
        <ExportDialog result={result} copying={copying} onCopy={saveCopy} sharingControl={sharingControl}
          onClose={() => { if (!fileOperation.current) setResult(null); }}
        />
      )}
      <AssessmentHub visible={assessmentOpen} onClose={() => setAssessmentOpen(false)} sharingControl={sharingControl} />
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  sheet: { flex: 1, backgroundColor: '#f1f3ec' },
  topbar: { flexDirection: 'row', flexWrap: 'wrap', alignItems: 'center', paddingHorizontal: 16, paddingVertical: 6,
    minHeight: 58, gap: 4, backgroundColor: '#fcfdf9', borderBottomWidth: 1, borderColor: '#dce2d7' },
  narrowHeader: {paddingHorizontal: 5, paddingVertical: 3, minHeight: 52},
  brand: {flexDirection: 'row', alignItems: 'center', gap: 10, paddingHorizontal: 4, marginRight: 'auto'},
  brandMark: {width: 36, height: 36, borderRadius: 11, borderBottomLeftRadius: 3, backgroundColor: '#194736',
    alignItems: 'center', justifyContent: 'center'},
  title: { color: '#20372c', fontWeight: '700', fontSize: 18, flexShrink: 1 },
  topActions: { flexDirection: 'row', alignItems: 'center', justifyContent: 'flex-end', gap: 3, flexWrap: 'wrap', flexShrink: 1, marginLeft: 'auto' },
  sharing: {flexDirection: 'row', alignItems: 'center', flexWrap: 'wrap', gap: 3, flexShrink: 1},
  questionStrip: { flexDirection: 'row', alignItems: 'center', gap: 12, paddingVertical: 6, paddingHorizontal: 16,
    borderBottomWidth: StyleSheet.hairlineWidth, borderColor: '#dce2d7', backgroundColor: '#fcfdf9' },
  questionTitle: {color: '#45674e', fontWeight: '700', fontSize: 13}, questionText: {color: '#35483c', flex: 1, fontSize: 14},
  questionThumbnail: {width: 42, height: 31, borderRadius: 3, backgroundColor: '#fff'},
  paper: { flex: 1, overflow: 'hidden', backgroundColor: '#fff' },
  writingArea: {flex: 1},
  framedPaper: {marginHorizontal: 12, marginVertical: 8, borderRadius: 10, borderWidth: 1, borderColor: '#dce2d8'},
  emptyPaper: {position: 'absolute', top: 0, right: 0, bottom: 0, left: 0, alignItems: 'center', justifyContent: 'center', gap: 9},
  emptyText: {fontSize: 15, color: '#687a6a'},
  hintSpace: { position: 'absolute', bottom: 8, left: 8, right: 8, alignItems: 'center' },
  familyActions: {marginTop: 6, borderTopWidth: 1, borderColor: '#dce2d8', paddingTop: 7},
  tools: { flexDirection: 'row', flexWrap: 'wrap', gap: 3 },
  notice: {flexDirection: 'row', alignItems: 'center', paddingHorizontal: 12, backgroundColor: '#fff4dc'},
  noticeText: {flex: 1, color: '#674d23'},
  care: {width: '100%', maxWidth: 540, alignSelf: 'center', padding: 12, gap: 6, borderRadius: 9, backgroundColor: '#fcf4e2', borderWidth: 1, borderColor: '#d9c89d'},
  careText: {color: '#443c2b', fontSize: 16, lineHeight: 24},
});
