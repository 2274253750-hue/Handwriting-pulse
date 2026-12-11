import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { Image, Keyboard, KeyboardAvoidingView, Modal, Platform, Pressable, ScrollView, StyleSheet, Text, TextInput, View, useWindowDimensions } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { companionNative, deviceRequest, type QuestionImage } from '../classroom/device';
import { ActionButton } from './Controls';

const LIMIT = 16000;
type Props = { question: string; photo: QuestionImage | null; onSave: (value: string, photo: QuestionImage | null) => void;
  onClose: () => void; sharingControl?: ReactNode };

export function QuestionEditor({ question, photo, onSave, onClose, sharingControl }: Props) {
  const [draft, setDraft] = useState(question);
  const [selected, setSelected] = useState(photo);
  const [expanded, setExpanded] = useState(false);
  const [pending, setPending] = useState<'pick' | 'read' | null>(null);
  const [candidate, setCandidate] = useState('');
  const [notice, setNotice] = useState('');
  const revision = useRef(0);
  const alive = useRef(true);
  const pickerOpen = useRef(false);
  const request = useRef<AbortController | null>(null);
  const {height} = useWindowDimensions();
  const imageSource = useMemo(() => selected ? {uri: 'data:image/jpeg;base64,' + selected.image} : undefined, [selected]);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; request.current?.abort(); };
  }, []);

  function edit(value: string) {
    revision.current++;
    setDraft(value);
  }
  function cancelRead() {
    request.current?.abort();
    request.current = null;
    setPending(null);
  }
  async function pick() {
    if (pickerOpen.current) return;
    if (!companionNative?.pickQuestionImage) { setNotice('请安装新版学生端后选择题目图片。'); return; }
    cancelRead();
    Keyboard.dismiss();
    pickerOpen.current = true;
    setPending('pick');
    try {
      const next = await companionNative.pickQuestionImage();
      if (alive.current && next) {
        setSelected(next); setExpanded(false); setCandidate(''); setNotice('');
      }
    } catch (error) {
      if (alive.current) setNotice(error instanceof Error ? error.message : '图片未能打开，请重新选择。');
    } finally {
      pickerOpen.current = false;
      if (alive.current) setPending(null);
    }
  }
  async function recognize() {
    if (!selected || pickerOpen.current || request.current) return;
    Keyboard.dismiss();
    const controller = new AbortController();
    request.current = controller;
    const before = revision.current;
    setPending('read'); setNotice(''); setCandidate('');
    try {
      const response = await deviceRequest<{text: string}>('questions/recognize', {image: selected.image}, 110_000, controller.signal);
      if (!alive.current || request.current !== controller) return;
      const text = typeof response.text === 'string' ? response.text.trim() : '';
      if (!text || text.length > LIMIT) throw new Error('未获得可用的题干文字。可以换一张清晰图片，或直接输入。');
      if (!draft.trim() && before === revision.current) {
        edit(text); setNotice('已填入识别文字，请对照原图核对题目和公式。');
      } else {
        setCandidate(text);
      }
    } catch (error) {
      if (alive.current && request.current === controller) {
        const message = error instanceof Error ? error.message : '识别失败，可以重新识别或手动输入。';
        setNotice(message.includes('没有找到这项内容') ? '请更新电脑上的教师端至 1.6.0 或更高版本，再点识别文字。' : message);
      }
    } finally {
      if (request.current === controller) { request.current = null; if (alive.current) setPending(null); }
    }
  }
  function useCandidate(append: boolean) {
    const value = append && draft.trim() ? draft.trimEnd() + '\n' + candidate : candidate;
    if (value.length > LIMIT) { setNotice('追加后超过 16000 字，请先缩短现有题干。'); return; }
    edit(value); setCandidate(''); setNotice('已填入识别文字，可以继续校对。');
  }
  function remove() {
    cancelRead(); setSelected(null); setExpanded(false); setCandidate(''); setNotice('');
  }
  return (
    <Modal transparent onRequestClose={onClose} statusBarTranslucent navigationBarTranslucent>
      <SafeAreaView style={styles.backdrop}>
        <KeyboardAvoidingView style={styles.available} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
          <ScrollView keyboardShouldPersistTaps="handled" contentContainerStyle={styles.align}>
            <View style={styles.card} accessibilityViewIsModal>
              <Text accessibilityRole="header" style={styles.heading}>题干</Text>
              {sharingControl}
              <Text style={styles.help}>输入题目，或选择一张题图。图片识别由 USB 连接的教师电脑完成。</Text>
              {sharingControl && <Text style={styles.help}>打开系统选图器会离开白板，返回后可重新进入课堂。</Text>}
              <View style={styles.imageActions}>
                <ActionButton label={selected ? '更换图片' : '选择题目图片'} disabled={pending === 'pick'} onPress={() => { void pick(); }} />
                {selected && <ActionButton label="移除图片" disabled={pending === 'pick'} onPress={remove} />}
              </View>
              {selected && imageSource && <>
                <Pressable accessibilityRole="button" accessibilityLabel={expanded ? '收起题图' : '放大题图'}
                  accessibilityState={{expanded}} onPress={() => setExpanded(!expanded)} style={styles.preview}>
                  <Image source={imageSource} resizeMode="contain" style={{width: '100%', height: expanded ? Math.max(190, height * 0.66) : 132}} />
                </Pressable>
                <View style={styles.imageActions}>
                  <ActionButton primary label={pending === 'read' ? '正在识别…' : '识别文字'} disabled={!!pending}
                    onPress={() => { void recognize(); }} />
                  {pending === 'read' && <ActionButton label="取消识别" onPress={cancelRead} />}
                </View>
              </>}
              {!!candidate && <View style={styles.candidate}>
                <Text style={styles.label}>识别结果</Text><Text selectable style={styles.reading}>{candidate}</Text>
                <View style={styles.imageActions}>
                  <ActionButton label="替换题干" onPress={() => useCandidate(false)} />
                  <ActionButton label="追加到题干" onPress={() => useCandidate(true)} />
                  <ActionButton label="保留现有文字" onPress={() => {setCandidate(''); setNotice('');}} />
                </View>
              </View>}
              {!!notice && <Text accessibilityLiveRegion="polite" style={styles.help}>{notice}</Text>}
              <Text style={styles.label}>题干文字</Text>
              <TextInput accessibilityLabel="题干文本" multiline value={draft} onChangeText={edit} maxLength={LIMIT}
                placeholder="在这里粘贴题目" placeholderTextColor="#667875"
                textAlignVertical="top" style={styles.input} />
              <View style={styles.actions}>
                <ActionButton label="取消" onPress={onClose} />
                <ActionButton label="完成" primary disabled={pending === 'pick' || !!candidate}
                  onPress={() => { Keyboard.dismiss(); onSave(draft.trim(), selected); }} />
              </View>
            </View>
          </ScrollView>
        </KeyboardAvoidingView>
      </SafeAreaView>
    </Modal>
  );
}

const styles = StyleSheet.create({
  backdrop: { flex: 1, backgroundColor: 'rgba(18,35,32,0.30)' }, available: { flex: 1 },
  align: { padding: 12, alignItems: 'center' },
  card: { width: '100%', maxWidth: 620, padding: 16, borderRadius: 10, backgroundColor: '#fff', gap: 10 },
  heading: { fontSize: 19, fontWeight: '700', color: '#203631' },
  help: { color: '#4b605b', fontSize: 14, lineHeight: 21 },
  label: {color: '#294334', fontSize: 15, fontWeight: '600'},
  imageActions: {flexDirection: 'row', alignItems: 'center', flexWrap: 'wrap', gap: 6},
  preview: {borderColor: '#d4dfd3', borderWidth: 1, backgroundColor: '#f6f8f4', borderRadius: 8, overflow: 'hidden'},
  candidate: {backgroundColor: '#edf4eb', borderRadius: 8, padding: 10, gap: 5},
  reading: {fontSize: 15, color: '#203631', lineHeight: 22},
  input: { minHeight: 85, maxHeight: 160, borderRadius: 6, borderWidth: 1, borderColor: '#879b95',
    padding: 10, color: '#1b302a', backgroundColor: '#fcfdfc', fontSize: 16 },
  actions: { flexDirection: 'row', flexWrap: 'wrap', justifyContent: 'flex-end', gap: 8 },
});
