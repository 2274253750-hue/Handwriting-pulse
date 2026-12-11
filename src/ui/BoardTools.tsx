import type { ReactNode } from 'react';
import { Image, Modal, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import type { InkTool } from '../capture';

const icons = ['pen', 'eraser', 'undo', 'redo', 'focus', 'unfocus', 'question', 'chat', 'join', 'more',
  'camera', 'cameraOff', 'history', 'export', 'diagnostics', 'family', 'speaker', 'close', 'settings', 'check'] as const;
type Icon = typeof icons[number];
const artwork = require('./art/board-tools.png');
const pine = '#194736';
const ink = '#20332c';

export function BoardIcon({ name, size = 22, color = ink }: { name: Icon; size?: number; color?: string }) {
  const cell = icons.indexOf(name);
  return <View importantForAccessibility="no-hide-descendants" pointerEvents="none"
    style={{ width: size, height: size, overflow: 'hidden' }}>
    <Image source={artwork} resizeMode="stretch" fadeDuration={0}
      style={{ position: 'absolute', left: -(cell % 5) * size, top: -Math.floor(cell / 5) * size,
        width: size * 5, height: size * 4, tintColor: color }} />
  </View>;
}

type ButtonProps = { icon: Icon; label: string; onPress: () => void; text?: string; selected?: boolean;
  primary?: boolean; disabled?: boolean };

export function BoardButton({ icon, label, text, onPress, selected, primary, disabled }: ButtonProps) {
  const color = primary ? '#fff' : selected ? pine : ink;
  return <Pressable accessibilityRole="button" accessibilityLabel={label}
    accessibilityState={{ disabled: !!disabled, selected }} disabled={disabled} onPress={onPress}
    style={({pressed}) => [styles.button, !!text && styles.withText, selected && styles.selected,
      primary && styles.primary, pressed && styles.pressed, disabled && styles.disabled]}>
    <BoardIcon name={icon} color={color} /><Text numberOfLines={1} style={[styles.buttonText, {color}, !text && styles.noText]}>{text}</Text>
  </Pressable>;
}

export const PEN_COLORS = [
  { name: '墨黑', value: '#23352f' }, { name: '靛蓝', value: '#315fb0' },
  { name: '朱红', value: '#b74440' }, { name: '青绿', value: '#197862' },
] as const;
export const PEN_WIDTHS = [
  { name: '细线', value: 2.25 }, { name: '中线', value: 4.5 }, { name: '粗线', value: 7 },
] as const;

type Brush = { color: string; width: number; onColor: (value: string) => void; onWidth: (value: number) => void };

export function BrushOptions({ color, width, onColor, onWidth, stacked = false }: Brush & { stacked?: boolean }) {
  return <View style={stacked ? styles.optionsStack : styles.optionsRow}>
    <View style={styles.optionGroup}>
      {stacked && <Text style={styles.groupTitle}>笔色</Text>}
      <View style={styles.group}>{PEN_COLORS.map(item => {
        const active = item.value === color;
        return <Pressable key={item.name} accessibilityRole="button" accessibilityLabel={item.name}
          accessibilityState={{selected: active}} onPress={() => onColor(item.value)}
          style={({pressed}) => [styles.choice, pressed && styles.pressed]}>
          <View style={[styles.swatchRing, active && { borderColor: item.value }]}>
            <View style={[styles.swatch, { backgroundColor: item.value }]}>{active && <BoardIcon name="check" size={14} color="#fff" />}</View>
          </View>
        </Pressable>;
      })}</View>
    </View>
    {!stacked && <View style={styles.divider} />}
    <View style={styles.optionGroup}>
      {stacked && <Text style={styles.groupTitle}>线宽</Text>}
      <View style={styles.group}>{PEN_WIDTHS.map(item =>
        <Pressable key={item.name} accessibilityRole="button" accessibilityLabel={item.name}
          accessibilityState={{selected: item.value === width}} onPress={() => onWidth(item.value)}
          style={({pressed}) => [styles.choice, pressed && styles.pressed]}>
          <View style={[styles.widthMark, item.value === width && styles.selected]}>
            <View style={{ width: 21, height: item.value, backgroundColor: color, borderRadius: 8 }} />
          </View>
        </Pressable>
      )}</View>
    </View>
  </View>;
}

type DockProps = Brush & { tool: InkTool; onTool: (tool: InkTool) => void; wide: boolean; focused: boolean;
  onFocus: () => void; onSettings: () => void; undo: () => void; redo: () => void; canUndo: boolean; canRedo: boolean };

export function ToolDock(props: DockProps) {
  const { wide, tool, focused } = props;
  return <View style={styles.dock}>
    <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.dockScroll}>
      <View style={styles.group}>
        <BoardButton icon="pen" label="笔" text={wide ? '笔' : undefined} selected={tool === 'pen'} onPress={() => props.onTool('pen')} />
        <BoardButton icon="eraser" label="橡皮" text={wide ? '橡皮' : undefined} selected={tool === 'eraser'} onPress={() => props.onTool('eraser')} />
      </View>
      <View style={styles.divider} />
      {wide ? <BrushOptions {...props} /> : <BoardButton icon="settings" label="画笔设置" onPress={props.onSettings} />}
      <View style={styles.divider} />
      <View style={styles.group}>
        <BoardButton icon="undo" label="撤销" disabled={!props.canUndo} onPress={props.undo} />
        <BoardButton icon="redo" label="重做" disabled={!props.canRedo} onPress={props.redo} />
      </View>
      <View style={styles.spacer} />
      <BoardButton icon={focused ? 'unfocus' : 'focus'} label={focused ? '退出专注' : '专注书写'}
        text={wide ? (focused ? '退出专注' : '专注') : undefined} selected={focused} onPress={props.onFocus} />
    </ScrollView>
  </View>;
}

export function BoardPanel({title, onClose, children, sharingControl}: {
  title: string; onClose: () => void; children: ReactNode; sharingControl?: ReactNode;
}) {
  return <Modal transparent onRequestClose={onClose} statusBarTranslucent navigationBarTranslucent>
    <View style={styles.scrim}>
      <Pressable accessible={false} onPress={onClose} style={StyleSheet.absoluteFill} />
      <SafeAreaView edges={['top','bottom','right']} style={styles.panel} accessibilityViewIsModal>
        <View style={styles.panelHead}><Text accessibilityRole="header" style={styles.panelTitle}>{title}</Text>
          <BoardButton icon="close" label="返回画布" onPress={onClose} /></View>
        <ScrollView contentContainerStyle={styles.panelBody}>{sharingControl}{children}</ScrollView>
      </SafeAreaView>
    </View>
  </Modal>;
}

export function MenuAction({ icon, label, onPress, disabled }: ButtonProps) {
  return <Pressable accessibilityRole="button" accessibilityLabel={label} disabled={disabled}
    accessibilityState={{disabled: !!disabled}} onPress={onPress}
    style={({pressed}) => [styles.menuAction, pressed && styles.selected, disabled && styles.disabled]}>
    <View style={styles.menuIcon}><BoardIcon name={icon} color={pine} size={21} /></View>
    <Text style={styles.menuText}>{label}</Text>
  </Pressable>;
}

const styles = StyleSheet.create({
  button: { minHeight: 46, minWidth: 46, paddingHorizontal: 7, borderRadius: 10, flexDirection: 'row', alignItems: 'center', justifyContent: 'center' },
  withText: {paddingHorizontal: 13, gap: 6}, buttonText: {fontSize: 14, fontWeight: '600'}, noText: {display: 'none'},
  selected: {backgroundColor: '#e1eddc'}, primary: {backgroundColor: pine}, pressed: {opacity: 0.62}, disabled: {opacity: 0.30},
  dock: {backgroundColor: '#fff', borderTopWidth: 1, borderColor: '#dce2d8'},
  dockScroll: {flexGrow: 1, flexDirection: 'row', alignItems: 'center', paddingVertical: 5, paddingHorizontal: 8, gap: 4},
  group: {flexDirection: 'row', alignItems: 'center'}, divider: {width: 1, height: 24, backgroundColor: '#d9dfd6', marginHorizontal: 4},
  spacer: {flex: 1}, choice: {minWidth: 44, minHeight: 46, justifyContent: 'center', alignItems: 'center', borderRadius: 9},
  optionsRow: {flexDirection: 'row', alignItems: 'center', gap: 3}, optionsStack: {gap: 14}, optionGroup: {gap: 4},
  groupTitle: {color: '#516459', fontSize: 14, fontWeight: '600'},
  swatchRing: {width: 31, height: 31, borderRadius: 16, borderWidth: 1.6, borderColor: 'transparent', alignItems: 'center', justifyContent: 'center'},
  swatch: {width: 22, height: 22, borderRadius: 11, alignItems: 'center', justifyContent: 'center'},
  widthMark: {width: 35, height: 30, borderRadius: 8, alignItems: 'center', justifyContent: 'center'},
  scrim: {flex: 1, alignItems: 'flex-end', backgroundColor: 'rgba(18,35,28,0.26)'},
  panel: {flex: 1, width: '90%', maxWidth: 360, backgroundColor: '#fcfdf9'},
  panelHead: {minHeight: 72, flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', paddingHorizontal: 16,
    borderBottomWidth: 1, borderColor: '#dfe4da'},
  panelTitle: {fontWeight: '700', fontSize: 21, color: ink}, panelBody: {padding: 14, gap: 5},
  menuAction: {minHeight: 54, flexDirection: 'row', gap: 13, alignItems: 'center', paddingHorizontal: 6, borderRadius: 9},
  menuIcon: {backgroundColor: '#eaf1e6', width: 35, height: 35, borderRadius: 10, alignItems: 'center', justifyContent: 'center'},
  menuText: {color: ink, fontWeight: '600', fontSize: 16},
});
