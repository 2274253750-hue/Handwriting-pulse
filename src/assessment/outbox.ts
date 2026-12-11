import * as FileSystem from 'expo-file-system/legacy';
import {deviceRequest, DeviceHttpError} from '../classroom/device';
import {deliverFrozen, serializeSubmission, type Inbox, type Receipt, type Submission} from './model';

type State = 'pending' | 'received' | 'review';
export type QueueRow = {id: string; state: State};
export const inboxRequest = () => deviceRequest<Inbox>('assessment/inbox');
const listeners = new Set<() => void>();
export function onQueueChange(fn: () => void) { listeners.add(fn); return () => { listeners.delete(fn); }; }
function notify() { for (const fn of listeners) fn(); }

function directory(state: State) {
  if (!FileSystem.documentDirectory) throw new Error('无法打开本地作答目录。');
  return FileSystem.documentDirectory + 'assessment-v1/' + state + '/';
}
async function ensure(state: State) {
  const dir = directory(state);
  await FileSystem.makeDirectoryAsync(dir, {intermediates: true});
  return dir;
}
const safeId = /^[a-z0-9-]{1,100}$/i;
function file(id: string, state: State) {
  if (!safeId.test(id)) throw new Error('作答编号无效。');
  return directory(state) + id + '.json';
}
async function list(state: State): Promise<QueueRow[]> {
  const dir = await ensure(state);
  return (await FileSystem.readDirectoryAsync(dir)).filter(name => name.endsWith('.json') && safeId.test(name.slice(0, -5)))
    .map(name => ({id: name.slice(0, -5), state}));
}
export async function queueRows() {
  const groups = await Promise.all((['pending', 'review', 'received'] as const).map(list));
  return groups.flat().sort((a, b) => b.id.localeCompare(a.id));
}
export async function hasQueuedTask(site: string, student: string, task: string) {
  for (const row of (await queueRows()).filter(r => r.state !== 'received')) {
    const location = file(row.id, row.state);
    try {
      const body = JSON.parse(await FileSystem.readAsStringAsync(location)) as Submission;
      if (body.siteId === site && body.studentId === student && body.taskId === task) return true;
    } catch (error) {
      if ((await FileSystem.getInfoAsync(location)).exists) throw error;
    }
  }
  return false;
}
export async function saveFrozen(packet: Submission) {
  const body = serializeSubmission(packet);
  await ensure('pending');
  const to = file(packet.attemptId, 'pending');
  if ((await FileSystem.getInfoAsync(to)).exists) {
    if (await FileSystem.readAsStringAsync(to) !== body) throw new Error('该编号已有不同的已封存作答，请检查提交记录。');
    return;
  }
  const temp = to + '.part';
  await FileSystem.writeAsStringAsync(temp, body);
  await FileSystem.moveAsync({from: temp, to});
  notify();
}
const held = new Map<string, string>();
export const reviewReason = (id: string) => held.get(id) || '教师端未接收，请核对绑定或材料后再重试。';
async function move(id: string, from: State, to: State) {
  await ensure(to);
  await FileSystem.moveAsync({from: file(id, from), to: file(id, to)});
  notify();
}
export async function retryHeld(id: string) {
  await move(id, 'review', 'pending');
  held.delete(id);
}
let transfer: Promise<string> | null = null;
async function transferPending() {
  const pending = await list('pending');
  if (!pending.length) return '';
  const inbox = await inboxRequest();
  let note = '';
  for (const {id} of pending) {
    let packet: Submission;
    try { packet = JSON.parse(await FileSystem.readAsStringAsync(file(id, 'pending'))); }
    catch { note = '本地材料读取失败，已保留原文件。'; continue; }
    try {
      const delivered = await deliverFrozen(packet, inbox.siteId,
        body => deviceRequest<Receipt>('assessment/submit', body, 45000));
      if (!delivered) { note = '仍有作答等待原教师电脑。'; continue; }
      await move(id, 'pending', 'received');
    } catch (error) {
      if (error instanceof DeviceHttpError && [400, 403, 404, 409, 413, 422].includes(error.status)) {
        held.set(id, error.message);
        await move(id, 'pending', 'review');
        note = error.message;
        continue;
      }
      throw error;
    }
  }
  return note;
}
export function syncPending() {
  if (!transfer) transfer = transferPending().finally(() => { transfer = null; notify(); });
  return transfer;
}
