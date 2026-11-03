/* 作业中枢 · HR 下发 / 资质门禁 (console view `hrsync`): HR's snapshot (work packages, 工单映射, qualifications emp_no →
   skills / allowed packages / delivery model, dispatch lists) arrives about once a minute over the downlink; when it is
   older than the limit, work of a work package stops (接单 / 开工 / 扫码 / 退货鉴定). The gate never names a person here:
   only 工号. API: /api/v2/hr-sync* (ext/hrsync.py). Uses the page's global main(), act() and show().
   阶段 2: the same snapshot carries HR's roster (accounts, 4.1 / 4.2) and HR's own jobs (tasks hr:{作业号}, 4.5); this page
   shows how many, whether the roster may be acted on (a stale one switches nobody off) and, to admins, the lists. */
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
  /* 阶段 2 (docs/HR与WMS仓库打通方案.md 4.1 / 4.2 / 4.5). st.roster = {enabled, sent_by_hr, fresh, listed, accounts_active,
     accounts_inactive}: HR's roster of who works here today becomes accounts (工号, short name or 工号 only, HR user id,
     role) — only while it is fresh (not stale, today's); a stale one switches nobody off. st.summary.hr_jobs = open jobs
     HR created here (labour / hub warehouses), made into tasks hr:{作业号}. Names are shown to staff only. */
  const HR_ROLE = {worker: '工人', supervisor: '组长'};
  const HR_JOB_STATUS = {open: '待开始', in_progress: '进行中', paused: '暂停'};
  const ROSTER_RESULT = {stale: '名单过期，没停用任何人', no_roster: 'HR 没有下发名单', disabled: '名单同步已关闭', error: '名单没处理成功'};
  const JOBS_RESULT = {stale: '快照过期，HR 作业没更新', no_hr_jobs: '', skipped: '自营库存仓不接 HR 作业', error: 'HR 作业没处理成功'};
  HRS.rosterState = r => {
    if (!r || !r.sent_by_hr) return {state: 'todo', label: 'HR 还没有下发人员名单', short: '没有名单', cls: 'mute'};
    if (!r.enabled) return {state: 'todo', label: '名单同步已关闭（WMS_ROSTER_SYNC=0）：已建的账号保持现状', short: '名单同步已关闭', cls: 'warn'};
    if (!r.fresh) return {state: 'bad', label: '名单过期或不是今天的：不停用任何人，也不新建账号', short: '名单过期', cls: 'bad'};
    return {state: 'done', label: '名单有效：按名单建号、停用', short: '名单有效', cls: 'ok'};
  };
  /* What 立即同步 did with the roster and HR's jobs (POST /api/v2/hr-sync/pull → result.roster / result.hr_jobs). */
  HRS.phase2Note = res => {
    const r = (res && res.roster) || {}, j = (res && res.hr_jobs) || {}, out = [];
    if (r.status === 'applied') {
      const bits = [['created', '新建'], ['adopted', '接管'], ['reactivated', '启用'], ['deactivated', '停用']].filter(([k]) => r[k]).map(([k, l]) => `${l} ${r[k]}`);
      out.push('名单 ' + (bits.length ? bits.join('、') : '没有变化'));
    } else if (ROSTER_RESULT[r.status]) out.push(ROSTER_RESULT[r.status]);
    if (j.status === 'applied') {
      const bits = [['created', '新建'], ['updated', '更新'], ['reopened', '重开'], ['cancelled', '取消'], ['kept_started', '已开工保留']].filter(([k]) => j[k]).map(([k, l]) => `${l} ${j[k]}`);
      out.push('HR 作业 ' + (bits.length ? bits.join('、') : '没有变化'));
    } else if (JOBS_RESULT[j.status]) out.push(JOBS_RESULT[j.status]);
    return out.join('；');
  };

  HRS.page = async () => {
    const st = await get('/api/v2/hr-sync');
    const snap = isAdmin() && st.version ? await get('/api/v2/hr-sync/snapshot').catch(() => null) : null;
    const skipped = (st.summary && st.summary.mapping_result && st.summary.mapping_result.skipped) || [];
    const age = st.age_hours == null ? '—' : st.age_hours * 60 < 1 ? '不到 1 分钟' : st.age_hours < 1 ? `${Math.round(st.age_hours * 60)} 分钟` : `${st.age_hours.toFixed(1)} 小时`;
    const sum = st.summary || {}, ro = st.roster || {}, rs = HRS.rosterState(ro);
    const jobsSent = st.version && sum.hr_jobs != null;
    const steps = [
      {label: '对接 HR', state: st.paired ? 'done' : st.gate_active ? 'bad' : 'cur', v: 'settings', sub: st.paired ? '已连接' : '未连接',
        help: '在「账号 / ERP / 演示数据 → 对接 HR 系统」粘贴 HR 生成的对接码。下发通道用同一把推送密钥，不用另外配置。没对接过的仓库不启用资质门禁。'},
      {label: '拿到快照', state: !st.paired ? 'todo' : st.stale ? 'bad' : 'done', sub: st.version ? `${age}前确认` : '还没有',
        help: `每分钟自动拉一次 HR 的快照（没变化时 HR 只回「未变」）。超过 ${st.max_age_hours} 小时没拿到，就停接需要资质的任务并在异常中心报警。可以点「立即同步」。${st.last_error ? '上次错误：' + st.last_error : ''}`},
      {label: '映射已下发', state: st.summary && st.summary.mappings ? 'done' : st.version ? 'cur' : 'todo', v: 'womap', sub: st.summary ? `${st.summary.mappings || 0} 条` : '',
        help: '工单映射在 HR 的「客户仓 WMS → 工单映射」里维护，下发后在「工单映射 / 外部系统」里显示为 HR 行（这里只读）。'},
      {label: '人员名单', state: rs.state, v: isAdmin() ? 'settings' : '', sub: ro.sent_by_hr ? `${ro.listed || 0} 人 · 账号 ${ro.accounts_active || 0}` : '没有下发',
        help: 'HR 每轮下发今天能在本仓干活的人（家仓 + 今天驻场的，组长也在内），WMS 按工号自动建号：没有密码，只能从 HR 进入；名单里没有他了，下一轮同步（约 1 分钟）就停用。'
          + '名单过期（超过快照上限）或不是今天的，不停用任何人，只在异常中心告警。姓名只带「名 + 姓的首字母」或只带工号（HR 的设置），客户门户看不到。账号在「账号 / ERP / 演示数据」里看。'},
      {label: 'HR 作业', state: jobsSent ? 'done' : 'todo', v: 'tasks', sub: jobsSent ? `${sum.hr_jobs} 条` : '只记作业 / 作业中枢模式',
        help: 'HR 在只记作业或作业中枢模式的仓里建的作业，每轮同步建成任务（引用 hr:作业号），派了一个人的直接派给他；在 PDA 上完成后，HR 更新的是同一条作业。HR 关闭了、还没开工的任务自动取消；已开工的保留，并在异常中心提醒。'},
      {label: '门禁生效', state: !st.gate_active ? 'todo' : st.stale ? 'bad' : st.refused_today ? 'jam' : 'done', v: 'exc', sub: st.refused_today ? `今天拒绝 ${st.refused_today} 次` : '',
        help: '属于工作包的任务：接单、开工、扫码、退货鉴定、按仓库方指定派人时，系统按快照校验工号。HR 派了人的作业只有名单里的人能接。不通过的直接拒绝并写明原因，记在异常中心（资质门禁拒绝）。' + RULE},
    ];
    main().innerHTML = W.guide({title: 'HR 下发与资质门禁', page: 'HR 下发 / 资质门禁', jamAt: 10, steps,
      note: '谁能做什么由 HR 决定；WMS 按快照执行，不另定规则',
      facts: {已对接: st.paired ? '是' : '否', 快照: st.version ? st.version.slice(0, 8) : '无', 快照年龄: age, 上限小时: st.max_age_hours, 今天拒绝: st.refused_today,
        名单人数: ro.listed || 0, 名单账号启用: ro.accounts_active || 0, 名单账号停用: ro.accounts_inactive || 0, HR作业: sum.hr_jobs || 0},
      warnings: [st.stale ? '快照过期：需要资质的作业已暂停' : '', st.last_error ? '上次同步失败：' + st.last_error : '', rs.state === 'bad' ? rs.label : ''].filter(Boolean)})
    + `<div class="card"><div class="bar"><h2 class="grow" style="margin:0">HR 快照</h2>
        ${!st.gate_active ? pill('门禁未启用（未对接 HR）', 'mute') : st.stale ? pill('已过期：需要资质的作业暂停', 'bad') : pill('有效', 'ok')}
        ${isAdmin() && st.paired ? act('立即同步', async () => { const r = await run(() => post('/api/v2/hr-sync/pull')); if (r) { const extra = r.result.status === 'error' ? '' : HRS.phase2Note(r.result); W.toast((r.result.status === 'error' ? '同步失败：' + r.result.error : r.result.status === 'not_modified' ? 'HR 没有新内容，快照已确认' : '已拿到新快照') + (extra ? '。' + extra : ''), r.result.status !== 'error'); HRS.page(); } }, 'primary') : ''}</div>
      ${table([{k: '版本', v: st.version ? esc(st.version.slice(0, 12)) : '—'}, {k: '最近确认', v: st.confirmed_at ? dt(st.confirmed_at) + `（${age}前）` : '—'},
        {k: '最近一次尝试', v: st.last_attempt_at ? dt(st.last_attempt_at) + ' · ' + esc({updated: '新快照', not_modified: '未变', error: '失败', not_paired: '未对接', skipped: '跳过'}[st.last_status] || st.last_status || '') : '—'},
        {k: '上次错误', v: st.last_error ? `<span style="color:var(--bad)">${esc(st.last_error)}</span>` : '无'},
        {k: '内容', v: st.summary && st.version ? `工作包 ${st.summary.work_packages || 0} · 映射 ${st.summary.mappings || 0} · 人员资质 ${st.summary.employees || 0}（只有工号）· 派工 ${st.summary.dispatch_jobs || 0}`
          + (sum.roster != null ? ` · 名单 ${sum.roster} 人` : '') + (sum.hr_jobs != null ? ` · HR 作业 ${sum.hr_jobs}` : '') : '—'},
        ...(skipped.length ? [{k: '没用上的映射', v: `<span style="color:var(--bad)">${skipped.map(x => `第 ${x.index + 1} 条：${esc(SKIP[x.reason] || x.reason)}`).join('；')}</span>`}] : [])],
        [[r => `<b>${esc(r.k)}</b>`, ''], [r => r.v, '']], {})}
      ${isAdmin() ? `<div class="bar" style="margin-top:8px"><label>快照最长有效（小时，1–72）<input id="hrsAge" type="number" min="1" max="72" value="${st.max_age_hours}" style="width:80px"></label>
        ${act('保存', async () => { const v = parseInt($('#hrsAge').value, 10); if (!(v >= 1 && v <= 72)) return W.toast('请填 1 到 72 之间的小时数', false); if (await run(() => put('/api/v2/hr-sync/settings', {max_age_hours: v}), '已保存')) HRS.page(); })}
        <span class="muted">超过这个时间没拿到 HR 的快照，就停接需要资质的任务（默认 6 小时）。</span></div>` : ''}
      <p class="muted">${esc(RULE)}</p></div>`
    + HRS.phase2Card(st)
    + HRS.checkCard(snap)
    + (snap ? HRS.snapshotCards(snap) : '');
    W.guideBind(main(), v => show(v));
    HRS.bindCheck();
  };

  HRS.phase2Card = st => {
    const ro = st.roster || {}, sum = st.summary || {}, rs = HRS.rosterState(ro);
    const ago = st.age_hours == null ? '' : st.age_hours * 60 < 1 ? '（不到 1 分钟前）' : st.age_hours < 1 ? `（${Math.round(st.age_hours * 60)} 分钟前）` : `（${st.age_hours.toFixed(1)} 小时前）`;
    const dropped = [sum.roster_dropped ? `名单 ${sum.roster_dropped} 条` : '', sum.hr_jobs_dropped ? `HR 作业 ${sum.hr_jobs_dropped} 条` : ''].filter(Boolean);
    const rows = [
      {k: '名单状态', v: pill(rs.label, rs.cls)},
      {k: '今天的名单', v: ro.sent_by_hr ? `<b>${esc(ro.listed || 0)}</b> 人（家仓 + 今天驻场的，组长也在内）` : '<span class="muted">HR 没有下发人员名单（HR 还没升级到阶段 2）：账号仍在第一次从 HR 进入时建</span>'},
      {k: '名单账号', v: `启用 <b>${esc(ro.accounts_active || 0)}</b> · 停用 <b>${esc(ro.accounts_inactive || 0)}</b>` + (isAdmin() ? ' ' + act('看账号', () => show('settings')) : '')},
      {k: '最近同步', v: st.confirmed_at ? dt(st.confirmed_at) + ago : '—'},
      {k: 'HR 作业', v: st.version && sum.hr_jobs != null ? `<b>${esc(sum.hr_jobs)}</b> 条未关闭，已建成任务（引用 hr:作业号）` + ' ' + act('看作业指令', () => show('tasks'))
        : '<span class="muted">HR 没有下发：只有「只记作业」和「作业中枢」模式的仓接 HR 建的作业</span>'},
      ...(dropped.length ? [{k: '没用上的记录', v: `<span style="color:var(--bad)">${esc(dropped.join('、'))}：HR 发来的格式不对（缺工号、作业号或引用），已丢弃</span>`}] : [])];
    return `<div class="card"><div class="bar"><h2 class="grow" style="margin:0">人员名单与 HR 作业</h2>${pill(rs.short, rs.cls)}</div>
      ${table(rows, [[r => `<b>${esc(r.k)}</b>`, ''], [r => r.v, '']], {})}
      <p class="muted">名单只带工号、短名（「名 + 姓的首字母」或只带工号，按 HR 的设置）、HR 账号号和角色；没有地址、证件、工资。姓名只在我们员工用的后台和 PDA 里显示，客户门户和甲方账号永远看不到。</p></div>`;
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
      <p class="muted">派了人的作业在 PDA 上只给名单里的人看，置顶并标「HR 派工」；没派人的（自取）大家都能看到。</p>
      ${table(snap.dispatch || [], [['job_no', '作业'], ['external_ref', '对应单据'], ['work_package_code', '工作包'], [r => esc(HR_JOB_STATUS[r.status] || r.status || ''), '状态'], [r => (r.emp_nos || []).map(esc).join('、') || '<span class="muted">自取</span>', '派给']], {empty: '没有进行中的作业'})}</div>
    ${HRS.rosterCard(snap)}${HRS.hrJobsCard(snap)}`;
  };

  /* Admin only (GET /api/v2/hr-sync/snapshot): the roster as stored here. An entry without an HR user id gets an account,
     but nobody can sign in with it until HR gives the person an HR account (roster accounts have no password). */
  HRS.rosterCard = snap => {
    const roster = Array.isArray(snap.roster) ? snap.roster : null;
    return `<div class="card"><h3 style="margin-top:0">人员名单（${roster ? roster.length : '未下发'}）</h3>
      ${roster ? table(roster, [['emp_no', '工号'], ['display_name', '显示名'], [r => esc(HR_ROLE[r.role] || r.role || ''), 'HR 角色'],
        [r => r.hr_user_id != null ? '有' : '<span style="color:var(--warn)">没有：还进不了 PDA（先在 HR 给他开账号）</span>', 'HR 账号']], {empty: '名单是空的：今天没人在这个仓干活'})
        : '<div class="empty">HR 没有下发人员名单</div>'}
      ${roster && roster.some(r => r.role === 'supervisor') ? '<p class="muted">组长在 PDA 上暂时按工人用；派活在 HR 的「现场派工」里。</p>' : ''}</div>`;
  };
  HRS.hrJobsCard = snap => {
    const jobs = Array.isArray(snap.hr_jobs) ? snap.hr_jobs : null;
    if (!jobs) return '';
    return `<div class="card"><h3 style="margin-top:0">HR 作业（${jobs.length}）</h3>
      <p class="muted">HR 在这个仓建的、还没关闭的作业。每轮同步建成任务（引用 hr:作业号），派了一个人的直接派给他；完成后回传 HR，更新的是同一条作业。</p>
      ${table(jobs, [['job_no', '作业号'], ['title', '标题'], [r => esc(HR_JOB_STATUS[r.status] || r.status || ''), 'HR 状态'], [r => esc(r.work_package_code || '—'), '工作包'],
        [r => esc(r.operation_code || '—'), '操作'], [r => (r.emp_nos || []).map(esc).join('、') || '<span class="muted">没派人</span>', '派给'], [r => (r.due_at ? dt(r.due_at) : '—'), '截止']], {empty: '没有未关闭的 HR 作业'})}</div>`;
  };

  window.HRS = HRS;
})();
