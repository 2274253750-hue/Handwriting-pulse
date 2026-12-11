import { useCallback, useEffect, useRef, useState } from 'react';
import { getHint, type HintLevel, type HintRequest, type HintResult } from './service';

type TriggerEvent = Pick<HintRequest, 'type' | 'durationMs'> & { id: number };
interface CurrentHint {
  eventId: string;
  level: HintLevel;
  type: HintRequest['type'];
  source: 'loading' | HintResult['source'];
  teacher?: string;
  text: string;
}

const DISPLAY_MS = 8000;

export function useHints(question: string, questionImage?: string) {
  const [sessionId] = useState(() => Date.now().toString(36) + '-' + Math.random().toString(36).slice(2));
  const [current, setCurrent] = useState<CurrentHint | null>(null);
  const active = useRef<{ request: HintRequest; controller: AbortController } | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const clear = useCallback(() => {
    active.current?.controller.abort();
    active.current = null;
    clearTimeout(timer.current);
  }, []);
  const dismiss = useCallback(() => {
    clear();
    setCurrent(null);
  }, [clear]);

  // 换题、关闭或换层时撤销旧请求；迟到的网络结果不能覆盖另一层提示。
  useEffect(() => {
    dismiss();
    return clear;
  }, [question, questionImage, clear, dismiss]);

  const show = useCallback((request: HintRequest) => {
    clear();
    const controller = new AbortController();
    active.current = { request, controller };
    const { type, level, eventId } = request;
    setCurrent({ eventId, level, type, source: 'loading', text: '正在准备提示，你可以继续书写。' });
    void getHint(request, controller.signal).then(result => {
      if (active.current?.controller !== controller) return;
      setCurrent({ eventId, level, type, ...result });
      // 从提示抵达开始计时，让慢网络下的每一层也有完整的阅读时间。
      timer.current = setTimeout(dismiss, DISPLAY_MS);
    });
  }, [clear, dismiss]);

  const trigger = useCallback(({ id, type, durationMs }: TriggerEvent, image: string | null) => {
    show({ sessionId, eventId: String(id), question, questionImage, type, durationMs, level: 1, image });
  }, [sessionId, question, questionImage, show]);
  const advance = useCallback(() => {
    const previous = active.current?.request;
    if (previous && previous.level < 3) show({ ...previous, level: previous.level === 1 ? 2 : 3 });
  }, [show]);
  return { sessionId, current, trigger, advance, dismiss };
}
