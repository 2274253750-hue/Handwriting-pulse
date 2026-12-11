import type { StallType } from '../stalls';

export type HintLevel = 1 | 2 | 3;

export interface HintRequest {
  sessionId: string;
  eventId: string;
  question: string;
  questionImage?: string;
  type: StallType;
  level: HintLevel;
  durationMs: number;
  image: string | null;
}

export interface HintResult {
  text: string;
  source: 'teacher' | 'offline';
  teacher?: string;
}

const TEACHER_ENDPOINT = 'http://127.0.0.1:17864/api/hints';
const TIMEOUT_MS = 90_000;
export const HINT_LEVEL_LABELS: Record<HintLevel, string> = { 1: '思路提醒', 2: '下一步建议', 3: '解题思路' };

function offlineHint({ type, level }: HintRequest): HintResult {
  if (level === 3) return { source: 'offline', text: '还是没思路的话，先标记这道题，休息几分钟再回来看。' };
  if (level === 2) return { source: 'offline', text: '试着把当前这一步拆成更小的目标，一步一步来。' };
  return {
    source: 'offline',
    text: type === 'pause_erase'
      ? '这里卡住了吗？试试把题目的条件再读一遍，看看有没有没用上的。'
      : '思路断了吗？回想一下上一步用到了什么结论。',
  };
}

function readHint(content: unknown): string | null {
  if (typeof content !== 'string') return null;
  const text = content.trim();
  const chineseCharacters = text.match(/[\u3400-\u9fff]/gu)?.length ?? 0;
  const latinWords = text.match(/\b[A-Z]?[a-z]{2,}\b/g)?.length ?? 0;
  // 外文段落有时会引用中文题干中的一个词。允许中文讲解中保留变量和函数名。
  if (!chineseCharacters || /[\u3040-\u30ff\uac00-\ud7a3]/u.test(text) ||
      (latinWords >= 3 && latinWords > chineseCharacters)) return null;
  const revealsAnswer = /(?:最终答案|正确答案|最终结果|答案\s*[:：为是]|^答\s*[:：]|\\boxed\s*\{|<think>)/i.test(text);
  const bareResult = /^(?:[a-z]{1,3}\s*[=＝]\s*)?[-+]?\d+(?:[./]\d+)?(?:\s*(?:%|cm|mm|厘米|米|度))?[。.！!]?$/i.test(text);
  if (text.length > 300 || revealsAnswer || bareResult || /\bthe (?:final )?answer is\b/i.test(text)) return null;
  return text;
}

export async function getHint(request: HintRequest, signal?: AbortSignal): Promise<HintResult> {
  const fallback = offlineHint(request);
  if (signal?.aborted) return fallback;
  const controller = new AbortController();
  const abort = () => controller.abort();
  const deadline = new Promise<HintResult>(resolve => {
    controller.signal.addEventListener('abort', () => resolve(fallback), { once: true });
  });
  signal?.addEventListener('abort', abort);
  const timeout = setTimeout(abort, TIMEOUT_MS);
  try {
    // 读取响应体也计入时限；空白题干仍可凭草稿或事件生成鼓励。
    const completion = async (): Promise<HintResult> => {
      const response = await fetch(TEACHER_ENDPOINT, {
        method: 'POST', signal: controller.signal,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(request),
      });
      if (!response.ok) return fallback;
      const data = await response.json();
      const text = readHint(data?.text);
      if (!text) return fallback;
      if (data.source === 'offline') return { source: 'offline', text };
      if (data.source !== 'teacher' || typeof data.teacher !== 'string' || !data.teacher.trim()) return fallback;
      return { source: 'teacher', text, teacher: data.teacher.trim() };
    };
    return await Promise.race([completion(), deadline]);
  } catch {
    return fallback;
  } finally {
    clearTimeout(timeout);
    signal?.removeEventListener('abort', abort);
  }
}
