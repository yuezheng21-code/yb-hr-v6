/* 作业中枢 · HR 下发 / 资质门禁 (console view `hrsync`): HR's snapshot (work packages, 工单映射, qualifications emp_no →
   skills / allowed packages / delivery model, dispatch lists) arrives about once a minute over the downlink; when it is
   older than the limit, work of a work package stops (接单 / 开工 / 扫码 / 退货鉴定). The gate never names a person here:
   only 工号. API: /api/v2/hr-sync* (ext/hrsync.py). Uses the page's global main(), act() and show(). */
(function () {
  const {$, esc, get, post, put, run, table, dt} = W;
  const HRS = {};
  const isAdmin = () => W.me && W.me.role === 'admin';
  const DM = {werkvertrag: ['承揽', 'info'], dienstvertrag: ['服务合同', 'info'], aueg: ['派遣', 'warn']};
  const pill = (label, cls) => `<span class="badge ${esc(cls || '')}">${esc(label)}</span>`;
  const model = m => (DM[m] ? pill(DM[m][0], DM[m][1]) : esc(m || ''));
  const skills = list => (list || []).map(s => `${esc(s.code)} ≥ L${s.min_level}`).join('、') || '<span class="muted">—</span>';
  const SKIP = {'unknown external_system_code': '外部系统代码在本仓没有登记（去「工单映射 / 外部系统」登记同样的代码）', 'delivery_model invalid': '合同模式无效',
    'task_type invalid': '作业类型不在本仓的作业类型里', 'work_package_code missing': '没有工作包代码'};
  const RULE = '同一工作包不混用派遣和承揽人员：派遣员工（Rental 579）不能做承揽 / 服务合同工作包的活；派遣工作包只给派遣到这个项目的人。资质、等级和有效期都以 HR 为准，这里只按快照执行。';

  HRS.page = async () => {
    const st = await get('/api/v2/hr-sync');
    const snap = isAdmin() && st.version ? await get('/api/v2/hr-sync/snapshot').catch(() => null) : null;
    const skipped = (st.summary && st.summary.mapping_result && st.summary.mapping_result.skipped) || [];
    const age = st.age_hours == null ? '—' : st.age_hours * 60 < 1 ? '不到 1 分钟' : st.age_hours < 1 ? `${Math.round(st.age_hours * 60)} 分钟` : `${st.age_hours.toFixed(1)} 小时`;
    const steps = [
      {label: '对接 HR', state: st.paired ? 'done' : st.gate_active ? 'bad' : 'cur', v: 'settings', sub: st.paired ? '已连接' : '未连接',
        help: '在「账号 / ERP / 演示数据 → 对接 HR 系统」粘贴 HR 生成的对接码。下发通道用同一把推送密钥，不用另外配置。没对接过的仓库不启用资质门禁。'},
      {label: '拿到快照', state: !st.paired ? 'todo' : st.stale ? 'bad' : 'done', sub: st.version ? `${age}前确认` : '还没有',
        help: `每分钟自动拉一次 HR 的快照（没变化时 HR 只回「未变」）。超过 ${st.max_age_hours} 小时没拿到，就停接需要资质的任务并在异常中心报警。可以点「立即同步」。${st.last_error ? '上次错误：' + st.last_error : ''}`},
      {label: '映射已下发', state: st.summary && st.summary.mappings ? 'done' : st.version ? 'cur' : 'todo', v: 'womap', sub: st.summary ? `${st.summary.mappings || 0} 条` : '',
        help: '工单映射在 HR 的「客户仓 WMS → 工单映射」里维护，下发后在「工单映射 / 外部系统」里显示为 HR 行（这里只读）。'},
      {label: '门禁生效', state: !st.gate_active ? 'todo' : st.stale ? 'bad' : st.refused_today ? 'jam' : 'done', v: 'exc', sub: st.refused_today ? `今天拒绝 ${st.refused_today} 次` : '',
        help: '属于工作包的任务：接单、开工、扫码、退货鉴定、按仓库方指定派人时，系统按快照校验工号。不通过的直接拒绝并写明原因，记在异常中心（资质门禁拒绝）。' + RULE},
    ];
    main().innerHTML = W.guide({title: 'HR 下发与资质门禁', page: 'HR 下发 / 资质门禁', jamAt: 10, steps,
      note: '谁能做什么由 HR 决定；WMS 按快照执行，不另定规则',
      facts: {已对接: st.paired ? '是' : '否', 快照: st.version ? st.version.slice(0, 8) : '无', 快照年龄: age, 上限小时: st.max_age_hours, 今天拒绝: st.refused_today},
      warnings: [st.stale ? '快照过期：需要资质的作业已暂停' : '', st.last_error ? '上次同步失败：' + st.last_error : ''].filter(Boolean)})
    + `<div class="card"><div class="bar"><h2 class="grow" style="margin:0">HR 快照</h2>
        ${!st.gate_active ? pill('门禁未启用（未对接 HR）', 'mute') : st.stale ? pill('已过期：需要资质的作业暂停', 'bad') : pill('有效', 'ok')}
        ${isAdmin() && st.paired ? act('立即同步', async () => { const r = await run(() => post('/api/v2/hr-sync/pull')); if (r) { W.toast(r.result.status === 'error' ? '同步失败：' + r.result.error : r.result.status === 'not_modified' ? 'HR 没有新内容，快照已确认' : '已拿到新快照', r.result.status !== 'error'); HRS.page(); } }, 'primary') : ''}</div>
      ${table([{k: '版本', v: st.version ? esc(st.version.slice(0, 12)) : '—'}, {k: '最近确认', v: st.confirmed_at ? dt(st.confirmed_at) + `（${age}前）` : '—'},
        {k: '最近一次尝试', v: st.last_attempt_at ? dt(st.last_attempt_at) + ' · ' + esc({updated: '新快照', not_modified: '未变', error: '失败', not_paired: '未对接', skipped: '跳过'}[st.last_status] || st.last_status || '') : '—'},
        {k: '上次错误', v: st.last_error ? `<span style="color:var(--bad)">${esc(st.last_error)}</span>` : '无'},
        {k: '内容', v: st.summary && st.version ? `工作包 ${st.summary.work_packages || 0} · 映射 ${st.summary.mappings || 0} · 人员 ${st.summary.employees || 0}（只有工号）· 派工 ${st.summary.dispatch_jobs || 0}` : '—'},
        ...(skipped.length ? [{k: '没用上的映射', v: `<span style="color:var(--bad)">${skipped.map(x => `第 ${x.index + 1} 条：${esc(SKIP[x.reason] || x.reason)}`).join('；')}</span>`}] : [])],
        [[r => `<b>${esc(r.k)}</b>`, ''], [r => r.v, '']], {})}
      ${isAdmin() ? `<div class="bar" style="margin-top:8px"><label>快照最长有效（小时，1–72）<input id="hrsAge" type="number" min="1" max="72" value="${st.max_age_hours}" style="width:80px"></label>
        ${act('保存', async () => { const v = parseInt($('#hrsAge').value, 10); if (!(v >= 1 && v <= 72)) return W.toast('请填 1 到 72 之间的小时数', false); if (await run(() => put('/api/v2/hr-sync/settings', {max_age_hours: v}), '已保存')) HRS.page(); })}
        <span class="muted">超过这个时间没拿到 HR 的快照，就停接需要资质的任务（默认 6 小时）。</span></div>` : ''}
      <p class="muted">${esc(RULE)}</p></div>`
    + HRS.checkCard(snap)
    + (snap ? HRS.snapshotCards(snap) : '');
    W.guideBind(main(), v => show(v));
    HRS.bindCheck();
  };

  HRS.checkCard = snap => `<div class="card"><h3 style="margin-top:0">开工自查</h3>
    <p class="muted">${isAdmin() ? '输入工号和工作包，看这个人现在能不能做（只查不记）。' : '看自己现在能不能做某个工作包的活（只查不记）。'}</p>
    <div class="bar">${isAdmin() ? '<input id="hrsEmp" placeholder="工号" style="width:120px;min-width:0">' : ''}
      ${snap && snap.work_packages && snap.work_packages.length
        ? `<select id="hrsWp">${snap.work_packages.map(p => `<option value="${esc(p.package_no)}">${esc(p.package_no)} · ${esc(p.name || '')}</option>`).join('')}</select>`
        : '<input id="hrsWp" placeholder="工作包代码" style="width:140px;min-width:0">'}
      <button id="hrsGo" class="sm primary">校验</button></div><div id="hrsOut"></div></div>`;

  HRS.bindCheck = () => {
    const go = $('#hrsGo');
    if (!go) return;
    go.onclick = async () => {
      const body = {employee_no: ($('#hrsEmp') && $('#hrsEmp').value.trim()) || '', work_package_code: $('#hrsWp').value.trim()};
      if (!body.work_package_code) return W.toast('请填工作包代码', false);
      const r = await run(() => post('/api/v2/hr-sync/check', body));
      if (!r) return;
      $('#hrsOut').innerHTML = `<p>${r.allowed ? pill('可以做', 'ok') : pill('不能做', 'bad')} <b>${esc(r.reason_label || r.reason)}</b></p><p>${esc(r.message)}</p>`;
    };
  };

  HRS.snapshotCards = snap => {
    const people = Object.entries(snap.qualifications || {}).map(([emp, q]) => ({emp, ...q}));
    return `<div class="card"><h3 style="margin-top:0">工作包（${(snap.work_packages || []).length}）</h3>
      ${table(snap.work_packages || [], [['package_no', '工作包'], ['name', '名称'], [r => model(r.delivery_model), '合同模式'], ['customer', '客户'],
        [r => `${esc(r.valid_from || '')} – ${esc(r.valid_until || '')}`, '有效期'], [r => skills(r.required_skills), '技能要求'],
        [r => r.sop ? `${esc(r.sop.code)} 第 ${r.sop.revision_no} 版` : '<span class="muted">—</span>', 'SOP']], {empty: 'HR 没有下发工作包'})}</div>
    <div class="card"><h3 style="margin-top:0">人员资质（${people.length}，只有工号）</h3>
      ${table(people, [['emp', '工号'], [r => Object.entries(r.skills || {}).map(([c, l]) => `${esc(c)} L${l}${r.skills_valid_until && r.skills_valid_until[c] ? ' <span class="muted">到 ' + esc(r.skills_valid_until[c]) + '</span>' : ''}`).join('<br>') || '<span class="muted">—</span>', '技能'],
        [r => (r.allowed_packages || []).map(esc).join('、') || '<span class="muted">没有入场安排</span>', '可做的工作包'], [r => (r.delivery_models || []).map(model).join(' '), '合同模式']], {empty: '没有人员'})}</div>
    <div class="card"><h3 style="margin-top:0">HR 派工名单（${(snap.dispatch || []).length}）</h3>
      ${table(snap.dispatch || [], [['job_no', '作业'], ['external_ref', '对应单据'], ['work_package_code', '工作包'], ['status', '状态'], [r => (r.emp_nos || []).map(esc).join('、') || '<span class="muted">自取</span>', '派给']], {empty: '没有进行中的作业'})}</div>`;
  };

  window.HRS = HRS;
})();
