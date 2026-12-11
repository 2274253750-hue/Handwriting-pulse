import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, AppState, DeviceEventEmitter, PermissionsAndroid } from 'react-native';
import type { InkBatch, InkCursor } from '../capture/liveInk';
import { companionNative, deviceRequest, stopSpeech } from './device';

const BATCH_MS = 50;
const HEARTBEAT_MS = 1000;
const REQUEST_MS = 2500;
const CAMERA_PERMISSION = PermissionsAndroid.PERMISSIONS.CAMERA;
const nativeCamera = typeof companionNative?.hasCameraConsent === 'function' ? companionNative : undefined;

type Phase = 'off' | 'joining' | 'on';
type CameraPhase = 'off' | 'starting' | 'on' | 'pausing';
type Share = { id: string; controller: AbortController };
type ReadInk = (previous: InkCursor | null) => Promise<InkBatch | null>;

function closeShare(share: Share) {
  share.controller.abort();
  void deviceRequest('live/stop', { shareId: share.id }, REQUEST_MS).catch(() => {});
}

function cameraConsent() {
  return nativeCamera?.hasCameraConsent().catch(() => false) ?? Promise.resolve(false);
}

async function grantCamera() {
  const granted = await PermissionsAndroid.check(CAMERA_PERMISSION) ||
    await PermissionsAndroid.request(CAMERA_PERMISSION) === PermissionsAndroid.RESULTS.GRANTED;
  if (granted) await nativeCamera?.rememberCameraConsent().catch(() => {});
  return granted;
}

export function useLiveClassroom(sessionId: string, question: string, readInk: ReadInk, questionImage?: string) {
  const [phase, setPhase] = useState<Phase>('off');
  const [cameraPhase, setCameraPhase] = useState<CameraPhase>('off');
  const [shareId, setShareId] = useState<string | null>(null);
  const [notice, setNotice] = useState('');
  const room = useRef<Share | null>(null);
  const mounted = useRef(true);
  const opening = useRef(false);
  const permissionPrompt = useRef(false);
  const parkedForPermission = useRef<Share | null>(null);
  const attempt = useRef(0);
  const camera = useRef<CameraPhase>('off');
  const cameraId = useRef<string | null>(null);
  const latestQuestion = useRef({text: question, image: questionImage});
  latestQuestion.current = {text: question, image: questionImage};

  const updateCamera = useCallback((value: CameraPhase) => {
    camera.current = value;
    if (mounted.current) setCameraPhase(value);
  }, []);

  const stop = useCallback((message = '') => {
    ++attempt.current;
    parkedForPermission.current = null;
    const ended = room.current;
    room.current = null;
    const endedCamera = cameraId.current;
    cameraId.current = null;
    updateCamera('off');
    if (endedCamera) void nativeCamera?.stopCamera(endedCamera).catch(() => {});
    if (ended) closeShare(ended);
    stopSpeech();
    if (mounted.current) { setShareId(null); setPhase('off'); setNotice(message); }
  }, [updateCamera]);

  const pauseCamera = useCallback(async (message = '') => {
    const activeRoom = room.current;
    if (!activeRoom || camera.current === 'off' || camera.current === 'pausing') return;
    updateCamera('pausing');
    const ended = cameraId.current;
    cameraId.current = null;
    if (ended) void nativeCamera?.stopCamera(ended).catch(() => {});
    try {
      await deviceRequest('live/camera', { shareId: activeRoom.id, active: false }, REQUEST_MS, activeRoom.controller.signal);
    } catch {
      // The ink heartbeat detects a lost classroom connection independently.
    } finally {
      if (room.current === activeRoom) {
        updateCamera('off');
        if (message) setNotice(message);
      }
    }
  }, [updateCamera]);

  useEffect(() => {
    mounted.current = true;
    const app = AppState.addEventListener('change', state => {
      if (state === 'active') return;
      if (permissionPrompt.current && room.current) {
        parkedForPermission.current = room.current;
        closeShare(room.current);
        room.current = null;
        setShareId(null);
        setPhase('joining');
        stopSpeech();
        return;
      }
      if (room.current || (opening.current && !permissionPrompt.current)) stop('已退出课堂。返回后可重新进入。');
      else stopSpeech();
    });
    const cameraStopped = DeviceEventEmitter.addListener('InkCompanionStopped', (event: { shareId: string; message?: string }) => {
      if (event.shareId === cameraId.current) {
        void pauseCamera(event.message || '摄像头暂不可用，笔迹继续共享。');
      }
    });
    return () => { mounted.current = false; app.remove(); cameraStopped.remove(); stop(); };
  }, [pauseCamera, stop]);

  useEffect(() => {
    const activeRoom = room.current;
    if (!activeRoom || activeRoom.id !== shareId) return;
    let cursor: InkCursor | null = null;
    let seq = 0;
    let lastSentAt = 0;
    let lastQuestion: string | undefined;
    let lastImage: string | undefined;
    let busy = false;

    async function tick() {
      if (!activeRoom || busy || room.current !== activeRoom) return;
      busy = true;
      try {
        const batch = await readInk(cursor);
        if (room.current !== activeRoom) return;
        if (batch?.overflow) {
          stop('画布笔迹超出实时共享容量。可撤销部分笔迹后重新进入课堂。');
          return;
        }
        const {text: currentQuestion, image} = latestQuestion.current;
        const imageChanged = image !== lastImage;
        if (!batch && currentQuestion === lastQuestion && !imageChanged && Date.now() - lastSentAt < HEARTBEAT_MS) return;
        const body = {
          shareId: activeRoom.id,
          seq: ++seq,
          ...(currentQuestion !== lastQuestion ? { question: currentQuestion } : {}),
          ...(imageChanged ? {questionImage: image ?? null} : {}),
          ...(batch ? { capturedAt: batch.capturedAt } : {}),
          ...(batch?.snapshot ? { snapshot: batch.snapshot } : { ops: batch?.ops ?? [] }),
        };
        const ack = await deviceRequest<{ seq: number; resync?: boolean }>('live/ink', body, REQUEST_MS, activeRoom.controller.signal);
        if (room.current !== activeRoom) return;
        if (ack.resync || ack.seq !== seq) {
          if (batch?.snapshot) {
            stop('教师端未能同步画布。请重新进入课堂重试。');
            return;
          }
          cursor = null;
          return;
        }
        cursor = batch?.cursor ?? cursor;
        lastSentAt = Date.now();
        lastQuestion = currentQuestion;
        lastImage = image;
      } catch {
        if (room.current === activeRoom) stop('教师端连接已断开，笔迹和摄像头共享已停止。');
      } finally {
        busy = false;
      }
    }

    void tick();
    const timer = setInterval(() => { void tick(); }, BATCH_MS);
    return () => clearInterval(timer);
  }, [readInk, shareId, stop]);

  async function openShare(generation: number) {
    const started = await deviceRequest<{ shareId: string }>('live/start', { sessionId, question: latestQuestion.current.text }, REQUEST_MS);
    const activeRoom = { id: started.shareId, controller: new AbortController() };
    if (attempt.current !== generation || AppState.currentState !== 'active') {
      closeShare(activeRoom);
      if (attempt.current === generation) stop('请返回画布重新进入课堂。');
      return null;
    }
    room.current = activeRoom;
    setShareId(activeRoom.id); setPhase('on');
    return activeRoom;
  }

  async function startCamera(originalRoom: Share, askPermission: boolean) {
    let activeRoom = originalRoom;
    if (!nativeCamera || camera.current !== 'off' || room.current !== activeRoom) return;
    updateCamera('starting');
    try {
      const generation = attempt.current;
      let granted = await PermissionsAndroid.check(CAMERA_PERMISSION);
      if (askPermission && room.current === activeRoom) {
        permissionPrompt.current = true;
        try { granted = await grantCamera(); }
        catch { granted = false; }
        finally { permissionPrompt.current = false; }
      }
      if (parkedForPermission.current === originalRoom) {
        parkedForPermission.current = null;
        if (AppState.currentState !== 'active') { stop('请返回画布重新进入课堂。'); return; }
        opening.current = true;
        try {
          const reopened = await openShare(generation);
          if (!reopened) return;
          activeRoom = reopened;
        } catch (error) {
          if (attempt.current === generation) stop(error instanceof Error ? error.message : '未能重新连接课堂。');
          return;
        } finally { opening.current = false; }
      }
      if (room.current !== activeRoom) return;
      if (!granted) {
        updateCamera('off');
        setNotice('相机权限未开启，笔迹继续共享。');
        return;
      }
      const response = await deviceRequest<{ active: boolean; cameraId: string | null }>(
        'live/camera', { shareId: activeRoom.id, active: true }, REQUEST_MS, activeRoom.controller.signal);
      if (room.current !== activeRoom) return;
      if (!response.active || !response.cameraId) throw new Error('教师端未能开启摄像头。');
      cameraId.current = response.cameraId;
      await nativeCamera.startCamera(response.cameraId);
      if (room.current === activeRoom && cameraId.current === response.cameraId) updateCamera('on');
    } catch (error) {
      if (room.current === activeRoom) {
        const message = error instanceof Error && /[\u3400-\u9fff]/u.test(error.message) ? error.message : '摄像头暂不可用。';
        void pauseCamera(`${message} 笔迹继续共享。`);
      }
    }
  }

  async function join(onJoining?: () => void) {
    if (opening.current || room.current || AppState.currentState !== 'active') return;
    const generation = ++attempt.current;
    opening.current = true;
    onJoining?.();
    setPhase('joining'); setNotice('');
    try {
      let withCamera = await cameraConsent();
      let declinedPermission = false;
      if (attempt.current !== generation) return;
      if (!withCamera && nativeCamera) {
        const choice = await new Promise<'cancel' | 'ink' | 'camera'>(resolve => {
          Alert.alert('进入课堂', '老师可以实时看到这张画布。选择「同时开启摄像头」后，每次主动进入课堂都会开启前摄，你可以单独暂停。', [
            { text: '取消', style: 'cancel', onPress: () => resolve('cancel') },
            { text: '仅共享笔迹', onPress: () => resolve('ink') },
            { text: '同时开启摄像头', onPress: () => resolve('camera') },
          ], { cancelable: true, onDismiss: () => resolve('cancel') });
        });
        if (attempt.current !== generation) return;
        if (choice === 'cancel') { stop(); return; }
        if (choice === 'camera') {
          permissionPrompt.current = true;
          try { withCamera = await grantCamera(); }
          catch { withCamera = false; }
          finally { permissionPrompt.current = false; }
          declinedPermission = !withCamera;
        }
      }
      if (attempt.current !== generation) return;
      if (AppState.currentState !== 'active') { stop('请返回画布重新进入课堂。'); return; }
      const activeRoom = await openShare(generation);
      if (!activeRoom) return;
      if (declinedPermission) setNotice('相机权限未开启，正在共享笔迹。');
      if (withCamera) void startCamera(activeRoom, false);
    } catch (error) {
      if (attempt.current === generation) stop(error instanceof Error ? error.message : '未能进入课堂。');
    } finally {
      opening.current = false;
    }
  }

  async function resumeCamera() {
    const activeRoom = room.current;
    if (!activeRoom || !nativeCamera || camera.current !== 'off') return;
    if (await cameraConsent()) {
      void startCamera(activeRoom, true);
    } else if (room.current === activeRoom && camera.current === 'off') {
      Alert.alert('开启摄像头', '老师可以看到你的前置画面。允许后，每次主动进入课堂都会开启前摄，你可以随时暂停。', [
        { text: '取消', style: 'cancel' },
        { text: '允许', onPress: () => { void startCamera(activeRoom, true); } },
      ]);
    }
  }

  return { phase, shareId, cameraPhase, notice, canUseCamera: !!nativeCamera,
    join, stop, pauseCamera, resumeCamera, clearNotice: () => setNotice('') };
}
