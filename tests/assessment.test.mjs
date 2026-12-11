import assert from 'node:assert/strict';
import test from 'node:test';
import {deliverFrozen, EvidenceLog, serializeSubmission, startAttempt} from '../src/assessment/model.ts';

const inbox = {siteId: 'school', student: {id: 'original', name: '学生甲'}, tasks: []};
const task = {id: 'task', studentId: 'original', question: '计算 3x + 6 = 18', mode: 'independent'};
const packet = {...startAttempt(inbox, task, 'a', 'assisted', 100), submittedAt: 101,
  finalImage: '', method: 'x=4', reflection: '', events: [], helpComplete: true};

test('an assignment keeps its original owner and required mode; image-only custom work can submit', () => {
  assert.equal(packet.mode, 'independent');
  assert.throws(() => startAttempt({...inbox, student: null}, task, 'b', 'assisted', 100), /绑定/);
  assert.throws(() => startAttempt(inbox, {...task, studentId: 'other'}, 'b', 'assisted', 100), /归属/);
  const custom = {...packet, ...startAttempt(inbox, null, 'b', 'assisted', 100)};
  assert.throws(() => serializeSubmission(custom), /题干/);
  assert.equal(JSON.parse(serializeSubmission({...custom, questionImage: 'jpeg'})).taskId, null);
});

test('retry after a lost receipt reuses the frozen bytes and can reach the same site after student rebind', async () => {
  const serialized = serializeSubmission(packet), sent = [];
  const send = async body => {
    sent.push(JSON.stringify(body));
    if (sent.length === 1) throw Error('USB disconnected after receive');
    return {status: 'received', attemptId: 'a'};
  };
  assert.equal(await deliverFrozen(JSON.parse(serialized), 'wrong-school', send), false);
  assert.equal(sent.length, 0);
  await assert.rejects(deliverFrozen(JSON.parse(serialized), inbox.siteId, send), /disconnect/);
  assert.equal(await deliverFrozen(JSON.parse(serialized), inbox.siteId, send), true);
  assert.deepEqual(sent, [serialized, serialized]);
  await assert.rejects(deliverFrozen(packet, inbox.siteId, async () => ({status: 'received', attemptId: 'other'})), /回执/);
});

test('evidence order reflects student actions and display, not image completion or repeated layout', async () => {
  const log = new EvidenceLog();
  let finish;
  log.add('q', 'question', '两边需同时减去6吗？', '点击发送', () => new Promise(resolve => { finish = resolve; }));
  log.add('r', 'reply', '可以检验你的变形。', '展示', async () => 'before');
  log.add('r', 'reply', '可以检验你的变形。', '再次布局');
  const frozen = log.freeze();
  log.add('late', 'hint', '不再收录', '已交卷');
  finish('original');
  const rows = await frozen;
  assert.deepEqual(rows.map(row => [row.seq, row.kind, row.image]), [[1, 'question', 'original'], [2, 'reply', 'before']]);
  log.resume();
  log.add('new', 'action', '继续检验', '学生记录');
  assert.equal((await log.freeze()).length, 3);
  assert.equal(rows.length, 2);
});
