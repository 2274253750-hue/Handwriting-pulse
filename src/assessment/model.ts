export type Mode = 'independent' | 'assisted';
export type Task = {id: string; studentId: string; question: string; goalId: string; phase: string;
  mode: Mode; criteria: string; metrics: string[]};
export type Inbox = {siteId: string; student: {id: string; name: string} | null; tasks: Task[]};
export type Evidence = {seq: number; kind: 'hint' | 'question' | 'reply' | 'action'; text: string; source: string; image?: string};
export type Attempt = {siteId: string; studentId: string; taskId: string | null; attemptId: string; mode: Mode;
  question: string; questionImage?: string; startedAt: number};
export type Submission = Attempt & {submittedAt: number; finalImage: string; method: string; reflection: string;
  events: Evidence[]; helpComplete: boolean};
export type Receipt = {attemptId: string; status: string};
export const MAX_PACKET_BYTES = 32 * 1024 * 1024;

export function startAttempt(inbox: Inbox, task: Task | null, id: string, mode: Mode, now: number): Attempt {
  if (!inbox.siteId || !inbox.student) throw new Error('请先在教师端绑定这台平板的学生。');
  if (task && task.studentId !== inbox.student.id) throw new Error('任务归属已变化，请刷新列表。');
  return {siteId: inbox.siteId, studentId: inbox.student.id, taskId: task?.id ?? null, attemptId: id,
    mode: task?.mode ?? mode, question: task?.question ?? '', startedAt: now};
}

export function serializeSubmission(packet: Submission): string {
  if (!packet.question.trim() && !packet.questionImage) throw new Error('请填写题干或选择题图后提交。');
  const body = JSON.stringify(packet);
  // Base64 accounts for most bytes. Count the remaining UTF-8 bytes without another image-sized allocation.
  let bytes = body.length;
  for (let i = 0; i < body.length; i++) {
    const unit = body.charCodeAt(i);
    if (unit >= 0xd800 && unit <= 0xdbff && i + 1 < body.length) { bytes += 2; i++; }
    else if (unit >= 0x800) bytes += 2;
    else if (unit >= 0x80) bytes++;
  }
  if (bytes > MAX_PACKET_BYTES) throw new Error('本次材料超过 32 MiB，无法提交。可缩小题图后重试。');
  return body;
}

export function validateReceipt(packet: Attempt, receipt: Receipt) {
  if (receipt?.status !== 'received' || receipt.attemptId !== packet.attemptId) {
    throw new Error('教师端回执与本次作答不匹配，本机已保留待同步材料。');
  }
}

export async function deliverFrozen(packet: Submission, siteId: string, send: (packet: Submission) => Promise<Receipt>) {
  if (packet.siteId !== siteId) return false;
  validateReceipt(packet, await send(packet));
  return true;
}

// Reserve the order at the moment a step is observed, before capturing its optional image.
export class EvidenceLog {
  private seen = new Set<string>();
  private rows: Evidence[] = [];
  private captures: Promise<void>[] = [];
  private frozen = false;

  add(key: string, kind: Evidence['kind'], text: string, source: string, capture?: () => Promise<string | null>) {
    if (this.frozen || !text.trim() || this.seen.has(key)) return;
    this.seen.add(key);
    const row: Evidence = {seq: this.rows.length + 1, kind, text, source};
    this.rows.push(row);
    if (capture) {
      this.captures.push(capture().then(image => { if (image) row.image = image; })
        .catch(() => { row.source += '（此时草稿图未取得）'; }));
    }
  }

  async freeze(): Promise<Evidence[]> {
    this.frozen = true;
    await Promise.all(this.captures);
    return this.rows.map(row => ({...row}));
  }

  resume() { this.frozen = false; }
}
