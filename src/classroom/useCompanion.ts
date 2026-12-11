import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert } from 'react-native';
import type { Diagnostics, InkCanvasHandle } from '../capture';
import type { InkCursor } from '../capture/liveInk';
import { deviceRequest, newId, speak, stopSpeech } from './device';

export type Care = {id: string; family: string; text: string};
type Family = {id: string; name: string; revision?: string};
export type FamilyRoom = {
  id: string; shareId: string; exercise: number; question: string; family: string; care?: Care;
};
type Input = {
  exercise: number; question: string; diagnostics: Diagnostics; started: boolean; lastStallAt: number;
  onCanvas: boolean; changedDraft: InkCanvasHandle['changedDraft'];
};
type Phase = 'off' | 'starting' | 'on';
export function useCompanion(sessionId: string, liveShareId: string | null, input: Input) {
  const [phase, setPhase] = useState<Phase>('off');
  const [readAloud, setReadAloud] = useState(false);
  const [care, setCare] = useState<Care | null>(null);
  const [notice, setNotice] = useState('');
  const [room, setRoom] = useState<FamilyRoom | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [ready, setReady] = useState(false);
  const [openError, setOpenError] = useState('');
  const currentRoom = useRef<FamilyRoom | null>(null);
  const open = useRef(false);
  const family = useRef<Family | null>(null);
  const visibilityQueue = useRef(Promise.resolve());
  const visibilityVersion = useRef(0);
  const latest = useRef(input);
  latest.current = input;
  const classroom = useRef(liveShareId);
  classroom.current = liveShareId;
  const read = useRef(false);
  const gate = useRef(0);
  const share = useRef<string | null>(null);
  const busy = useRef(false);
  const lastCare = useRef('');
  const mounted = useRef(true);
  const clearConversation = useCallback(() => {
    ++visibilityVersion.current;
    currentRoom.current = null;
    open.current = false;
    if (mounted.current) { setRoom(null); setExpanded(false); setReady(false); setOpenError(''); }
  }, []);
  const stop = useCallback((reason = '') => {
    ++gate.current;
    busy.current = false;
    const id = share.current;
    share.current = null;
    family.current = null;
    clearConversation();
    if (mounted.current) { setPhase('off'); setCare(null); setNotice(reason); }
    if (id) {
      stopSpeech();
      void deviceRequest('companion/stop', {shareId: id}, 3000).catch(() => {});
    }
  }, [clearConversation]);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; stop(); };
  }, [stop]);
  useEffect(() => {
    if (!liveShareId && (busy.current || share.current)) stop();
  }, [liveShareId, stop]);
  useEffect(() => {
    clearConversation();
    setCare(null); lastCare.current = '';
  }, [input.exercise, clearConversation]);

  async function start() {
    if (!liveShareId || classroom.current !== liveShareId || busy.current || share.current) return;
    const attempt = ++gate.current;
    busy.current = true; setPhase('starting'); setCare(null); setNotice('');
    try {
      const response = await deviceRequest<{shareId: string; family?: Family}>('companion/start', {sessionId, liveShareId});
      const {shareId} = response;
      if (attempt !== gate.current || classroom.current !== liveShareId) {
        void deviceRequest('companion/stop', {shareId}).catch(() => {});
        if (attempt === gate.current) stop();
        return;
      }
      share.current = shareId;
      family.current = response.family || null;
      if (attempt === gate.current) { setPhase('on'); busy.current = false; }
    } catch (error) {
      if (attempt === gate.current) stop(error instanceof Error && /[\u3400-\u9fff]/u.test(error.message)
        ? error.message : '无法开启家人陪伴，请检查课堂连接后重试。');
    }
  }

  function confirmStart() {
    if (!liveShareId || busy.current || share.current) return;
    Alert.alert('开启家人陪伴', '本机 AI 会结合前置画面、这张画布的手写笔记和书写节奏，用所选家人的语气关心你。老师在本节课堂可看到状态提示、简短依据、关心话和你是否展开对话。你可以随时停止陪伴。', [
      {text: '取消', style: 'cancel'}, {text: '同意并开启', onPress: () => { void start(); }},
    ]);
  }
  useEffect(() => {
    if (phase !== 'on' || !share.current) return;
    const shareId = share.current;
    let pending = false;
    let previous: InkCursor | null = null;
    let exerciseSeen = -1;
    let draftVersion = 0;
    async function tick() {
      if (pending || share.current !== shareId || !classroom.current) return;
      pending = true;
      try {
        const {question, exercise, diagnostics: d, started, changedDraft, lastStallAt} = latest.current;
        const onCanvas = latest.current.onCanvas && !open.current;
        const changed = onCanvas ? await changedDraft(exercise === exerciseSeen ? previous : null) : null;
        if (share.current !== shareId || !classroom.current || exercise !== latest.current.exercise) return;
        const stillOnCanvas = onCanvas && latest.current.onCanvas && !open.current;
        const sendDraft = stillOnCanvas ? changed : null;
        const nextVersion = sendDraft ? draftVersion + 1 : draftVersion;
        const result = await deviceRequest<{care: Care | null; family?: Family}>('companion/tick', {
          shareId, question, exercise, chatOpen: open.current, onCanvas: stillOnCanvas,
          draftVersion: nextVersion, ...(sendDraft ? {image: sendDraft.image} : {}),
          writing: {started: started && stillOnCanvas, pauseMs: stillOnCanvas ? d.pauseMs : 0, rewritten: stillOnCanvas && d.rewritten,
            speedRatio: stillOnCanvas && d.rate > 0 ? d.speedRatio : null,
            stallType: stillOnCanvas && Date.now() - lastStallAt < 9000 ? d.lastStall : undefined},
        }, 6000);
        if (share.current !== shareId || !classroom.current || exercise !== latest.current.exercise) return;
        previous = sendDraft?.cursor ?? (exercise === exerciseSeen ? previous : null);
        exerciseSeen = exercise;
        draftVersion = nextVersion;
        if (result.family) {
          if (family.current && (result.family.id !== family.current.id || result.family.revision !== family.current.revision)) {
            if (open.current && currentRoom.current) {
              const closing = currentRoom.current;
              visibilityQueue.current = visibilityQueue.current.then(() => deviceRequest('companion/opened', {
                shareId, conversationId: closing.id, opened: false, exercise: closing.exercise,
              }).then(() => {}, () => {}));
            }
            clearConversation(); setCare(null); stopSpeech();
          }
          family.current = result.family;
        }
        if (!stillOnCanvas || !latest.current.onCanvas || open.current) return;
        if (result.care && result.care.id !== lastCare.current) {
          lastCare.current = result.care.id;
          setCare(result.care);
          if (read.current) void speak(result.care.text).catch(error => setNotice(error.message));
        }
      } catch {
        if (share.current === shareId) stop('家人陪伴连接已断开。');
      } finally { pending = false; }
    }
    void tick();
    const timer = setInterval(() => void tick(), 1000);
    return () => clearInterval(timer);
  }, [phase, stop, clearConversation]);

  function showRoom(visible: boolean, opening?: Care) {
    if (!share.current || !classroom.current) return;
    let selected = currentRoom.current;
    if (visible && (!selected || (opening && opening.id !== selected.care?.id))) {
      selected = {id: newId(), shareId: share.current, exercise: latest.current.exercise,
        question: latest.current.question, family: opening?.family || family.current?.name || '', care: opening};
      currentRoom.current = selected;
      setRoom(selected);
    }
    if (!selected) return;
    const fixed = selected;
    const version = ++visibilityVersion.current;
    open.current = visible;
    setExpanded(visible); setReady(false); setOpenError(''); stopSpeech();
    visibilityQueue.current = visibilityQueue.current.then(async () => {
      if (share.current !== fixed.shareId || latest.current.exercise !== fixed.exercise) return;
      try {
        const result = await deviceRequest<{family: string}>('companion/opened', {
          shareId: fixed.shareId, conversationId: fixed.id, careId: fixed.care?.id,
          exercise: fixed.exercise, question: fixed.question, opened: visible,
        });
        if (version !== visibilityVersion.current || currentRoom.current !== fixed || !visible) return;
        const updated = {...fixed, family: result.family};
        currentRoom.current = updated;
        setRoom(updated); setReady(true);
      } catch (error) {
        if (version === visibilityVersion.current && visible) setOpenError(error instanceof Error ? error.message : '暂时无法展开，请重试。');
      }
    });
  }

  function feedback(value: 'continue' | 'okay') {
    if (care && share.current) {
      void deviceRequest('companion/feedback', {shareId: share.current, careId: care.id, feedback: value}).catch(() => {});
    }
    setCare(null); stopSpeech();
  }

  return { phase, care, notice, readAloud, confirmStart, stop, room, expanded, ready, openError, feedback,
    openChat: (opening?: Care) => showRoom(true, opening), closeChat: () => showRoom(false),
    dismiss: () => { setCare(null); stopSpeech(); },
    clearNotice: () => setNotice(''),
    toggleRead: () => {
      read.current = !read.current;
      setReadAloud(read.current);
      if (!read.current) stopSpeech();
    },
  };
}
