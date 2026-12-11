'use strict';

(() => {
  const el = id => byId('assess-' + id);
  const request = (route, body) => api('assessment/' + route, body, route.startsWith('report?') ? 90000 : 6000);
  const blocks = {
    '知识掌握': {K1:'概念、关系与适用条件', K2:'规则与操作', K3:'结果与题意'},
    '分析问题、解决问题与方法形成': {M1:'分析与表征', M2:'选择并说明策略', M3:'检验与修正', M4:'迁移与适用边界'},
    '面对困难时的调节': {R1:'觉察困难与确定需要', R2:'选择并实施应对行动', R3:'评估效果与调整'},
  };
  const metrics = Object.assign({}, ...Object.values(blocks));
  const scores = {0:'与判据冲突', 1:'部分达到', 2:'完整达到', U:'证据不足', X:'本题没有展示机会'};
  const help = {I:'独立完成', G:'一般提醒', H:'关键方法提示', F:'完整解法或答案', '?':'帮助情况未知'};
  const statuses = {queued:'排队中', running:'正在评判', completed:'已完成', failed:'评判失败', interrupted:'评判中断'};
  const stages = ['日常练习', '前测', '即时后测', '延时测验'];
  const data = {students:[], goals:[], tasks:[], attempts:[], jobs:[]};
  let student = '', goal = '', editId = '', selected = new Set();
  let preview = null, busy = false, active = false, revision = 0, lastState = '', readSeq = 0;
  let openReport = '', reportSeq = 0;

  function labelMode(mode) { return mode === 'independent' ? '独立作答' : mode === 'assisted' ? '允许辅助' : '模式未知'; }
  function choices(select, rows, current, placeholder) {
    select.replaceChildren(new Option(placeholder, ''));
    for (const row of rows) select.add(new Option(row.name, row.id));
    select.value = current;
  }
  function msg(text, error=false) {
    el('notice').textContent = text;
    el('notice').dataset.error = String(error);
  }
  function action(label, fn, css='quiet') {
    const button = node('button', label, css);
    button.type = 'button'; button.onclick = fn;
    return button;
  }
  function hidePreview() {
    revision++; preview = null;
    el('preview-panel').hidden = true; el('preview').replaceChildren();
  }
  function clearReport() {
    openReport = ''; reportSeq++;
    el('report').replaceChildren();
  }
  function resetSelection() {
    selected.clear(); hidePreview(); clearReport();
    el('task-form').hidden = true; editId = '';
  }
  function updateActions() {
    el('add-task').disabled = busy || !student || !goal;
    el('preview-button').disabled = busy || !selected.size;
    el('run').disabled = busy || !preview;
    for (const n of ['student','goal','add-student','add-goal','save-task']) el(n).disabled = busy;
  }
  async function perform(work) {
    if (busy) return;
    busy = true; updateActions();
    try { await work(); } catch (err) { msg(err.message, true); }
    finally { busy = false; updateActions(); }
  }
  function renderLists() {
    choices(el('student'), data.students, student, '选择学生代号');
    choices(el('goal'), data.goals, goal, '选择学习目标');
    const tasks = data.tasks.filter(t => t.studentId === student && t.goalId === goal);
    const taskBox = el('tasks'); taskBox.replaceChildren();
    for (const item of tasks) {
      const row = node('div', undefined, 'assess-item');
      row.append(node('strong', item.question), node('small', [
        item.phase, labelMode(item.mode), (item.metrics || []).join('、'),
        data.attempts.some(a=>a.taskId===item.id) ? '已交卷' : '待交卷',
      ].filter(Boolean).join(' · ')));
      taskBox.append(row);
    }
    if (!tasks.length) taskBox.append(node('p', student && goal ? '这个目标下还没有布置任务。' : '选择学生和学习目标后可布置任务。', 'placeholder'));
    const box = el('material'); box.replaceChildren();
    const attempts = data.attempts.filter(a => a.studentId === student && (!a.goalId || a.goalId === goal));
    const available = new Set(attempts.filter(a=>goal && a.goalId === goal).map(a=>a.id));
    if ([...selected].some(id=>!available.has(id))) {
      selected = new Set([...selected].filter(id=>available.has(id))); hidePreview();
    }
    for (const a of attempts) {
      const line = node('div', undefined, 'assess-item');
      const check = node('input'); check.type = 'checkbox'; check.value = a.id;
      check.checked = selected.has(a.id); check.disabled = !available.has(a.id);
      check.onchange = () => {
        if (check.checked) selected.add(a.id); else selected.delete(a.id);
        hidePreview(); updateActions();
      };
      const label = node('label', undefined, 'assess-check');
      label.append(check, node('strong', a.question || '未填写题目的自由作答'));
      const meta = [a.goalId ? a.phase : '待归类', labelMode(a.mode), formatDate(a.submittedAt)].filter(Boolean);
      line.append(label, node('small', meta.join(' · ')), node('br'));
      const classify = action(a.goalId ? '修改归类' : '归入所选目标', () => showEditor(a));
      classify.disabled = !goal; line.append(classify); box.append(line);
    }
    if (!attempts.length) box.append(node('p', student ? '学生交卷后，在这里选择同一目标的作答。自由作答可先归类。' : '请先选择学生。', 'placeholder'));
    renderRuns(); updateActions();
  }
  function formatDate(value) {
    if (!value) return '';
    const numeric = typeof value === 'number';
    const date = new Date(numeric && value < 1e11 ? value*1000 : value);
    return Number.isNaN(date.getTime()) ? '' : date.toLocaleString('zh-CN', {hour12:false});
  }
  async function load(force=false) {
    const seq = ++readSeq;
    const fresh = await request('state');
    if (seq !== readSeq || !active) return;
    const key = JSON.stringify(fresh);
    if (!force && key === lastState) return;
    lastState = key; Object.assign(data, fresh);
    if (student !== (data.activeStudentId || '')) { student = data.activeStudentId || ''; resetSelection(); }
    if (!data.goals.some(g=>g.id === goal)) goal = data.goals[0]?.id || '';
    renderLists();
  }
  window.addEventListener('teacher-page', event => {
    active = event.detail === 'assessment';
    if (active) load(true).catch(err=>msg(err.message,true));
  });
  setInterval(() => {
    if (active && !busy && !document.hidden) load().catch(err=>msg(err.message,true));
  }, 3200);
  el('refresh').onclick = () => perform(async()=>{ await load(true); msg('材料列表已刷新。'); });
  for (const b of document.querySelectorAll('#assessment [data-close]')) {
    b.onclick = () => { byId(b.dataset.close).hidden = true; };
  }
  for (const [button, form, focus] of [['add-student','student-form','alias'],['add-goal','goal-form','goal-title']]) {
    el(button).onclick = () => { el(form).hidden = false; el(focus).focus(); };
  }
  el('student').onchange = () => perform(async () => {
    const next = el('student').value;
    if (!next) { el('student').value = student; return; }
    try { await request('select', {studentId:next}); await load(true); msg('已切换课堂使用的学生代号。'); }
    catch (err) { el('student').value = student; throw err; }
  });
  el('goal').onchange = () => { goal = el('goal').value; resetSelection(); renderLists(); };
  el('student-form').onsubmit = event => {
    event.preventDefault();
    void perform(async()=>{
      const result = await request('student', {name:el('alias').value.trim()});
      await request('select', {studentId:result.id});
      el('student-form').reset(); el('student-form').hidden = true;
      await load(true); msg('学生已保存并选用。');
    });
  };
  el('goal-form').onsubmit = event => {
    event.preventDefault();
    void perform(async()=>{
      const result = await request('goal',{name:el('goal-title').value.trim()});
      goal = result.id; resetSelection(); el('goal-form').reset(); el('goal-form').hidden = true;
      await load(true); msg('学习目标已保存。');
    });
  };
  for (const phase of stages) el('stage').add(new Option(phase,phase));
  for (const [code, name] of Object.entries(metrics)) {
    const box = node('input'); box.type = 'checkbox'; box.value = code;
    const label = node('label', undefined, 'assess-check'); label.append(box,node('span',code+'　'+name));
    el('metrics').append(label);
  }
  function showEditor(attempt) {
    el('task-form').reset(); editId = attempt?.id || '';
    el('task-heading').textContent = editId ? '归类已交作答' : '布置任务';
    el('destination-field').hidden = !editId;
    if (editId) choices(el('destination'),data.goals,attempt.goalId || goal,'请选择学习目标');
    el('save-task').textContent = editId ? '保存归类' : '布置到学生端';
    el('task-title').value = attempt?.question || ''; el('task-title').disabled = !!editId;
    el('mode').value = attempt?.mode || 'assisted'; el('mode').disabled = !!editId;
    const phase = attempt?.phase || '日常练习';
    if (![...el('stage').options].some(o=>o.value===phase)) el('stage').add(new Option(phase,phase));
    el('stage').value = phase; el('criteria').value = attempt?.criteria || '';
    for (const key of ['unseen','comparable']) el(key).value = attempt?.[key] === true ? 'yes' : attempt?.[key] === false ? 'no' : '';
    for (const box of el('metrics').querySelectorAll('input')) box.checked = (attempt?.metrics || []).includes(box.value);
    el('task-form').hidden = false; (editId ? el('criteria') : el('task-title')).focus();
  }
  el('add-task').onclick = () => showEditor(null);
  el('task-form').onsubmit = event => {
    event.preventDefault(); void perform(async()=>{
      const tri = id => el(id).value === '' ? null : el(id).value === 'yes';
      const chosen = [...el('metrics').querySelectorAll('input:checked')].map(i=>i.value);
      if (!chosen.length) throw new Error('请至少选择一个评测指标。');
      const common = {goalId:editId ? el('destination').value : goal, criteria:el('criteria').value.trim(), metrics:chosen,
                      phase:el('stage').value, unseen:tri('unseen'), comparable:tri('comparable')};
      const classifying = !!editId;
      if (editId) {
        if (!common.goalId) throw new Error('请选择要归入的学习目标。');
        await request('classify', {...common, attemptId:editId});
        if (goal !== common.goalId) { goal = common.goalId; resetSelection(); }
      }
      else await request('task', {...common, studentId:student, question:el('task-title').value.trim(), mode:el('mode').value});
      msg(classifying ? '这份作答已归类。' : '任务已布置，学生可以在平板上领取。');
      hidePreview(); el('task-form').hidden = true; editId = ''; await load(true);
    });
  };

  function fieldText(value) {
    return typeof value === 'string' ? value : value == null ? '' : JSON.stringify(value, null, 2);
  }
  function sourceList(bundle) {
    const sources = new Map();
    for (const attempt of bundle.case?.作答 || []) {
      for (const source of attempt.证据 || []) sources.set(source.编号, {source, attempt});
    }
    return sources;
  }
  function evidenceButton(ref, bundle) {
    return action(ref, () => {
      const entry = sourceList(bundle).get(ref);
      const body = el('evidence-body'); body.replaceChildren();
      el('evidence-title').textContent = '证据 ' + ref;
      if (entry) {
        body.append(node('strong', [entry.attempt.编号, entry.source.来源].filter(Boolean).join(' · ')));
        for (const [key, value] of Object.entries(entry.source)) {
          if (!['编号','来源'].includes(key)) body.append(node('p', key+'　'+fieldText(value)));
        }
      }
      const excerpt = bundle.report?.证据索引?.[ref];
      if (excerpt) body.append(node('p','报告摘录　'+fieldText(excerpt),'muted'));
      const encoded = bundle.images?.[ref];
      if (typeof encoded === 'string' && encoded) {
        const img = node('img', undefined, 'assess-source'); img.alt = '证据 '+ref+' 的原始图片';
        img.src = 'data:image/jpeg;base64,' + encoded; body.append(img);
      }
      if (!body.childElementCount) body.append(node('p','没有找到这份原件。','placeholder'));
      el('evidence').showModal();
    }, 'assess-ref');
  }
  el('evidence-close').onclick = () => el('evidence').close();
  function renderPreview(bundle) {
    const target = el('preview'); target.replaceChildren();
    const material = bundle.case;
    target.append(node('strong', material.学生 + ' · ' + material.目标),
                  node('p', (material.指标 || []).map(m=>metrics[m] || m).join('、'), 'muted'));
    for (const [key, value] of Object.entries(material)) {
      if (!['学生','目标','指标','作答'].includes(key)) target.append(node('p',key+'　'+fieldText(value)));
    }
    for (const attempt of material.作答) {
      const details = node('details');
      details.append(node('summary', [attempt.编号, attempt.阶段, (attempt.证据 || []).length+' 项证据'].filter(Boolean).join(' · ')));
      for (const [key, value] of Object.entries(attempt)) {
        if (!['编号','阶段','证据'].includes(key)) details.append(node('p',key+'　'+fieldText(value)));
      }
      for (const item of attempt.证据 || []) {
        const p = node('p'); p.append(evidenceButton(item.编号,bundle),document.createTextNode(' '+(item.来源 || ''))); details.append(p);
      }
      target.append(details);
    }
    el('preview-panel').hidden = false; updateActions();
  }
  async function previewSelection(force=false) {
    const ids = [...selected], generation = revision;
    const bundle = await request('preview', {attemptIds:ids});
    if (revision !== generation) return;
    preview = {ids, fingerprint:bundle.fingerprint, force};
    el('run').textContent = force ? '重新评判' : '生成成长报告';
    renderPreview(bundle); msg('已生成预览，可点证据编号核对原件。');
  }
  el('preview-button').onclick = () => perform(()=>previewSelection());
  async function grade() {
    if (!preview) return;
    const frozen = preview;
    const job = await request('grade', {attemptIds:frozen.ids, fingerprint:frozen.fingerprint, force:frozen.force});
    if (preview === frozen) { preview.force = false; el('run').textContent = '生成成长报告'; }
    await load(true);
    if (frozen !== preview) return;
    msg('评判任务'+(statuses[job.status] || '已提交')+'，可以继续查看课堂。');
    await showRun(job.id);
  }
  el('run').onclick = () => perform(()=>grade());

  function renderRuns() {
    const holder = el('runs'); holder.replaceChildren();
    const jobs = data.jobs.filter(j=>j.studentId === student && (!goal || j.goalId === goal));
    for (const job of jobs) {
      const row = node('div',undefined,'assess-item');
      const title = [statuses[job.status] || job.status,formatDate(job.createdAt)].filter(Boolean).join(' · ');
      row.append(action(title, ()=>void showRun(job.id).catch(err=>msg(err.message,true)), 'secondary'));
      if (job.error) row.append(node('p',fieldText(job.error),'notice'));
      holder.append(row);
    }
    if (!jobs.length) holder.append(node('p','提交评判后，在这里查看进度和报告。','placeholder'));
    const visible = jobs.find(j=>j.id === openReport);
    if (openReport && !visible) clearReport();
    else if (visible && el('report').dataset.status !== visible.status) {
      void showRun(visible.id).catch(err=>msg(err.message,true));
    }
  }
  async function showRun(id) {
    openReport = id; const seq = ++reportSeq;
    const bundle = await request('report?id='+encodeURIComponent(id));
    if (seq !== reportSeq || openReport !== id) return;
    const target = el('report'); target.replaceChildren(); target.dataset.status = bundle.status;
    if (bundle.status !== 'completed' || !bundle.report) {
      target.append(node('p', fieldText(bundle.error) || statuses[bundle.status] || '正在读取评判进度。','notice'));
      if (['failed','interrupted'].includes(bundle.status)) {
        if (bundle.case) target.append(retryButton(bundle));
      }
      return;
    }
    renderReport(bundle,target);
  }
  function retryButton(bundle) {
    return action('重新预览并评判', () => perform(async()=>{
      const ids = bundle.case.作答.map(a=>a.编号);
      if (!ids.every(id=>data.attempts.some(a=>a.id === id && a.studentId === student && a.goalId === goal))) {
        throw new Error('作答归类已更改，请重新选择同一目标下的作答。');
      }
      hidePreview(); selected = new Set(ids); renderLists(); await previewSelection(true);
      el('preview-panel').scrollIntoView({block:'nearest'});
    }), 'secondary');
  }
  async function saveReport(bundle, format) {
    if (typeof window.pywebview?.api?.save_assessment_report === 'function') {
      const result = await window.pywebview.api.save_assessment_report(bundle.id, format);
      if (result.saved) msg('报告已保存'+(result.path ? '到 '+result.path : '')+'。');
      else if (result.error) throw new Error(result.error);
      return;
    }
    const markdown = format === 'md';
    const contents = markdown ? bundle.markdown : JSON.stringify({report:bundle.report,receipt:bundle.receipt},null,2);
    if (typeof contents !== 'string' || !contents.length) throw new Error('报告正文为空。');
    const stem = String(bundle.report.学生).replace(/[<>:"/\\|?*\u0000-\u001f]/g,'_').slice(0,60);
    const filename = '学习进步报告-'+stem+'.'+format;
    const mime = markdown ? 'text/markdown' : 'application/json';
    const blob = new Blob([contents], {type:mime+';charset=utf-8'});
    if (typeof window.showSaveFilePicker === 'function') {
      try {
        const handle = await window.showSaveFilePicker({suggestedName:filename,
          types:[{description:markdown ? 'Markdown 报告' : 'JSON 评分结果',accept:{[mime]:['.'+format]}}]});
        const stream = await handle.createWritable(); await stream.write(blob); await stream.close();
        msg('已保存 '+handle.name+'。'); return;
      } catch (err) {
        if (err.name === 'AbortError') return;
        if (err.name !== 'SecurityError' && err.name !== 'NotAllowedError') throw err;
      }
    }
    const url = URL.createObjectURL(blob); const link = node('a'); link.href=url; link.download=filename;
    document.body.append(link); link.click(); link.remove(); setTimeout(()=>URL.revokeObjectURL(url),10000);
    msg('已请求下载 '+filename+'。');
  }
  function renderReport(bundle,target) {
    const report = bundle.report;
    target.append(node('h3',report.学生+'的学习进步报告'));
    const receipt = bundle.receipt || {};
    const modelName = receipt.协商模型 || receipt.model;
    if (modelName) target.append(node('small','协商模型　'+modelName));
    const actions = node('div',undefined,'actions assess-actions');
    for (const [label,format] of [['导出 Markdown','md'],['导出 JSON','json']]) {
      actions.append(action(label,()=>saveReport(bundle,format).catch(err=>msg(err.message,true)),'secondary'));
    }
    actions.append(action('复制报告',()=>perform(async()=>{
      await navigator.clipboard.writeText(bundle.markdown); msg('已复制报告正文。');
    })),retryButton(bundle));
    target.append(actions);
    for (const [block,m] of Object.entries(blocks)) {
      const section = node('div',undefined,'assess-block'); section.append(node('h3',block));
      const singles = report.当次.filter(x=>Object.hasOwn(m,x.指标));
      const comparisons = report.跨次.filter(x=>Object.hasOwn(m,x.指标));
      if (!singles.length && !comparisons.length) section.append(node('p','本次未评这一板块。','muted'));
      for (const r of [...comparisons,...singles]) {
        const row = node('div',undefined,'assess-result');
        const title = r.作答 ? [r.作答,m[r.指标],String(r.判定)+' · '+scores[r.判定],help[r.帮助]] : [m[r.指标],r.结论];
        row.append(node('strong',title.filter(Boolean).join('　')),node('p',r.理由));
        if (r.比较作答?.length) row.append(node('small','比较作答　'+r.比较作答.join('、')));
        if (r.后续验证 && r.后续验证 !== '无') row.append(node('p','后续验证　'+r.后续验证));
        if (r.证据.length) {
          const refs = node('div'); for (const ref of r.证据) refs.append(evidenceButton(ref,bundle));
          row.append(refs);
        }
        section.append(row);
      }
      target.append(section);
    }
    const extra = node('details'); extra.append(node('summary','自述、复核与证据索引'));
    for (const f of report.感受自述) {
      const p = node('p',f.范围+'　'+f.结论+'　'); for (const ref of f.证据) p.append(evidenceButton(ref,bundle)); extra.append(p);
    }
    for (const item of report.复核) extra.append(node('p','待复核　'+fieldText(item)));
    for (const [ref,excerpt] of Object.entries(report.证据索引)) {
      const p = node('p'); p.append(evidenceButton(ref,bundle),document.createTextNode(' '+fieldText(excerpt))); extra.append(p);
    }
    target.append(extra);
    if (Object.keys(receipt).length) {
      const provenance = node('details'); provenance.append(node('summary','评判运行记录'));
      for (const [key,value] of Object.entries(receipt)) provenance.append(node('p',key+'　'+fieldText(value)));
      target.append(provenance);
    }
  }
})();
