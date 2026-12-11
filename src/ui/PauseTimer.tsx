import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from 'react';
import { Pressable, StyleSheet, Text, View, type LayoutChangeEvent } from 'react-native';
import { PauseReadout } from './pauseReadout';
import { ActionButton } from './Controls';

export type PauseTimerHandle = { startClassroom(): void; update(pauseMs: number, lastTouch: number): void };

type Props = {classroomActive: boolean; onLayout: (event: LayoutChangeEvent) => void};

export const PauseTimer = forwardRef<PauseTimerHandle, Props>(function PauseTimer({classroomActive, onLayout}, ref) {
  const [expanded, setExpanded] = useState(true);
  const [clock] = useState(() => new PauseReadout());
  const [seconds, setSeconds] = useState(0);
  const [paused, setPaused] = useState(false);
  const shown = useRef(0);

  const refresh = useCallback(() => {
    const next = clock.seconds;
    if (next !== shown.current) {
      shown.current = next;
      setSeconds(next);
    }
  }, [clock]);

  useImperativeHandle(ref, () => ({
    startClassroom() {
      clock.startClassroom();
      setPaused(false);
      refresh();
    },
    update(pauseMs, lastTouch) {
      clock.update(pauseMs, lastTouch);
      if (expanded) refresh();
    },
  }), [clock, expanded, refresh]);

  useEffect(() => {
    if (!classroomActive) {
      clock.endClassroom();
      refresh();
      return;
    }
    if (!expanded || paused || !clock.waitingForInk) return;
    const timer = setInterval(() => {
      if (clock.waitingForInk) refresh();
      else clearInterval(timer);
    }, 125);
    return () => clearInterval(timer);
  }, [classroomActive, clock, expanded, paused, refresh]);

  function toggle() {
    if (!expanded) refresh();
    setExpanded(!expanded);
  }

  return <View onLayout={onLayout} style={styles.group}>
    <Pressable testID="pause-timer" accessibilityRole="button" accessibilityState={{expanded}}
      accessibilityLabel={expanded ? `停顿 ${seconds} 秒，点击隐藏读秒` : '显示停顿读秒'}
      onPress={toggle} style={({pressed}) => [styles.target, pressed && styles.pressed]}>
      <View pointerEvents="none" style={styles.badge}>
        <View style={styles.clock}><View style={styles.minute} /><View style={styles.hour} /></View>
        {expanded && <Text style={styles.label}>停顿 <Text style={styles.number}>{seconds}</Text> 秒</Text>}
      </View>
    </Pressable>
    {expanded && <>
      <ActionButton label={paused ? '继续' : '暂停'} accessibilityLabel={paused ? '继续停顿读秒' : '暂停停顿读秒'}
        onPress={() => { clock.togglePause(); setPaused(clock.paused); refresh(); }} />
      <ActionButton label="重置" accessibilityLabel="重置停顿读秒" onPress={() => { clock.reset(); refresh(); }} />
    </>}
  </View>;
});

const styles = StyleSheet.create({
  group: {position: 'absolute', top: 4, right: 5, flexDirection: 'row', alignItems: 'center',
    paddingHorizontal: 3, backgroundColor: '#f2f6ef', borderWidth: 1, borderColor: '#d4dfd3', borderRadius: 22},
  target: {minWidth: 44, minHeight: 44,
    alignItems: 'center', justifyContent: 'center'},
  badge: {paddingHorizontal: 6, flexDirection: 'row', alignItems: 'center', justifyContent: 'center', gap: 6},
  clock: {width: 16, height: 16, borderRadius: 8, borderWidth: 1.5, borderColor: '#496451'},
  minute: {position: 'absolute', top: 2, left: 5.75, width: 1.5, height: 5.5, backgroundColor: '#496451'},
  hour: {position: 'absolute', top: 6, left: 5.75, width: 4.5, height: 1.5, backgroundColor: '#496451'},
  label: {color: '#385240', fontSize: 14}, number: {fontWeight: '700', fontVariant: ['tabular-nums']},
  pressed: {opacity: 0.65},
});
