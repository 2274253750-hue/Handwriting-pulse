import { NativeModules } from 'react-native';

const BASE = 'http://127.0.0.1:17864/api/';

export class DeviceHttpError extends Error {
  constructor(message: string, public readonly status: number) { super(message); }
}

export async function deviceRequest<T>(route: string, body?: unknown, timeoutMs = 8000, signal?: AbortSignal): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const cancel = () => controller.abort();
  if (signal?.aborted) cancel();
  else signal?.addEventListener('abort', cancel);
  try {
    const response = await fetch(BASE + route, {
      method: body === undefined ? 'GET' : 'POST', signal: controller.signal,
      headers: body === undefined ? undefined : {'Content-Type': 'application/json'},
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) throw new DeviceHttpError(typeof data.error === 'string' && /[\u3400-\u9fff]/u.test(data.error)
      ? data.error : '教师端暂时无法处理，请重试。', response.status);
    return data as T;
  } catch (error) {
    if (error instanceof Error && /[\u3400-\u9fff]/u.test(error.message)) throw error;
    throw new Error('未能联系教师端，请检查 USB 连接和电脑上的教师服务，再重试。');
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', cancel);
  }
}

export function newId() { return Date.now().toString(36) + '-' + Math.random().toString(36).slice(2); }

export type QuestionImage = {image: string; width: number; height: number};

export const companionNative = NativeModules.InkCompanion as {
  pickQuestionImage(): Promise<QuestionImage | null>;
  startCamera(shareId: string): Promise<void>;
  stopCamera(cameraId: string): Promise<void>;
  hasCameraConsent(): Promise<boolean>;
  rememberCameraConsent(): Promise<void>;
  speak(text: string): Promise<void>;
  stopSpeech(): Promise<void>;
} | undefined;

export const stopSpeech = () => { void companionNative?.stopSpeech().catch(() => {}); };

export async function speak(text: string) {
  if (!companionNative) throw new Error('请使用新版平板安装包朗读。');
  try { await companionNative.speak(text); }
  catch { throw new Error('暂时无法朗读，请检查平板的中文语音引擎。仍可阅读文字。'); }
}
