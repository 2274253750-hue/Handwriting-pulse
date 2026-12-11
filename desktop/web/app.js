'use strict';

const byId = (id) => document.getElementById(id);
const levels = {1: '思路提醒', 2: '下一步建议', 3: '解题思路'};
const types = {pause_erase: '停顿后涂改', speed_drop: '书写速度骤降'};
const pages = {classroom: '课堂实况', assessment: '学习评测', teachers: '老师管理', families: '陪伴家人', settings: '连接设置'};
const timeFormat = new Intl.DateTimeFormat('zh-CN', {hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false});
const emptyPaper = byId('paper').firstElementChild;
let state = {events: [], profiles: [], teacher: null};
let selectedEvent = null;
let editingId = null;
let profileAction = 0;
let refreshRunning = false;
let lastView = '';
let lastProfiles = '';
let directory = 'profiles';
let pageName = 'classroom';
let lastChats = '';
let lastCareRecords = '';
let followChat = null;
const isFamily = () => directory === 'families';
const roleName = () => isFamily() ? '家人' : '老师';
const profileRows = () => (isFamily() ? state.families : state.profiles) || [];
const selectedProfile = () => isFamily() ? state.companion?.family : state.teacher;
const eventKey = (event) => JSON.stringify([event.sessionId, event.eventId]);

function node(tag, text, css) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (css) element.className = css;
  return element;
}

async function api(path, body, readTimeout = 3000) {
  let response;
  try {
    response = await fetch('/api/' + path, body === undefined ? {cache: 'no-store', signal: AbortSignal.timeout(readTimeout)} : {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    });
  } catch {
    throw new Error('教师端连接中断，请重新打开教师端。');
  }
  let data;
  try { data = await response.json(); } catch { throw new Error('教师端响应异常，请重新检测连接。'); }
  if (!response.ok) throw new Error(data.error || '操作未完成，请重试。');
  return data;
}

function renderEvents(force = false) {
  const key = JSON.stringify([state.events, selectedEvent]);
  if (!force && lastView === key) return;
  lastView = key;
  const current = state.events.find(row => eventKey(row) === selectedEvent) || state.events[0];
  const list = byId('event-list');
  const focusKey = document.activeElement?.dataset?.eventKey;
  list.replaceChildren();
  byId('event-count').textContent = state.events.length + ' 次';
  if (!current) list.append(node('p', '本次课堂还没有卡壳记录。', 'placeholder'));
  for (const event of state.events) {
    const button = node('button', undefined, 'event');
    const id = eventKey(event);
    button.dataset.eventKey = id;
    button.setAttribute('aria-pressed', String(event === current));
    button.append(node('strong', types[event.type] || '书写事件'),
      node('small', timeFormat.format(new Date(event.at)) + ' · ' + (event.durationMs / 1000).toFixed(1) + ' 秒'));
    button.onclick = () => { selectedEvent = event === state.events[0] ? null : id; renderEvents(); };
    list.append(button);
    if (focusKey === id) button.focus({preventScroll: true});
  }
  const paper = byId('paper');
  const hints = byId('hints');
  hints.replaceChildren();
  byId('question-block').hidden = !current;
  byId('draft-time').textContent = current ? timeFormat.format(new Date(current.at)) : '';
  if (!current) {
    paper.replaceChildren(emptyPaper);
    hints.append(node('p', '触发后自动同步到电脑和平板。', 'placeholder'));
    return;
  }
  byId('question').textContent = current.question || '学生未填写题干。';
  if (current.hasImage) {
    const src = '/api/image?' + new URLSearchParams({sessionId: current.sessionId, eventId: current.eventId});
    if (paper.firstElementChild?.getAttribute('src') !== src) {
      const image = node('img');
      image.alt = '学生在本次卡壳时的手写草稿';
      image.src = src;
      image.onerror = () => paper.replaceChildren(node('p', '这张草稿暂时无法显示。', 'placeholder'));
      paper.replaceChildren(image);
    }
  } else {
    paper.replaceChildren(node('p', '本次事件没有可显示的草稿。', 'placeholder'));
  }
  for (const hint of current.hints) {
    const card = node('div', undefined, 'hint');
    const source = hint.status === 'loading' ? '正在生成' : hint.source === 'teacher' ? '人工智能提示 · ' + hint.teacher + '风格' : '本地提示';
    card.append(node('small', (levels[hint.level] || '提示') + '　' + source),
      node('p', hint.status === 'loading' ? '正在结合草稿准备提示…' : hint.text, 'hint-text'));
    hints.append(card);
  }
}

function renderProfiles(force = false) {
  const key = JSON.stringify([directory, profileRows(), selectedProfile()?.id, editingId]);
  if (!force && key === lastProfiles) return;
  lastProfiles = key;
  const list = byId('profile-list');
  list.replaceChildren();
  for (const profile of profileRows()) {
    const item = node('button', undefined, 'profile-item');
    item.setAttribute('aria-pressed', String(profile.id === editingId));
    const top = node('div', undefined, 'profile-top');
    top.append(node('strong', profile.name));
    if (profile.id === selectedProfile()?.id) top.append(node('span', '使用中'));
    item.append(top, node('small', (profile.example ? '虚构示例' : '自定义') + roleName()));
    item.onclick = () => openProfile(profile);
    list.append(item);
  }
}

function formMessage(text) { byId('form-message').textContent = text; }
function busy(value) {
  for (const id of ['generate', 'save-profile', 'choose-profile']) byId(id).disabled = value;
}
function openProfile(profile = null) {
  profileAction++;
  busy(false);
  editingId = profile?.id || null;
  byId('editor-heading').textContent = (profile ? '' : '创建') + roleName() + '画像';
  byId('list-heading').textContent = '我的' + roleName();
  document.querySelector('[for=profile-name]').textContent = roleName() + '称呼';
  byId('profile-name').placeholder = isFamily() ? '例如：外婆' : '例如：陈老师';
  document.querySelector('[for=materials]').textContent = isFamily() ? '安慰和鼓励的原话' : '教学材料';
  byId('materials').placeholder = isFamily() ? '粘贴家人平时安慰孩子的话。' : '粘贴老师平时的鼓励、课堂问答或讲题示例。';
  document.querySelector('[for=work]').textContent = isFamily() ? '陪伴方式' : '教学方法';
  byId('family-phrase').hidden = !isFamily();
  byId('phrase').value = profile?.phrase || '';
  byId('choose-profile').textContent = '使用这位' + roleName();
  byId('profile-name').value = profile?.name || '';
  byId('materials').value = '';
  byId('work').value = profile?.work || '';
  byId('persona').value = profile?.persona || '';
  byId('preview').hidden = !profile;
  byId('choose-profile').hidden = !profile;
  formMessage(profile?.example ? '这是一位虚构的示例' + roleName() + '。' : '');
  renderProfiles(true);
}

byId('generate').onclick = async () => {
  const name = byId('profile-name').value.trim(), materials = byId('materials').value.trim();
  if (!name || !materials) { formMessage('请填写' + roleName() + '称呼并粘贴一段原话。'); return; }
  const action = ++profileAction;
  busy(true); formMessage('正在本机分析材料和表达习惯…');
  try {
    const preview = await api(directory + '/preview', {name, materials});
    if (action !== profileAction) return;
    byId('work').value = preview.work; byId('persona').value = preview.persona;
    byId('phrase').value = preview.phrase || '';
    byId('preview').hidden = false; byId('choose-profile').hidden = !editingId;
    formMessage('画像已生成。可以修改下面的内容，然后保存。');
  } catch (err) { if (action === profileAction) formMessage(err.message); }
  finally { if (action === profileAction) busy(false); }
};

async function saveProfile(select) {
  const name = byId('profile-name').value.trim(), work = byId('work').value.trim(), persona = byId('persona').value.trim();
  const phrase = byId('phrase').value.trim();
  if (!name || !work || !persona || (isFamily() && !phrase)) { formMessage('请填全画像内容后再保存。'); return; }
  const action = ++profileAction;
  busy(true); formMessage('正在保存…');
  try {
    const previous = profileRows().find(p => p.id === editingId);
    const unchanged = previous && previous.name === name && previous.work === work && previous.persona === persona && (!isFamily() || phrase === previous.phrase);
    const payload = {id: editingId || undefined, name, work, persona};
    if (isFamily()) payload.phrase = phrase;
    const {profile} = unchanged ? {profile: previous} : await api(directory + '/save', payload);
    if (action !== profileAction) return;
    editingId = profile.id;
    if (select) await api(directory + '/select', {id: profile.id});
    if (action !== profileAction) return;
    byId('choose-profile').hidden = false;
    formMessage(select ? '已使用' + profile.name + '。' : '画像已保存。');
    await refresh();
  } catch (err) { if (action === profileAction) formMessage(err.message); }
  finally { if (action === profileAction) busy(false); }
}
byId('teacher-form').onsubmit = event => { event.preventDefault(); void saveProfile(false); };
byId('choose-profile').onclick = () => void saveProfile(true);
byId('new-profile').onclick = () => { openProfile(); byId('profile-name').focus(); };

function renderHealth() {
  for (const [prefix, item, success, failure] of [
    ['usb', state.usb, '已连接', '等待连接'], ['model', state.ollama, '可用', '暂不可用'],
  ]) {
    byId(prefix + '-dot').classList.toggle('ok', item.ok);
    byId(prefix + '-state').textContent = item.ok ? success : failure;
    byId(prefix + '-message').textContent = item.message;
  }
  byId('model-id').textContent = state.ollama.model || 'qwen3-vl:8b-instruct-q4_K_M';
  byId('family-model-message').textContent = state.ollama.companion?.message || '正在检测';
  byId('family-model-id').textContent = state.ollama.companion?.model || '';
  byId('active-name').textContent = state.teacher?.name || '尚未选择';
}

function picture(id, url, alt, waiting) {
  const tile = byId(id);
  if (!url) {
    tile.querySelector('img')?.removeAttribute('src');
    if (tile.textContent !== waiting) tile.replaceChildren(node('p', waiting, 'placeholder'));
    return;
  }
  if (tile.firstElementChild?.getAttribute('src') === url) return;
  const image = node('img');
  image.alt = alt;
  image.onerror = () => {
    if (image.isConnected) tile.replaceChildren(node('p', waiting, 'placeholder'));
  };
  tile.replaceChildren(image);
  image.src = url;
}

function textIfChanged(id, text) {
  const el = byId(id);
  if (el.textContent !== text) el.textContent = text;
}

const liveInk = createLiveInk(byId('ink-canvas'), renderSharing);
let serviceReady = false;
let expressionTimer;

function renderExpression(expression) {
  clearTimeout(expressionTimer);
  const status = byId('expression-status');
  const remaining = expression ? expression.expiresAt - Date.now() : 0;
  status.hidden = !(remaining > 0);
  textIfChanged('expression-status', status.hidden ? '' : '可见动作 · ' + expression.display);
  status.title = status.hidden ? '' : (expression.model_version || '');
  if (!status.hidden) expressionTimer = setTimeout(() => renderExpression(null), remaining);
}

function renderSharing(live, hasCanvas) {
  const visible = serviceReady && pageName === 'classroom' && !document.hidden;
  const sharing = visible ? state.companion : null;
  const legacy = !live?.active && !state.live?.active && sharing?.active && state.usb?.ok;
  const legacyQuery = legacy ? '?shareId=' + encodeURIComponent(sharing.shareId) : '';
  const cameraUrl = live?.active && live.cameraActive && live.cameraId
    ? '/api/live/camera?shareId=' + encodeURIComponent(live.cameraId)
    : legacy ? '/api/companion/live' + legacyQuery : null;
  const question = live?.active ? live.question : legacy ? sharing.question : '';
  byId('live-question').hidden = !question;
  textIfChanged('live-question', question || '');
  const photoUrl = visible && live?.active && live.questionPhotoVersion
    ? '/api/live/question-image?' + new URLSearchParams({shareId: live.shareId, v: String(live.questionPhotoVersion)}) : '';
  const photoPanel = byId('live-question-photo');
  const photo = byId('live-question-photo-img');
  if ((photo.getAttribute('src') || '') !== photoUrl) {
    if (photoUrl) photo.setAttribute('src', photoUrl);
    else photo.removeAttribute('src');
    photoPanel.open = false;
  }
  photoPanel.hidden = !photoUrl;
  textIfChanged('share-status', cameraUrl ? '共享中' : '未共享');
  textIfChanged('ink-status', live?.active ? (hasCanvas ? '同步中' : '正在接收画布') : legacy ? '陪伴共享中' : '等待学生进入课堂');
  picture('live-frame', cameraUrl, '平板前置摄像头实时画面', '等待平板开启摄像头');
  const expression = state.expression;
  const matchingExpression = visible && state.usb?.ok && live?.active && live.cameraActive && sharing?.active
    && expression?.shareId === live.shareId && expression.cameraId === live.cameraId
    && expression.companionShareId === sharing.shareId;
  renderExpression(matchingExpression ? expression : null);
  byId('live-draft').hidden = hasCanvas;
  const draftUrl = legacy && sharing.draftVersion ? '/api/companion/draft' + legacyQuery + '&v=' + sharing.draftVersion : null;
  picture('live-draft', draftUrl, '学生此刻的草稿', live?.active || legacy ? '正在接收画布…' : '在 USB 平板上点「进入课堂」开始共享笔迹。');
  const care = byId('care-message');
  care.hidden = !sharing?.care;
  textIfChanged('care-message', sharing?.care ? '人工智能关怀 · ' + sharing.care.family + '风格　' + sharing.care.text : '');
}

function renderCompanion() {
  if (serviceReady && pageName === 'classroom' && !document.hidden) {
    liveInk.start();
    liveInk.refresh();
  } else {
    liveInk.stop();
  }
}

function renderChats() {
  const chats = state.chats || [];
  const key = JSON.stringify([chats, followChat]);
  if (key === lastChats) return;
  lastChats = key;
  byId('chat-count').textContent = String(chats.length);
  const picker = byId('chat-picker');
  const current = chats.find(chat => chat.id === followChat) || chats[0];
  picker.replaceChildren();
  picker.disabled = chats.length < 2;
  for (const chat of chats) {
    const opener = chat.question || chat.messages.find(m => m.role === 'user')?.text || '自由提问';
    const option = node('option', chat.teacher + ' · ' + opener.slice(0, 28));
    option.value = chat.id; option.selected = chat === current; picker.append(option);
  }
  const feed = byId('chat-messages');
  feed.replaceChildren();
  byId('chat-question').textContent = current?.question ? '题干　' + current.question : '';
  if (!current) {
    feed.append(node('p', '学生在平板点「问问老师」并发送问题后，对话会出现在这里。', 'placeholder'));
    return;
  }
  for (const message of current.messages) {
    const isStudent = message.role === 'user';
    const row = node('div', undefined, isStudent ? 'chat-turn student' : 'chat-turn');
    row.append(node('strong', isStudent ? '学生' : '人工智能老师 · ' + current.teacher),
      node('p', message.text || (message.status === 'error' || message.status === 'failed' ? '未能回答，学生可重新发送。' : '正在准备回复…')));
    if (isStudent && message.status === 'loading') row.append(node('small', '老师正在准备回复…'));
    if (isStudent && message.status === 'failed') row.append(node('small', '回复未送达，学生可在平板重新发送。'));
    feed.append(row);
  }
}
byId('chat-picker').onchange = e => { followChat = e.target.value; renderChats(); };
function renderCareRecords(records) {
  const key = JSON.stringify(records);
  if (key === lastCareRecords) return;
  lastCareRecords = key;
  byId('care-count').textContent = String(records.length);
  const list = byId('care-records');
  list.replaceChildren();
  if (!records.length) list.append(node('p', '本堂还没有陪伴记录。', 'placeholder'));
  for (const item of [...records].reverse()) {
    const entry = node('div', undefined, 'chat-turn');
    const source = item.source === 'student' ? '学生自述' : '模型推测';
    entry.append(node('strong', timeFormat.format(new Date(item.at)) + ' · ' + source),
      node('p', item.state));
    if (item.evidence) entry.append(node('p', item.evidence, 'muted'));
    if (item.text) {
      entry.append(node('p', item.family + '风格 · ' + item.text),
        node('small', item.opened ? '学生已展开对话' : '学生尚未展开'));
    }
    list.append(entry);
  }
}
function showClassPanel(active) {
  for (const [key, panel] of [['ink', 'ink-columns'], ['chats', 'chat-panel'], ['care', 'care-panel']]) {
    byId(panel).hidden = key !== active;
    byId('show-' + key).setAttribute('aria-pressed', String(key === active));
  }
}
for (const key of ['ink', 'chats', 'care']) byId('show-' + key).onclick = () => showClassPanel(key);
document.addEventListener('visibilitychange', () => { renderCompanion(); if (!document.hidden) void refresh(); });
window.addEventListener('pagehide', () => liveInk.stop());

async function refresh() {
  if (refreshRunning) return;
  refreshRunning = true;
  try {
    state = await api('state');
    serviceReady = true;
    byId('banner').hidden = true;
    byId('service-dot').classList.add('ok'); byId('service-note').textContent = '本机服务运行中';
    renderHealth(); renderEvents(); renderProfiles(); renderChats(); renderCompanion();
    renderCareRecords(state.live?.companionRecords || []);
  } catch (err) {
    byId('banner').textContent = err.message; byId('banner').hidden = false;
    byId('service-dot').classList.remove('ok'); byId('service-note').textContent = '教师端未连接';
    serviceReady = false;
    renderCareRecords([]);
    liveInk.stop(); byId('share-status').textContent = '教师端未连接';
  } finally { refreshRunning = false; }
}
byId('recheck').onclick = async () => {
  const button = byId('recheck'); button.disabled = true; button.textContent = '正在检测…';
  try { await api('check', {}); await refresh(); }
  catch (err) { byId('banner').textContent = err.message; byId('banner').hidden = false; }
  finally { button.disabled = false; button.textContent = '重新检测'; }
};
for (const button of document.querySelectorAll('nav button')) button.onclick = () => {
  const page = button.dataset.page;
  pageName = page;
  for (const key of ['classroom','assessment','teachers','settings']) byId(key).hidden = (page === 'families' ? 'teachers' : page) !== key;
  window.dispatchEvent(new CustomEvent('teacher-page', {detail: page}));
  if (['teachers','families'].includes(page)) {
    const next = page === 'families' ? 'families' : 'profiles';
    if (directory !== next) { directory = next; openProfile(); }
  }
  renderCompanion();
  for (const other of document.querySelectorAll('nav button')) other.removeAttribute('aria-current');
  button.setAttribute('aria-current', 'page'); byId('page-title').textContent = pages[page];
  document.title = pages[page] + ' · 笔迹脉搏教师端';
};
byId('date').textContent = new Intl.DateTimeFormat('zh-CN', {month: 'long', day: 'numeric', weekday: 'long'}).format(new Date());
void refresh(); setInterval(refresh, 1500);
