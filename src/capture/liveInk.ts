import type { InkTool } from '../stalls/config';
import { DEFAULT_PEN, ERASER, type InkStyle } from './brush';

type InkPoint = { x: number; y: number };
export type LiveStroke = InkStyle & { id: number; tool: InkTool; points: InkPoint[] };
type InkSize = { width: number; height: number };

export type InkOperation =
  | ({ type: 'begin'; id: number; tool: InkTool } & InkStyle)
  | { type: 'points'; id: number; points: InkPoint[] }
  | { type: 'end' | 'undo'; id: number };

export type InkSnapshot = InkSize & { strokes: (LiveStroke & { open: boolean })[] };
export type InkCursor = InkSize & { revision: number };
export type InkBatch = { cursor: InkCursor; capturedAt: number; snapshot?: InkSnapshot; ops?: InkOperation[]; overflow?: boolean };

type RecordedOperation = Exclude<InkOperation, { type: 'points' }> | { type: 'point'; id: number; point: InkPoint };

export function createLiveInk() {
  return {
    strokes: [] as LiveStroke[],
    active: null as LiveStroke | null,
    nextId: 0,
    pointCount: 0,
    revision: 0,
    capturedAt: 0,
    log: [] as RecordedOperation[],
  };
}

type LiveInk = ReturnType<typeof createLiveInk>;

function record(ink: LiveInk, operation: RecordedOperation) {
  'worklet';
  ink.log.push(operation);
  // Bound the replay window. A reader outside this window requests a current snapshot.
  if (ink.log.length >= 2048) ink.log.splice(0, 1024);
  ink.revision += 1;
  ink.capturedAt = Date.now();
}

export function recordLivePoint(ink: LiveInk, down: boolean, tool: InkTool, x: number, y: number,
  style: InkStyle = tool === 'pen' ? DEFAULT_PEN : ERASER) {
  'worklet';
  if (down) {
    const { color, width } = style;
    const stroke: LiveStroke = { id: ++ink.nextId, tool, color, width, points: [] };
    ink.strokes.push(stroke);
    ink.active = stroke;
    record(ink, { type: 'begin', id: stroke.id, tool, color, width });
  }
  const stroke = ink.active;
  if (!stroke) return;
  const point = { x, y };
  stroke.points.push(point);
  ink.pointCount += 1;
  record(ink, { type: 'point', id: stroke.id, point });
}

export function finishLiveStroke(ink: LiveInk) {
  'worklet';
  if (!ink.active) return;
  record(ink, { type: 'end', id: ink.active.id });
  ink.active = null;
}

export function undoLiveStroke(ink: LiveInk) {
  'worklet';
  const removed = ink.strokes.pop();
  if (removed) {
    ink.pointCount -= removed.points.length;
    record(ink, { type: 'undo', id: removed.id });
  }
  return removed;
}

export function restoreLiveStroke(ink: LiveInk, stroke: LiveStroke) {
  'worklet';
  ink.strokes.push(stroke);
  ink.pointCount += stroke.points.length;
  // A restored stroke may exceed the point limit of one incremental batch.
  // Expire older cursors so every viewer gets the restored geometry in a snapshot.
  ink.log = [];
  ink.revision += 1;
  ink.capturedAt = Date.now();
}

function fullSnapshot(ink: LiveInk, cursor: InkCursor): InkBatch {
  'worklet';
  const strokes = ink.strokes.map(({ id, tool, color, width, points }) => ({
    id, tool, color, width, points: points.map(({ x, y }) => ({ x, y })), open: ink.active?.id === id,
  }));
  return { cursor, capturedAt: Date.now(), snapshot: { width: cursor.width, height: cursor.height, strokes } };
}

export function readLiveInk(ink: LiveInk, size: InkSize, previous: InkCursor | null): InkBatch | null {
  'worklet';
  const { width, height } = size;
  if (width <= 0 || height <= 0) return null;
  const { revision } = ink;
  const cursor = { width, height, revision };
  const capturedAt = ink.capturedAt || Date.now();
  if (ink.strokes.length > 4096 || ink.pointCount > 160_000) return { cursor, capturedAt, overflow: true };
  const oldest = revision - ink.log.length;
  if (!previous || previous.width !== width || previous.height !== height || previous.revision < oldest || previous.revision > revision) {
    return fullSnapshot(ink, cursor);
  }
  if (revision === previous.revision) return null;

  const ops: InkOperation[] = [];
  for (let i = previous.revision - oldest; i < ink.log.length; ++i) {
    const operation = ink.log[i];
    if (operation.type === 'point') {
      const { id, point: { x, y } } = operation;
      const previousOp = ops[ops.length - 1];
      if (previousOp?.type === 'points' && previousOp.id === id) previousOp.points.push({ x, y });
      else ops.push({ type: 'points', id, points: [{ x, y }] });
    } else {
      ops.push({ ...operation });
    }
  }
  if (ops.length > 256) return fullSnapshot(ink, cursor);
  return { cursor, capturedAt, ops };
}
