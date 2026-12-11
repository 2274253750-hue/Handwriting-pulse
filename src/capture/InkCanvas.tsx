import { forwardRef, memo, useCallback, useEffect, useImperativeHandle, useMemo, useState } from 'react';
import { StyleSheet, type LayoutRectangle } from 'react-native';
import { Canvas, ImageFormat, PaintStyle, Path, Picture, Skia, StrokeCap, StrokeJoin, type SkPaint, type SkPath, type SkPicture, type SkSize } from '@shopify/react-native-skia';
import { GestureDetector, GestureStateManager, useManualGesture } from 'react-native-gesture-handler';
import { useDerivedValue, useFrameCallback, useSharedValue, type SharedValue } from 'react-native-reanimated';
import { runOnUIAsync, scheduleOnRN } from 'react-native-worklets';
import { REWRITE_WINDOW_MS, type InkTool, type StallEvent, type Thresholds } from '../stalls/config';
import { cooldownLeft, createDetector, detect } from '../stalls/detection';
import { createFeatures, observeTouch, pauseAt, speedRatioAt } from '../stalls/features';
import { appendPoint, beginStroke, copyStrokes, createRecorder, readDiagnostics, type Diagnostics, type Stroke } from './recorder';
import { createLiveInk, finishLiveStroke, readLiveInk, recordLivePoint, restoreLiveStroke, undoLiveStroke, type InkBatch, type InkCursor, type LiveStroke } from './liveInk';
import { DEFAULT_PEN, ERASER } from './brush';

export interface InkCanvasHandle {
  snapshot(): Promise<{ strokes: Stroke[]; stallEvents: StallEvent[] }>;
  draftImage(): Promise<string | null>;
  assessmentImage(compact?: boolean): Promise<string | null>;
  changedDraft(previous: InkCursor | null): Promise<{cursor: InkCursor; image: string | null} | null>;
  undo(): Promise<void>;
  redo(): Promise<void>;
  liveBatch(previous: InkCursor | null): Promise<InkBatch | null>;
}

interface InkCanvasProps {
  tool: InkTool;
  penColor?: string;
  penWidth?: number;
  excludedStartBounds?: SharedValue<LayoutRectangle | null>;
  onHistoryChange?: (canUndo: boolean, canRedo: boolean) => void;
  thresholds: Thresholds;
  onStall: (event: StallEvent, image: string | null) => void;
  onDiagnostics: (diagnostics: Diagnostics, lastTouch: number) => void;
}

const PAPER = '#ffffff';
const REPORT_INTERVAL_MS = 125;
type DrawnStroke = { path: SkPath; paint: SkPaint };
type UndoneStroke = { drawn: DrawnStroke; recorded: Stroke; live: LiveStroke };

function makePaint(color: string, width: number) {
  const paint = Skia.Paint();
  paint.setColor(Skia.Color(color));
  paint.setStyle(PaintStyle.Stroke);
  paint.setStrokeWidth(width);
  paint.setStrokeCap(StrokeCap.Round);
  paint.setStrokeJoin(StrokeJoin.Round);
  paint.setAntiAlias(true);
  return paint;
}

function makeGeometry() {
  const picture = Skia.PictureRecorder();
  picture.beginRecording();
  return {
    picture, blank: picture.finishRecordingAsPicture(),
    builder: Skia.PathBuilder.Make(), empty: Skia.PathBuilder.Make().build(),
  };
}

export const InkCanvas = memo(forwardRef<InkCanvasHandle, InkCanvasProps>(
  function InkCanvas({ tool, penColor = DEFAULT_PEN.color, penWidth = DEFAULT_PEN.width,
    thresholds, excludedStartBounds, onHistoryChange, onDiagnostics, onStall }, ref) {
    const recorder = useSharedValue(createRecorder());
    const liveInk = useSharedValue(createLiveInk());
    const features = useSharedValue(createFeatures());
    const detector = useSharedValue(createDetector());
    const brush = useMemo(() => {
      const color = tool === 'eraser' ? ERASER.color : penColor;
      const width = tool === 'eraser' ? ERASER.width : penWidth;
      return { tool, color, width, paint: makePaint(color, width) };
    }, [tool, penColor, penWidth]);
    const chosen = useSharedValue(brush);
    const limits = useSharedValue(thresholds);
    const activeBrush = useSharedValue(brush);
    const activeColor = useDerivedValue(() => activeBrush.value.color);
    const activeWidth = useDerivedValue(() => activeBrush.value.width);
    const canvasSize = useSharedValue<SkSize>({ width: 0, height: 0 });
    useEffect(() => { chosen.value = brush; }, [chosen, brush]);
    useEffect(() => { limits.value = thresholds; }, [limits, thresholds]);

    const [geometry] = useState(makeGeometry);
    const paths = useSharedValue<DrawnStroke[]>([]);
    const undone = useSharedValue<UndoneStroke[]>([]);
    const historyState = useSharedValue({ canUndo: false, canRedo: false });
    const finished = useSharedValue(geometry.blank);
    const livePath = useSharedValue(geometry.empty);
    const dirty = useSharedValue(false);
    const lastReportAt = useSharedValue(0);

    // 在触发那一笔冻结路径，随后在 JS 线程编码。画布外的提示卡、工具栏和系统通知都不会进入图像。
    const encodeDraft = useCallback((size: SkSize, drawn: SkPicture, active: SkPath, paint: SkPaint, compact = false) => {
      let image: string | null = null;
      try {
        if (size.width > 0 && size.height > 0) {
          const scale = Math.min(2, (compact ? 640 : 1280) / Math.max(size.width, size.height));
          const surface = Skia.Surface.Make(Math.ceil(size.width * scale), Math.ceil(size.height * scale));
          if (surface) {
            try {
              const target = surface.getCanvas();
              target.clear(Skia.Color(PAPER));
              target.scale(scale, scale);
              target.drawPicture(drawn);
              target.drawPath(active, paint);
              const snapshot = surface.makeImageSnapshot();
              try {
                image = snapshot.encodeToBase64(ImageFormat.JPEG, compact ? 72 : 88);
              } finally {
                snapshot.dispose();
              }
            } finally {
              surface.dispose();
            }
          }
        }
      } catch {
        // 内存紧张时仍能使用题干与事件摘要给出提示。
      }
      return image || null;
    }, []);
    const reportStall = useCallback((event: StallEvent, size: SkSize, drawn: SkPicture, active: SkPath, paint: SkPaint) => {
      onStall(event, encodeDraft(size, drawn, active, paint));
    }, [encodeDraft, onStall]);

    const reportHistory = () => {
      'worklet';
      const canUndo = recorder.value.strokes.length > 0;
      const canRedo = undone.value.length > 0;
      if (canUndo !== historyState.value.canUndo || canRedo !== historyState.value.canRedo) {
        historyState.value = { canUndo, canRedo };
        if (onHistoryChange) scheduleOnRN(onHistoryChange, canUndo, canRedo);
      }
    };

    const refreshPicture = () => {
      'worklet';
      // 在白纸上按时间顺序重放开源 Skia 路径。橡皮仅覆盖其经过的条带；
      // 撤销橡皮后，被覆盖的笔画从原始路径恢复，之后画的笔可正常盖回。
      const target = geometry.picture.beginRecording();
      for (const saved of paths.value) {
        target.drawPath(saved.path, saved.paint);
      }
      finished.value = geometry.picture.finishRecordingAsPicture();
    };

    const finishStroke = () => {
      'worklet';
      if (recorder.value.writer === null) return;
      recorder.value.writer = null;
      finishLiveStroke(liveInk.value);
      paths.value.push({ path: geometry.builder.build(), paint: activeBrush.value.paint });
      geometry.builder.reset();
      livePath.value = geometry.empty;
      dirty.value = false;
      refreshPicture();
    };

    useImperativeHandle(ref, () => ({
      liveBatch: previous => runOnUIAsync(() => {
        'worklet';
        return readLiveInk(liveInk.value, canvasSize.value, previous);
      }),
      draftImage: async () => {
        const frame = await runOnUIAsync(() => {
          'worklet';
          return {size: canvasSize.value, drawn: finished.value, active: geometry.builder.build(), paint: activeBrush.value.paint};
        });
        return encodeDraft(frame.size, frame.drawn, frame.active, frame.paint);
      },
      assessmentImage: async compact => {
        const frame = await runOnUIAsync(() => {
          'worklet';
          return {empty: recorder.value.strokes.length === 0, size: canvasSize.value, drawn: finished.value,
            active: geometry.builder.build(), paint: activeBrush.value.paint};
        });
        if (frame.empty) return null;
        const jpeg = encodeDraft(frame.size, frame.drawn, frame.active, frame.paint, compact);
        if (!jpeg) throw new Error('未能取得本题草稿，请返回画布后重试。');
        return jpeg;
      },
      changedDraft: async previous => {
        // Read the revision and the corresponding drawing in the same UI-thread snapshot.
        const frame = await runOnUIAsync(() => {
          'worklet';
          const {width, height} = canvasSize.value;
          const revision = liveInk.value.revision;
          if (!width || !height || (previous?.revision === revision && previous.width === width && previous.height === height)) return null;
          return {cursor: {width, height, revision}, empty: liveInk.value.strokes.length === 0,
            drawn: finished.value, active: geometry.builder.build(), paint: activeBrush.value.paint};
        });
        if (!frame) return null;
        if (frame.empty) return {cursor: frame.cursor, image: null};
        const image = encodeDraft(frame.cursor, frame.drawn, frame.active, frame.paint);
        return image ? {cursor: frame.cursor, image} : null;
      },
      snapshot: () => runOnUIAsync(() => {
        'worklet';
        // 事件和点都由 UI 线程写入，同一屏障复制二者，不会漏掉 JS 尚未显示的事件。
        return { strokes: copyStrokes(recorder.value), stallEvents: detector.value.events.map(e => ({ ...e })) };
      }),
      undo: () => runOnUIAsync(() => {
        'worklet';
        finishStroke();
        const recorded = recorder.value.strokes.pop();
        const live = undoLiveStroke(liveInk.value);
        const drawn = paths.value.pop();
        if (!recorded || !live || !drawn) return;
        undone.value.push({ recorded, live, drawn });
        if (recorded.tool === 'eraser') {
          features.value.eraseAt = -1;
          features.value.erasePath = [];
        }
        refreshPicture();
        reportHistory();
      }),
      redo: () => runOnUIAsync(() => {
        'worklet';
        const stroke = undone.value.pop();
        if (!stroke) return;
        recorder.value.strokes.push(stroke.recorded);
        paths.value.push(stroke.drawn);
        restoreLiveStroke(liveInk.value, stroke.live);
        refreshPicture();
        reportHistory();
      }),
    }));

    const sample = (down: boolean, x: number, y: number, absoluteX: number, absoluteY: number, now: number) => {
      'worklet';
      // RNGH 负责分发，Reanimated/Worklets 在 UI 线程运行。按窗口坐标采集，
      // 用画布局部坐标求弧长和擦除距离，题干展开改变画布位置也不会拼出伪线段。
      const state = recorder.value;
      const f = features.value;
      const currentTool = activeBrush.value.tool;
      const moved = !down && (f.lastX !== x || f.lastY !== y);
      appendPoint(state, absoluteX, absoluteY, now);
      recordLivePoint(liveInk.value, down, currentTool, x, y, activeBrush.value);
      const rewrite = observeTouch(f, currentTool, down, x, y, now, limits.value);
      const event = detect(detector.value, f, rewrite, currentTool === 'pen' && moved, now,
        state.lastTimestamp, absoluteX, absoluteY, limits.value);
      if (down) geometry.builder.moveTo(x, y);
      geometry.builder.lineTo(x, y);
      dirty.value = true;
      if (event) {
        scheduleOnRN(reportStall, event, canvasSize.value, finished.value, geometry.builder.build(), activeBrush.value.paint);
      }
    };

    const gesture = useManualGesture({
      shouldCancelWhenOutside: false,
      onTouchesDown: event => {
        'worklet';
        const now = performance.now();
        const touch = event.changedTouches[0];
        if (recorder.value.writer !== null || !touch) return;
        // Android can deliver the same down event to a floating control and the ink gesture.
        // Only exclude stroke starts so a stroke from the paper can continue through this area.
        const bounds = excludedStartBounds?.value;
        if (bounds && touch.x >= bounds.x && touch.x < bounds.x + bounds.width &&
            touch.y >= bounds.y && touch.y < bounds.y + bounds.height) return;
        activeBrush.value = chosen.value;
        if (undone.value.length) undone.value = [];
        beginStroke(recorder.value, touch.id, activeBrush.value.tool, activeBrush.value);
        reportHistory();
        sample(true, touch.x, touch.y, touch.absoluteX, touch.absoluteY, now);
        GestureStateManager.activate(event.handlerTag);
      },
      onTouchesMove: event => {
        'worklet';
        const now = performance.now();
        for (const touch of event.changedTouches) {
          if (touch.id === recorder.value.writer) sample(false, touch.x, touch.y, touch.absoluteX, touch.absoluteY, now);
        }
      },
      onTouchesUp: event => {
        'worklet';
        const now = performance.now();
        for (const touch of event.changedTouches) {
          if (touch.id === recorder.value.writer) {
            sample(false, touch.x, touch.y, touch.absoluteX, touch.absoluteY, now);
            finishStroke();
          }
        }
        if (recorder.value.writer === null) GestureStateManager.deactivate(event.handlerTag);
      },
      onTouchesCancel: event => {
        'worklet';
        for (const touch of event.changedTouches) {
          if (touch.id === recorder.value.writer) finishStroke();
        }
      },
      onFinalize: () => {
        'worklet';
        finishStroke();
      },
    });

    useFrameCallback(useCallback(() => {
      'worklet';
      if (dirty.value) {
        livePath.value = geometry.builder.build();
        dirty.value = false;
      }
      const now = performance.now();
      if (now - lastReportAt.value < REPORT_INTERVAL_MS || features.value.lastTouch < 0) return;
      lastReportAt.value = now;
      const f = features.value;
      const d = detector.value;
      const nowRatio = speedRatioAt(f, now);
      scheduleOnRN(onDiagnostics, {
        ...readDiagnostics(recorder.value, now),
        pauseMs: Math.round(pauseAt(f, now)),
        speedRatio: nowRatio === null ? null : Math.round(nowRatio * 100) / 100,
        rewritten: f.rewrittenAt >= 0 && now - f.rewrittenAt <= REWRITE_WINDOW_MS,
        cooldownMs: Math.ceil(cooldownLeft(d, now, limits.value)),
        lastStall: d.events.length ? d.events[d.events.length - 1].type : null,
      }, f.lastTouch);
    }, [detector, dirty, features, geometry, lastReportAt, limits, livePath, onDiagnostics, recorder]));

    return (
      <GestureDetector gesture={gesture}>
        <Canvas style={styles.surface} onSize={canvasSize}>
          <Picture picture={finished} />
          <Path path={livePath} style="stroke" color={activeColor} strokeWidth={activeWidth} strokeCap="round" strokeJoin="round" />
        </Canvas>
      </GestureDetector>
    );
  },
));

const styles = StyleSheet.create({ surface: { flex: 1, backgroundColor: PAPER } });
