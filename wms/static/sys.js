/* Warehouse set-up and back-office pages of the console: dock appointments, locations,
   replenishment, count-variance review, ERP work tasks, bulk import/export, operation history and
   system settings. Uses the page's global `main()`, `modal()`, `act()` and the W library. */
(function () {
  const {$, $$, esc, get, post, put, run, table, badge, form, dt, uid} = W;
  const S = W.statusMap;
  const SYS = {};
  const isAdmin = () => W.me && W.me.role === 'admin';
  const enc = encodeURIComponent;

  /* ── 库位管理 ── */
  SYS.locations = async () => {
    const rows = await get('/api/v1/locations');
    const zones = {receiving: '收货区', storage: '存储区', pick: '拣货区', packing: '打包区', shipping: '发货区', returns: '退货区', quarantine: '隔离区', dock: '垛口'};
    main().innerHTML = `<div class="card"><div class="bar"><h2 class="grow" style="margin:0">库位管理</h2>${isAdmin() ? act('新建库位', () => SYS.editLoc({})) + act('打印选中库位标', SYS.printLocs) : ''}</div>
    ${table(rows, [[l => `<input type="checkbox" class="locsel" value="${esc(l.code)}">`, ''], ['code', '编码'], ['name', '名称'], [l => zones[l.zone_type] || l.zone_type, '区域'], ['pick_sequence', '拣货顺序'], ['priority', '上架优先级'], ['capacity_units', '容量(件)'], [l => l.active ? '启用' : badge('停用', {x: 'mute'}), '状态'],
      [l => isAdmin() ? act('编辑', () => SYS.editLoc(l)) + act('冻结/混放', () => SYS.locFlags(l)) : '', '']])}</div>`;
  };
  SYS.editLoc = (l) => {
    modal(`<h3>${l.id ? '编辑' : '新建'}库位</h3><div class="row" id="lcF"><label>编码<input name="code" value="${esc(l.code || '')}" ${l.id ? 'readonly' : ''}></label><label>名称<input name="name" value="${esc(l.name || '')}"></label><label>区域<select name="zone_type">${['receiving', 'storage', 'pick', 'packing', 'shipping', 'returns', 'quarantine', 'dock'].map(z => `<option ${z === l.zone_type ? 'selected' : ''}>${z}</option>`).join('')}</select></label>
    <label>拣货顺序<input name="pick_sequence" type="number" value="${l.pick_sequence ?? 0}"></label><label>上架优先级 1-100<input name="priority" type="number" value="${l.priority ?? 50}"></label><label>容量（件，0=不限）<input name="capacity_units" type="number" value="${l.capacity_units ?? 0}"></label><label class="chk"><input type="checkbox" name="active" ${l.active !== false ? 'checked' : ''}>启用</label></div><button class="primary" id="lcGo">保存</button>`);
    $('#lcGo').onclick = async () => { const b = form('#lcF'); if (await run(() => l.id ? put('/api/v1/locations/' + l.id, b) : post('/api/v1/locations', b), '已保存')) { dlg.close(); SYS.locations(); } };
  };
  SYS.locFlags = (l) => {
    modal(`<h3>${esc(l.code)} 管控</h3><div class="row" id="lfF"><label class="chk"><input type="checkbox" name="allow_mixed_sku" checked>允许混放多个 SKU</label><label class="chk"><input type="checkbox" name="frozen">冻结（禁止出入库）</label></div><button class="primary" id="lfGo">保存</button>`);
    $('#lfGo').onclick = async () => { if (await run(() => put(`/api/v2/locations/${enc(l.code)}/flags`, form('#lfF')), '已保存')) dlg.close(); };
  };
  SYS.printLocs = async () => { const codes = $$('.locsel').filter(x => x.checked).map(x => x.value); if (!codes.length) return W.toast('请勾选库位', false); await run(() => W.printLabels('/api/v2/labels/locations', {method: 'POST', body: {codes}, name: 'locations'})); };

  /* ── 补货 ── */
  SYS.replenish = async () => {
    const rows = await get('/api/v1/replenishment/suggestions');
    main().innerHTML = `<div class="card"><div class="bar"><h2 class="grow" style="margin:0">拣货位补货</h2>${isAdmin() ? act('设置补货规则', SYS.rule) : ''}</div><p class="muted">拣货区可用量低于下限时，从存储区最早的批次补到上限（库存总量不变，只是移位）。</p>
    ${table(rows, [['sku', 'SKU'], ['client_code', '客户'], ['pick_available', '拣货区可用'], ['storage_available', '存储区可用'], ['pick_min', '下限'], ['pick_max', '上限'], ['suggested_qty', '建议补货'],
      [r => act('执行补货', async () => { const target = prompt('补到哪个拣货库位？（留空=默认）', '') ?? null; if (target === null) return; if (await run(() => post(`/api/v1/replenishment/${enc(r.sku)}/execute?quantity=${r.suggested_qty}&target_location=${enc(target)}&event_id=${uid()}`), '已补货')) SYS.replenish(); }, 'primary'), '']], {empty: '没有需要补货的 SKU'})}</div>`;
  };
  SYS.rule = () => {
    modal(`<h3>补货规则</h3><div class="row" id="rlF"><label>SKU<input name="sku"></label><label>拣货区下限<input name="pick_min" type="number"></label><label>拣货区上限<input name="pick_max" type="number"></label></div><button class="primary" id="rlGo">保存</button>`);
    $('#rlGo').onclick = async () => { if (await run(() => post('/api/v1/replenishment/rules', form('#rlF')), '已保存')) { dlg.close(); SYS.replenish(); } };
  };

  /* ── 盘点差异审核（流程池） ── */
  SYS.flow = async () => {
    const rows = await get('/api/v1/flow-pool');
    const n = x => rows.filter(r => r.status === x).length;
    main().innerHTML = W.guide({title: '盘点差异审核的流程', page: '盘点差异审核', jamAt: 10, facts: {待审核: n('pending_review'), 待提交: n('ready_to_submit'), 已提交: n('submitted'), 已驳回: n('rejected')},
      steps: [{label: '盘点产生差异', state: 'done', help: 'PDA 初盘 + 另一人复盘一致、且和账面不符 → 差异自动进这里。库存此时还没变。'},
        {label: '管理员审核', n: n('pending_review'), state: n('pending_review') ? 'cur' : 'done', help: '核对原因（漏收、拣错、破损…）→ 「通过」填批准数量，或「驳回」重盘。'},
        {label: '提交调整', n: n('ready_to_submit'), state: n('ready_to_submit') ? 'cur' : 'done', help: '「提交调整」才改账面并写 ERP 同步；账面在盘点后又变过的会被拒绝，需要重盘。'},
        {label: '已入账', n: n('submitted'), state: 'done', help: '调整记入不可改的操作历史；客户在 OMS 看到库存变化。'}]})
    + `<div class="card"><h2>盘点差异审核</h2><p class="muted">盘点差异不直接改库存：审核通过后再提交，才会调整账面并写入 ERP 同步。</p>
    ${table(rows, [[r => dt(r.created_at), '时间'], ['sku', 'SKU'], ['client_code', '客户'], ['location', '库位'], ['book_qty', '账面'], ['counted_qty', '实盘'], [r => badge((r.variance_qty > 0 ? '+' : '') + r.variance_qty, {x: r.variance_qty ? 'warn' : 'ok'}), '差异'], ['reason', '原因'], [r => badge(r.status, S), '状态'],
      [r => isAdmin() ? (r.status === 'pending_review' ? act('通过', () => SYS.review(r, 'approve'), 'primary') + act('驳回', () => SYS.review(r, 'reject'), 'danger') : '') + (r.status === 'ready_to_submit' ? act('提交调整', async () => { if (await run(() => post(`/api/v1/flow-pool/${r.id}/submit`), '已提交，库存已调整')) SYS.flow(); }, 'primary') : '') : '', '']], {empty: '没有差异'})}</div>`;
    W.guideBind(main(), v => show(v));
  };
  SYS.review = async (r, decision) => {
    const note = prompt(decision === 'approve' ? '审核意见' : '驳回原因', ''); if (note === null) return;
    let approved = r.variance_qty;
    if (decision === 'approve') { const v = prompt('批准调整数量', String(r.variance_qty)); if (v === null) return; approved = Number(v); }
    if (await run(() => post(`/api/v1/flow-pool/${r.id}/review`, {decision, approved_qty: approved, note}), '已审核')) SYS.flow();
  };

  /* ── ERP 作业指令, with HR 派工 and HR 作业 (docs/HR与WMS仓库打通方案.md 4.4 / 4.5) ──
     GET /api/v1/tasks marks a task HR dispatched to named people (hr_dispatched, hr_job_no; admins also get hr_emp_nos —
     employee numbers only) and a worker gets only the ones naming them, pinned on top. A task with external_ref
     hr:{作业号} and payload.source 'hr_job' was made from a job HR created (title, work package / operation codes,
     hr_emp_nos); HR closing it cancels it here while nobody has started it (payload.hr_closed), and a started one is kept
     with payload.hr_status 'closed': then the list says 「HR 已关闭」, never HR's last open status. */
  const T_KIND = {inbound: '入库', outbound: '出库', return: '退货', transfer: '移库', service: '仓内作业'};
  const T_STATUS = {released: ['待接单', 'info'], accepted: ['已接单', 'warn'], in_progress: ['作业中', 'warn'], exception: ['异常', 'bad'], completed: ['已完成', 'ok'], cancelled: ['已取消', 'mute']};
  const HR_JOB_STATUS = {open: '待开始', in_progress: '进行中', paused: '暂停'};
  SYS.isHrJob = r => /^hr:./.test(r.external_ref || '') && !!r.payload && r.payload.source === 'hr_job';
  SYS.taskTags = r => (r.hr_dispatched ? pill('HR 派工', 'ok') : '') + (SYS.isHrJob(r) ? pill('HR 作业', 'info') : '');
  SYS.taskWho = r => {
    const emps = r.hr_emp_nos || (SYS.isHrJob(r) ? r.payload.hr_emp_nos || [] : []);
    const listed = emps.length ? `<div class="muted" style="font-size:12px">HR 派给 ${emps.length} 人：${emps.map(esc).join('、')}</div>` : '';
    return (r.assigned_employee_no ? esc(r.assigned_employee_no) : '<span class="muted">未指派</span>') + listed;
  };
  SYS.taskContent = r => {
    if (!SYS.isHrJob(r)) return esc(JSON.stringify(r.payload)).slice(0, 160);
    const p = r.payload;
    const closed = p.hr_closed || p.hr_status === 'closed';
    return [p.work_package_code ? '工作包 ' + esc(p.work_package_code) : '', p.operation_code ? '操作 ' + esc(p.operation_code) : '',
      closed ? 'HR 已关闭' : p.hr_status ? 'HR 状态 ' + esc(HR_JOB_STATUS[p.hr_status] || p.hr_status) : ''].filter(Boolean).join(' · ') || '<span class="muted">—</span>';
  };
  SYS.tasks = async () => {
    const rows = await get('/api/v1/tasks');
    const next = {released: ['accepted'], accepted: ['in_progress'], in_progress: ['completed', 'exception'], exception: ['in_progress', 'cancelled']};
    const names = {accepted: '接单', in_progress: '开始', completed: '完成', exception: '异常', cancelled: '取消'};
    const n = s => rows.filter(r => r.status === s).length;
    const dispatched = rows.filter(r => r.hr_dispatched && !['completed', 'cancelled'].includes(r.status)).length;
    const hrJobs = rows.filter(r => SYS.isHrJob(r) && !['completed', 'cancelled'].includes(r.status)).length;
    const steps = [
      {label: '下发', state: 'done', sub: hrJobs ? `HR 作业 ${hrJobs}` : '',
        help: '上游 ERP、工单中枢放行的单子，以及 HR 在只记作业 / 作业中枢模式的仓里建的作业（引用 hr:作业号，每轮同步自动建成任务）都进这里。HR 关闭了、还没开工的作业，这里自动取消。'},
      {label: '接单', n: n('released') || null, state: n('released') ? 'cur' : 'done', sub: dispatched ? `HR 派工 ${dispatched}` : '', v: 'hrsync',
        help: 'HR 在「现场派工」里派了人的作业标「HR 派工」：只有名单里的人在 PDA 上看得到、接得了，置顶显示；没派人的大家都能接。派工名单在「HR 下发 / 资质门禁」里看。'},
      {label: '开工', n: n('accepted') || null, state: n('accepted') ? 'cur' : 'done', help: '属于工作包的作业，开工时按 HR 的资质快照核对工号；不通过的直接拒绝并写明原因。'},
      {label: '作业中', n: n('in_progress') || null, state: n('in_progress') ? 'cur' : 'done', help: '工人在 PDA 上点「完成」或「报异常」。'},
      ...(n('exception') ? [{label: '异常', n: n('exception'), state: 'bad', help: '工人报了异常：核对原因，点「开始」继续，或「取消」。'}] : []),
      {label: '完成 · 回传 HR', state: 'done', help: '完成和取消自动回传 HR（约 1 分钟）。HR 建的作业按原来的作业号回传，HR 更新的是同一条作业，不会多出一条。'}];
    main().innerHTML = W.guide({title: '作业指令的流程', page: 'ERP 作业指令', note: dispatched || hrJobs ? `HR 派工 ${dispatched} · HR 作业 ${hrJobs}` : '', jamAt: 10, steps,
      facts: {待接单: n('released'), 已接单: n('accepted'), 作业中: n('in_progress'), 异常: n('exception'), HR派工: dispatched, HR作业: hrJobs}})
    + `<div class="card"><h2>ERP 作业指令</h2><p class="muted">上游 ERP（人力/作业系统）下发的工作指令：入库、出库、退货、调拨、服务；HR 建的作业也在这里（标「HR 作业」）。只含作业范围，不含商业订单数据。</p>
    ${table(rows, [[r => `${esc(r.external_ref)}${SYS.taskTags(r) ? `<div style="margin-top:3px">${SYS.taskTags(r)}</div>` : ''}${r.hr_job_no && !SYS.isHrJob(r) ? `<div class="muted" style="font-size:12px">HR 作业号 ${esc(r.hr_job_no)}</div>` : ''}`, '指令号'],
      [r => esc(T_KIND[r.kind] || r.kind), '类型'], [r => SYS.isHrJob(r) ? `<b>${esc(r.payload.title || '')}</b>` : esc(r.client_code || ''), '客户 / 作业'], ['priority', '优先级'],
      [r => pill((T_STATUS[r.status] || [r.status])[0], (T_STATUS[r.status] || [])[1]), '状态'], [r => SYS.taskWho(r), '执行人'], [r => dt(r.due_at), '截止'], [r => SYS.taskContent(r), '内容'],
      [r => (next[r.status] || []).map(s => act(names[s], async () => { const note = s === 'exception' || s === 'cancelled' ? prompt('原因') : ''; if (note === null) return; if (await run(() => post(`/api/v1/tasks/${r.id}/transition`, {status: s, note: note || ''}), '已更新')) SYS.tasks(); }, s === 'completed' ? 'primary' : '')).join(''), '']], {empty: '没有作业指令'})}</div>`;
    W.guideBind(main(), v => show(v));
  };

  /* ── 批量导入导出 ── */
  SYS.bulk = async () => {
    const mods = await get('/api/v1/bulk/modules');
    main().innerHTML = `<div class="card"><h2>批量导入 / 导出</h2><p class="muted">按部门模板导入工作指令：先预览校验，再确认提交；错误行可下载修改后重传。实物库存变动仍需扫码或审批流程。</p>
    <p class="muted">模板里没有「指定工号」列：承揽和服务合同的活由我方调度员派人，文件里带的 assigned_employee_no 会被忽略并记日志。只有映射到派遣（Rental 579）工作包的行可以用「派遣模板」指定工号。仓库方发来的工单请走「工单中枢」导入。</p>
    ${table(mods, [['title', '模块'], ['department', '部门'], [m => act('模板', () => W.download(`/api/v1/bulk/templates/${m.code}.csv`, m.code + '-template.csv')) + act('派遣模板', () => W.download(`/api/v1/bulk/templates/${m.code}.csv?aueg=1`, m.code + '-template-aueg.csv')) + act('导出任务', () => W.download(`/api/v1/bulk/exports/${m.code}.csv`, m.code + '-tasks.csv')) + (m.exports || []).map(d => act(d.title, () => W.download(`/api/v1/bulk/data-exports/${d.dataset}.csv`, d.dataset + '.csv'))).join('') + (isAdmin() ? act('导入', () => SYS.import(m), 'primary') : ''), '']])}</div>`;
  };
  SYS.import = (m) => {
    modal(`<h3>导入：${esc(m.title)}</h3><input type="file" id="bkF" accept=".csv,text/csv"><button class="primary" id="bkGo" style="margin-top:10px">预览校验</button><div id="bkOut"></div>`);
    $('#bkGo').onclick = async () => {
      const f = $('#bkF').files[0]; if (!f) return W.toast('请选择 CSV', false);
      const text = await f.text();
      const job = await run(() => post('/api/v1/bulk/imports/preview', {module_code: m.code, file_name: f.name, csv_text: text}), j => `共 ${j.total_rows} 行：有效 ${j.valid_rows}，拒绝 ${j.rejected_rows}`); if (!job) return;
      $('#bkOut').innerHTML = table(job.row_results.filter(r => r.message).slice(0, 50), [['row', '行'], ['work_ref', '指令号'], [r => r.result === 'rejected' ? badge('拒绝', {拒绝: 'bad'}) : badge('提示', {提示: 'warn'}), ''], [r => esc(r.message), '说明']], {empty: '全部有效'})
        + `<div class="bar" style="margin-top:10px">${job.rejected_rows ? act('下载错误行', () => W.download(`/api/v1/bulk/imports/${job.id}/errors.csv`, 'errors.csv')) : ''}${job.valid_rows ? act(`确认导入 ${job.valid_rows} 行`, async () => { if (await run(() => post(`/api/v1/bulk/imports/${job.id}/commit`, {confirm: true}), '已导入')) dlg.close(); }, 'primary') : ''}</div>`;
    };
  };

  /* ── 作业记录 ── */
  SYS.history = async () => {
    const rows = await get('/api/v1/operations');
    main().innerHTML = `<div class="card"><h2>作业记录</h2><p class="muted">所有库存变动和作业事件（不可修改），同时进入 ERP 同步队列。</p>
    ${table(rows.slice(0, 1000), [[r => dt(r.occurred_at), '时间'], ['employee_no', '工号'], ['action', '动作'], ['sku', 'SKU'], ['quantity', '数量'], ['doc_ref', '单据'], ['client_code', '客户'], ['location', '库位'], ['notes', '备注']], {empty: '暂无记录'})}</div>`;
  };

  /* ── 系统设置 ── */
  SYS.settings = async () => {
    const [users, sync, hr, hrs] = await Promise.all([get('/api/v2/users'), get('/api/v1/erp-sync'), get('/api/v1/settings/hr-link').catch(e => ({error: e.message})),
      get('/api/v2/hr-sync').catch(() => null)]);
    SYS.rosterNote = hrs && hrs.roster && hrs.roster.sent_by_hr ? hrs.roster : null;
    main().innerHTML = `<div class="card"><div class="bar"><h2 class="grow" style="margin:0">账号</h2>${act('新建账号', SYS.newUser, 'primary')}</div>
    ${SYS.accountSources(users, hrs && hrs.roster)}
    ${table(users, [['username', '用户名'], ['display_name', '姓名'], [u => esc(ROLE_LABELS[u.role] || u.role) + (u.hr_role_label ? `<div class="muted" style="font-size:12px">HR：${esc(u.hr_role_label)}</div>` : ''), '角色'],
      ['employee_no', '工号'], ['client_code', '客户'], [u => SYS.userSource(u), '来源'], [u => SYS.userState(u), '状态'], [u => SYS.userAction(u), '']])}</div>
    ${SYS.hrLink(hr, sync)}
    <div class="card"><h2>全量演示数据 + 功能自检</h2><p class="muted">按真实业务流程走一遍全部功能（入库、上架、各类订单、实时面单、交接、拦截、缺货、退货、换标、盘点、快拆、月台、开放 API、标签、计费、监控），并把各状态的数据留在系统里供演示和培训。全部数据属于客户 DEMO-EC / DEMO-TL、DEMO- 库位和 demo.* 账号，不影响真实客户、报价和库存；可重复执行。约需 10–60 秒。</p>
    ${act('灌入全量演示数据并自检', SYS.demoFull, 'primary')} ${act('仅旧版练习数据', () => run(() => post('/api/v1/admin/demo-data'), '已添加'))}<div id="demoOut"></div></div>
    <div class="card" id="aiCard"><h2>智能体模型（AI）</h2><div class="empty">加载中…</div></div>
    <div class="card" id="i18nCard"><h2>界面翻译</h2><div class="empty">加载中…</div></div>`;
    W.guideBind(main(), v => show(v));
    SYS.aiCard();
    SYS.i18nCard();
  };
  /* ── 对接 HR 系统: the flow (W.guide), the link, how it is made, and the sync queue (GET /api/v1/settings/hr-link).
     managed_by 'hr' = HR opened this warehouse from its 仓库 page (platform API): HR wrote the address and both keys on
     both sides, so there is no 对接码 box, 连接 / 断开 or manual ERP key here (the server answers 409 HR_MANAGED).
     Records HR refused inside its answer (last_error 「HR 拒收：…」, state blocked) are not resent by themselves: they
     are counted and explained, and 重试 sends them again once HR has fixed the person's placement. ── */
  const HR_MANAGED = '这个仓由 HR 托管：连接、换钥匙、停用都在 HR 的仓库页操作';  // = main.HR_MANAGED
  const HR_REJECTED = 'HR 拒收：';  // = main.HR_REJECTED
  const REJECT_HELP = 'HR 没有收下这些作业记录（常见原因：这个工号在作业日期那天不在本仓的家仓或驻场安排里）。它们停在队列里、写着 HR 的原因，'
    + '不会自动重发，也还没进 HR 的作业记录：请 HR 核对这些工号的安排，改好后点「重试」重新发送。';
  const SYNC_STATE = {sent: ['已发送', 'ok'], pending: ['待发', 'warn'], blocked: ['卡住', 'bad'], skipped: ['不用发', 'mute']};
  const pill = (text, cls) => `<span class="badge ${esc(cls || '')}">${esc(text)}</span>`;
  const refused = r => r.state === 'blocked' && String(r.last_error || '').startsWith(HR_REJECTED);
  SYS.hrLink = (hr, sync) => {
    const managed = !hr.error && hr.managed_by === 'hr', linked = !hr.error && !!hr.linked;
    const ob = Object.assign({pending: 0, blocked: 0, rejected: 0, sent_last: null}, hr.outbox || {});
    const stuck = Math.max(0, ob.blocked - ob.rejected);  // blocked for another reason (no link, key refused …)
    const again = sync.filter(refused);
    const queue = {label: '作业记录回传', n: ob.pending || undefined, state: !linked ? 'todo' : ob.pending ? 'cur' : 'done',
      sub: ob.pending ? `待发 ${ob.pending}` : ob.sent_last ? '最近发送 ' + dt(ob.sent_last) : '',
      help: '扫码作业自动进下面的同步队列，几秒内发给 HR；作业日期按仓库当地的日期算。'};
    const taken = {label: 'HR 收下', n: ob.rejected || stuck || undefined, state: !linked ? 'todo' : ob.rejected || stuck ? 'bad' : 'done',
      sub: ob.rejected ? `HR 拒收 ${ob.rejected}` : stuck ? `卡住 ${stuck}` : '',
      help: ob.rejected ? REJECT_HELP : stuck ? '卡住的记录写着原因（没连上 HR、HR 不认这把钥匙……）：原因解决后点「重试」。'
        + (managed ? '换钥匙请 HR 在仓库页点「同步」。' : '') : 'HR 收下的记录进 HR 的作业记录，按 HR 的计件规则结算。'};
    const steps = managed
      ? [{label: 'HR 开通', state: linked ? 'done' : 'bad', sub: linked ? 'HR 托管' : '未连接',
          help: linked ? 'HR 在「仓库」页点「开通 WMS」时，HR 地址、推送密钥和单点登录密钥两边同时写好，不用复制粘贴。换钥匙点「同步」，停用点「停用」，都在 HR 那边操作。'
            : '这个仓由 HR 托管，但连接不完整：请 HR 在「仓库」页点「同步」重新写好。'}, queue, taken]
      : [{label: 'HR 生成对接码', state: linked ? 'done' : 'cur', help: '在 HR → 客户仓 WMS → 点这个仓库的「生成对接码」。'},
        {label: '粘贴对接码并连接', state: linked ? 'done' : 'todo', sub: linked ? '已连接' : '',
          help: '把对接码整串粘贴到下面的框里，点「连接」：HR 地址、推送密钥和单点登录密钥一起加密保存，WMS 马上试一次钥匙。'}, queue, taken];
    const guide = hr.error ? '' : W.guide({title: '对接 HR 系统的流程', page: '对接 HR 系统', note: managed ? '这个仓由 HR 托管' : '', steps,
      facts: {已连接: linked ? '是' : '否', 托管: managed ? 'HR' : '本仓', 待发: ob.pending, 卡住: ob.blocked, HR拒收: ob.rejected},
      warnings: [ob.rejected ? `HR 拒收 ${ob.rejected} 条作业记录` : '', stuck ? `${stuck} 条作业记录卡住` : ''].filter(Boolean)});
    const status = hr.error ? esc(hr.error) : linked ? `已连接 <b>${esc(hr.hr_url)}</b> · 仓库 <b>${esc(hr.warehouse_code)}</b> · 连接于 ${dt(hr.linked_at)}`
      : managed ? '未连接：作业记录不会回传 HR。请 HR 在「仓库」页点「同步」重新写好连接' : hr.env_fallback && (hr.env_fallback.ingest || hr.env_fallback.sso) ? '未连接（现在用的是服务器环境变量里的旧配置；粘贴对接码后以对接码为准）'
        : '未连接：作业记录不会回传 HR，也不能用集团账号登录这个仓库';
    const how = managed
      ? `<p><b>${esc(HR_MANAGED)}</b></p><p class="muted">HR 开通这个仓时，把 HR 地址、推送密钥和单点登录密钥两边同时写好了：这里不需要对接码，也不能在这里断开或手填 ERP 连接。要换钥匙、改模式或停用，请 HR 在「仓库」页点「同步」或「停用」。</p>`
      : `<p class="muted">三步：① 在 HR → 客户仓 WMS → 点这个仓库的「生成对接码」 ② 把对接码粘贴到下面的框里 ③ 点「连接」。连上后作业记录自动回传 HR，HR 的账号可以一键进入这里。</p>
    <label>粘贴 HR 生成的对接码<textarea id="hrCode" rows="3" style="width:100%;font-family:monospace;font-size:12px" placeholder="eyJ2IjoxLC…（整串粘贴）"></textarea></label>
    <div class="bar" style="margin-top:8px">${act('连接', async () => { const code = $('#hrCode').value.trim(); if (!code) return W.toast('请先把 HR 生成的对接码粘贴进来', false); const r = await run(() => put('/api/v1/settings/hr-link', {code})); if (!r) return; if (r.ping && r.ping.ok) W.toast('已连接 HR，密钥验证通过', true); else W.toast('已保存，但 HR 没有确认：' + ((r.ping && r.ping.error) || '未知原因') + '。检查 HR 地址能否访问，或在 HR 里重新生成对接码', false); SYS.settings(); }, 'primary')}${linked ? act('断开', async () => { if (!confirm('断开后作业记录不再回传 HR，集团账号也进不来这个仓库。继续？')) return; if (await run(() => W.api('/api/v1/settings/hr-link', {method: 'DELETE'}), '已断开')) SYS.settings(); }, 'danger') : ''}</div>
    <details style="margin-top:10px"><summary class="muted">手动填写（旧方式）</summary><p class="muted">没有对接码时也可以手填：HR「作业记录 → WMS 接入」里接入源的 API Key 和本仓库在 HR 的仓库代码；推送地址取服务器环境变量 ERP_INGEST_URL。</p><div class="row" id="erpF"><label>HR 仓库代码<input name="warehouse_code" value="${esc(hr.warehouse_code || '')}"></label><label>API Key（至少 20 位，加密保存）<input name="api_key" type="password"></label></div>${act('保存 ERP 连接', async () => { if (await run(() => put('/api/v1/settings/erp', form('#erpF')), '已保存')) SYS.settings(); })}</details>`;
    const counts = hr.outbox ? `<span class="muted" style="font-weight:normal;margin-left:8px">待发 ${ob.pending} · 卡住 ${ob.blocked}${ob.rejected ? `（其中 HR 拒收 ${ob.rejected}）` : ''}${ob.sent_last ? ' · 最近发送 ' + dt(ob.sent_last) : ''}</span>` : '';
    const rejectBox = ob.rejected ? `<div class="wg-now bad" style="margin:0 0 10px"><b>HR 拒收 ${ob.rejected} 条</b><div class="wg-help">${esc(REJECT_HELP)}</div>`
      + (again.length ? `<div class="bar" style="margin:8px 0 0">${act(`重试 HR 拒收的 ${again.length} 条`, () => SYS.retryRejected(again), 'primary')}${again.length < ob.rejected ? `<span class="muted">下面只列出最近的记录；其余的在列表里点「重试」</span>` : ''}</div>` : '') + '</div>' : '';
    return guide + `<div class="card"><div class="bar"><h2 class="grow" style="margin:0">对接 HR 系统</h2>${managed ? pill('HR 托管', 'info') : ''}${hr.error ? pill('读取失败', 'bad') : linked ? pill('已连接', 'ok') : pill('未连接', 'warn')}</div>
    <p class="muted">${status}</p>
    ${how}
    <h3>同步队列（最近）${counts}</h3>${rejectBox}
    ${table(sync.slice(0, 200), [['operation_id', '事件'], [r => refused(r) ? pill('HR 拒收', 'bad') : pill((SYNC_STATE[r.state] || [r.state])[0], (SYNC_STATE[r.state] || [])[1]), '状态'], ['attempts', '次数'], ['last_error', '错误'], [r => dt(r.sent_at), '发送'],
      [r => r.state !== 'sent' ? act('重试', async () => { if (await run(() => post(`/api/v1/erp-sync/${enc(r.id)}/retry`), '已重新排队')) SYS.settings(); }) : '', '']], {empty: '队列为空'})}</div>`;
  };
  SYS.retryRejected = async rows => {
    if (!confirm(`把 HR 拒收的 ${rows.length} 条作业记录重新发给 HR？HR 还没改好安排的话，会再次拒收。`)) return;
    let ok = 0, failed = '';
    for (const r of rows) {
      try { await post(`/api/v1/erp-sync/${enc(r.id)}/retry`); ok++; } catch (e) { failed = failed || e.message; }
    }
    W.toast(failed ? `已重新排队 ${ok} 条；其余没成功：${failed}` : `已重新排队 ${ok} 条，几秒内发给 HR`, !failed);
    W.beep(!failed);
    SYS.settings();
  };
  /* ── 智能体模型（AI）：管理员在这里粘贴模型密钥（加密保存，只显示末 4 位），保存后立刻生效，不用进 Railway。
     一行一个供应商：密钥 / 模型 / 接口地址（高级）→ 保存 → 测试连接 → 设为当前；问助手和界面翻译都用「当前」这一个。 ── */
  SYS.aiCard = async () => {
    const box = $('#aiCard'); if (!box) return;
    let ov; try { ov = await get('/api/v2/ai/admin'); } catch (e) { box.innerHTML = `<h2>智能体模型（AI）</h2><p class="badge bad">${esc(e.message)}</p>`; return; }
    const A = '/api/v2/ai/admin/';
    const tag = (t, cls) => `<span class="badge ${cls || ''}">${esc(t)}</span>`;
    const res = ov.resolved || {};
    const src = {db: '来自下面的设置', env: '来自服务器环境变量（Railway › Variables）'};
    /* scope (ext/ai_admin.py): 'default' = this warehouse edits the whole deployment's default; 'own' = this warehouse's own
       rows; 'inherited' = no own rows yet, the default is shown read-only and a save starts own rows. In a warehouse scope
       (own / inherited) the address field is never pre-filled (the default's address is not this warehouse's; its own one
       is shown as a hint) and an address is sent only together with this warehouse's own key, so the deployment's key
       never goes to an address typed in here; empty field = unchanged. The server refuses the rest (400, shown as is). */
    const scope = ov.scope || {kind: 'default', note: ''};
    const wh = scope.kind !== 'default', inherited = scope.kind === 'inherited';
    const SCOPE_TAG = {default: ['整套 WMS 的默认设置', 'info'], own: ['这个仓自己的设置', 'ok'], inherited: ['正在用默认设置（只读）', 'warn']};
    const OWN_BASE = '这个仓自己的接口地址要和这个仓自己的密钥一起保存：请在同一行粘贴这个仓自己的密钥，再点保存（只改模型时把接口地址框留空）';
    const val = (cls, k) => { const el = $(`.${cls}[data-p="${k}"]`); return el ? el.value.trim() : ''; };
    const baseShown = p => (wh ? '' : p.base_url_saved || '');
    const basePlaceholder = p => !wh ? (p.key === 'custom' ? '必填：接口地址 https://…/v1' : '默认 ' + p.base_url)
      : !inherited && p.base_url_saved ? `已保存：${p.base_url_saved}（换地址要和密钥一起保存；留空 = 不变）`
        : p.key === 'custom' ? '必填：公网接口地址 https://…/v1（和这个仓自己的密钥一起保存）' : '留空 = 用供应商的默认地址；自己的地址要和这个仓自己的密钥一起保存';
    const dirty = p => !!val('aiKey', p.key) || val('aiModel', p.key) !== (p.model || '') || val('aiBase', p.key) !== baseShown(p);
    const body = p => {
      const b = {model: val('aiModel', p.key)}, k = val('aiKey', p.key), base = val('aiBase', p.key);
      if (k) b.api_key = k;
      if (!wh) b.base_url = base;
      else if (base) { if (!k) throw new Error(OWN_BASE); b.base_url = base; }
      return b;
    };
    const save = (p, extra, msg) => run(() => put(A + p.key, Object.assign(body(p), extra || {})), msg || '已保存');
    const out = (p, html) => { const el = $('#aiTest-' + p.key); if (el) el.innerHTML = html; };
    const test = async (p) => {
      if (dirty(p) && !(await save(p))) return;
      out(p, '<span class="muted">正在连接，几秒钟…</span>');
      let r; try { r = await post(A + p.key + '/test'); } catch (e) { out(p, tag('✗ ' + e.message, 'bad')); return; }
      W.toast(r.ok ? `连接成功（${(r.latency_ms / 1000).toFixed(1)} 秒 · ${r.model}），可以点「设为当前」` : '连接失败：' + r.error, r.ok);
      SYS.aiCard();
    };
    const lastTest = p => p.last_test_at == null ? '<span class="muted">还没测过</span>' : (p.last_test_ok ? tag('✓ ' + (p.last_test_note || '通过'), 'ok') : tag('✗ ' + (p.last_test_note || '失败'), 'bad')) + `<div class="muted" style="font-size:11px">${dt(p.last_test_at)}</div>`;
    const state = p => p.active ? tag('✓ 当前', 'ok') : p.configured ? tag(inherited ? '默认设置有密钥' : '已保存密钥', 'info') : p.env_key ? tag('环境变量有密钥', 'info') : tag('未填', 'mute');
    const keyHint = p => p.configured ? (inherited ? `默认设置的密钥 ····${p.key_hint}；粘贴这个仓自己的密钥就改用自己的` : `已保存 ····${p.key_hint}（粘贴新密钥可替换）`)
      : p.env_key ? '环境变量里已有密钥；粘到这里会优先用这里的' : '粘贴密钥';
    const st = SCOPE_TAG[scope.kind] || SCOPE_TAG.default;
    box.innerHTML = `<div class="bar"><h2 class="grow" style="margin:0">智能体模型（AI）</h2>${tag(st[0], st[1])}${res.provider ? tag('模型模式', 'ok') : tag('规则模式', 'warn')}</div>
    ${scope.note ? `<p class="muted"><b>设置范围：</b>${esc(scope.note)}${wh ? '这个仓自己的接口地址只能是公网的 https:// 地址，并且要和这个仓自己的密钥一起保存。' : ''}</p>` : ''}
    <p class="muted">${res.provider ? `当前生效：<b>${esc(res.label)}</b> · 模型 <b>${esc(res.model || '')}</b> · ${src[res.source] || ''}。问助手和「界面翻译 › 翻译缺失」都用它。` : `${esc(res.reason || '没有可用的模型密钥')}。没有密钥时问助手只按流程说明回答，界面翻译不能用 AI 补齐。`}</p>
    <p class="muted">三步：① 到供应商网站申请密钥（每行「说明」里有网址；Google Gemini 有免费额度，够起步） ② 把密钥粘到那一行的「密钥」框，需要时填「模型」，点「保存」 ③ 点「测试连接」，看到 ✓ 后点「设为当前」。保存后立刻生效，不用重新部署，也不用进 Railway；密钥加密保存，页面只显示末 4 位。</p>
    ${table(ov.providers, [
      [p => `<b data-no-i18n>${esc(p.label)}</b> ${p.free ? tag('有免费额度', 'ok') : tag('按量付费', '')}<div class="muted" style="font-size:12px;max-width:260px">${esc(p.help || '')}</div>`, '供应商 / 说明'],
      [p => `<input type="password" class="aiKey" data-p="${esc(p.key)}" autocomplete="new-password" style="min-width:200px" placeholder="${esc(keyHint(p))}">`, '密钥'],
      [p => `<input class="aiModel" data-p="${esc(p.key)}" value="${esc(p.model || '')}" style="min-width:170px" placeholder="${esc(p.needs_model ? '必填：模型 ID' : '默认 ' + p.default_model)}">`
        + (p.key === 'custom' ? `<input class="aiBase" data-p="${esc(p.key)}" value="${esc(baseShown(p))}" style="min-width:170px;margin-top:4px" placeholder="${esc(basePlaceholder(p))}">`
          : `<details style="margin-top:4px"><summary class="muted" style="font-size:12px;cursor:pointer">高级：接口地址</summary><input class="aiBase" data-p="${esc(p.key)}" value="${esc(baseShown(p))}" style="min-width:170px;margin-top:4px" placeholder="${esc(basePlaceholder(p))}"></details>`), '模型'],
      [p => state(p) + `<div id="aiTest-${p.key}" style="margin-top:4px">${lastTest(p)}</div>`, '状态 / 最近测试'],
      [p => act('保存', async () => { if (await save(p)) SYS.aiCard(); })
        + act('测试连接', () => test(p))
        + (p.active ? act('取消当前', async () => { if (await save(p, {active: false}, '已取消，回到自动选择')) SYS.aiCard(); })
          : act('设为当前', async () => { if (await save(p, {active: true}, '已设为当前：问助手和界面翻译现在用 ' + p.label)) SYS.aiCard(); }, 'primary'))
        + (p.configured && !inherited ? act('清除密钥', async () => { if (!confirm('清除 ' + p.label + ' 的密钥？' + (wh ? '这个仓自己的接口地址也一起清掉；' : '') + '清除后退回服务器环境变量；两边都没有就是规则模式。')) return; if (await run(() => W.api(A + p.key, {method: 'DELETE'}), '已清除')) SYS.aiCard(); }, 'danger') : ''), '']], {empty: '没有可用的供应商'})}`;
  };
  /* ── 界面翻译：中文是源语言；顶栏切语言后页面实时替换；没翻译的报回来，管理员在这里用 AI 批量翻译并核对 ── */
  SYS.i18nCard = async () => {
    const box = $('#i18nCard'); if (!box) return;
    let st; try { st = await get('/api/v2/i18n/admin/stats'); } catch (e) { box.innerHTML = `<h2>界面翻译</h2><p class="badge bad">${esc(e.message)}</p>`; return; }
    const langs = [['en', 'English'], ['de', 'Deutsch'], ['ar', 'العربية'], ['pl', 'Polski'], ['tr', 'Türkçe']];
    box.innerHTML = `<div class="bar"><h2 class="grow" style="margin:0">界面翻译</h2><span class="muted">${st.provider ? `AI：${esc(st.provider_label || st.provider)} · ${esc(st.model)}` : esc(st.provider_reason)}</span></div>
    <p class="muted">顶栏切换语言后，页面上的中文按词典实时替换（内置菜单和常用词），没翻译的自动报回到这里。点「翻译缺失」用 AI 补齐（Gemini 免费额度用完会停下，稍后再点），再按语言抽查修正。</p>
    <div class="metrics">${langs.map(([l, n]) => `<div class="metric"><span>${n}</span><b>${st.languages[l].translated + st.languages[l].core}<small class="muted" style="font-size:12px;margin-left:6px">缺 ${st.languages[l].missing}</small></b></div>`).join('')}</div>
    <div class="bar">${act('翻译缺失（英 / 德 / 阿）', () => SYS.i18nTranslate(['en', 'de', 'ar']), 'primary')}<select id="i18nLang">${langs.map(([l, n]) => `<option value="${l}">${n}</option>`).join('')}</select><input id="i18nQ" placeholder="搜中文或译文">${act('查看 / 修改', SYS.i18nList)}${act('导出 JSON', () => W.download('/api/v2/i18n/admin/export?lang=' + $('#i18nLang').value, 'ui_' + $('#i18nLang').value + '.json'))}</div>
    <div id="i18nList"></div>`;
    if (!st.provider) $$('#i18nCard button')[0].disabled = true;
  };
  SYS.i18nTranslate = async (langs) => {
    if (!confirm('用 AI 翻译缺失的界面文字（' + langs.join(' / ') + '，每种最多 300 条）？')) return;
    const r = await run(() => post('/api/v2/i18n/admin/translate', {langs, limit: 300}), x => '已翻译：' + Object.entries(x.done).map(([l, n]) => l + ' ' + n).join('，') + (x.note ? '；' + x.note : ''));
    if (r) { SYS.i18nCard(); if (W.lang() !== 'zh') W.setLanguage(W.lang()); }
  };
  SYS.i18nList = async () => {
    const lang = $('#i18nLang').value, q = $('#i18nQ').value.trim();
    const rows = await get(`/api/v2/i18n/admin/entries?lang=${lang}&q=${enc(q)}&limit=200`);
    $('#i18nList').innerHTML = table(rows, [[r => `<span data-no-i18n>${esc(r.source)}</span>`, '中文'], [r => `<input data-no-i18n class="i18nIn" data-id="${r.id}" value="${esc(r.text || '')}" placeholder="（没有翻译）" style="min-width:260px" ${lang === 'ar' ? 'dir="rtl"' : ''}>`, lang],
      [r => `${r.hits} 次${r.page ? ' · ' + esc(r.page) : ''}`, '出现'], [r => r.text == null ? badge('缺', {x: 'warn'}) : r.approved ? badge('已核', {x: 'ok'}) : badge(r.provider || 'ai', {x: 'info'}), '状态'],
      [r => act('保存', async () => { const v = $(`.i18nIn[data-id="${r.id}"]`).value.trim(); if (!v) return W.toast('译文不能为空', false); if (await run(() => put('/api/v2/i18n/admin/entries', {id: r.id, lang, text: v}), '已保存')) SYS.i18nCard(); }), '']], {empty: '没有记录：切换到外语浏览几页，没翻译的文字会自动报回来'});
  };
  SYS.demoFull = async () => {
    if (!confirm('将在当前仓库创建 DEMO 客户、库位、账号和单据，并重置 demo.* 账号密码。继续？')) return;
    $('#demoOut').innerHTML = '<div class="empty">正在执行全流程自检…</div>';
    const r = await run(() => post('/api/v2/admin/demo-full'), x => `自检完成：通过 ${x.passed}，失败 ${x.failed}（${x.seconds}s）`);
    if (!r) { $('#demoOut').innerHTML = ''; return; }
    $('#demoOut').innerHTML = `<h3>结果：${badge('通过 ' + r.passed, {x: 'ok'})} ${r.failed ? badge('失败 ' + r.failed, {x: 'bad'}) : ''} <span class="muted">批次 ${esc(r.run_id)} · ${r.seconds}s</span></h3>`
      + table(r.steps, [['group', '模块'], ['name', '检查项'], [x => x.ok ? badge('通过', {x: 'ok'}) : badge('失败', {x: 'bad'}), '结果'], ['detail', '说明'], [x => x.ms + ' ms', '耗时']])
      + '<h3>演示账号（密码只显示这一次）</h3>' + table(r.accounts, [['username', '用户名'], ['role', '角色'], ['client_code', '客户'], [x => `<code style="user-select:all">${esc(x.password)}</code>`, '密码']]);
  };
  /* ── 账号来源 (GET /api/v2/users: source + source_label, hr_role_label, deactivated_by + deactivated_label) ──
     hr_roster「HR 名单」= made or taken over from HR's roster of who works here today (key: warehouse + 工号, 4.1). It has
     no password of its own (password sign-in is refused), so there is no password to reset here; the roster switches it
     on and off, and one the roster switched off cannot be switched on here (409, so no button). An admin can still switch
     one off: then neither the roster nor a sign-on switches it on again, only an admin. hr_sso「HR 单点登录」= came in from
     HR by single sign-on; local「本地账号」= made here with a password. Staff only: clients never get this list. */
  const ROLE_LABELS = {admin: '管理员', worker: '仓库员工', client: '客户'};
  const SOURCE_CLS = {hr_roster: 'info', hr_sso: 'ok', local: 'mute'};
  const small = html => `<div class="muted" style="font-size:12px">${html}</div>`;
  SYS.userSource = u => {
    const src = u.source || 'local';
    return pill(u.source_label || src, SOURCE_CLS[src]) + (src === 'hr_roster' ? small('HR 管理 · 没有密码，从 HR 进入') : src === 'hr_sso' ? small('从 HR 进入') : '');
  };
  SYS.userState = u => (u.active ? pill('启用', 'ok') : pill('停用', 'mute') + (u.deactivated_label ? small(esc(u.deactivated_label)) : ''));
  SYS.userAction = u => {
    const roster = u.source === 'hr_roster';
    if (!u.active && roster && u.deactivated_by === 'roster') return small('HR 名单里有他时自动启用');
    // a local password account the roster switched off because the same 工号 has an HR roster account (managed_by
    // 'merged'): the server refuses 启用 (409), so there is no button — this person comes in from HR
    if (!u.active && !roster && u.deactivated_by === 'roster') return small('不能再启用：这个人从 HR 进入');
    return act(u.active ? '停用' : '启用', async () => {
      const warn = u.active && roster ? `停用 ${u.display_name || u.username}？\n这是 HR 名单的账号：停用后 HR 名单和 HR 单点登录都不会再启用它，只有管理员能在这里重新启用。`
        : !u.active && u.deactivated_by === 'hr' ? 'HR 已收回这个账号。这个人下次从 HR 进入时会自动恢复；仍要现在启用？' : '';
      if (warn && !confirm(warn)) return;
      if (await run(() => put(`/api/v2/users/${u.id}/active`, {active: !u.active}), '已更新')) SYS.settings();
    }, u.active ? 'danger' : '');
  };
  SYS.accountSources = (users, roster) => {
    const count = src => users.filter(u => (u.source || 'local') === src).length;
    const state = !roster || !roster.sent_by_hr ? '' : !roster.enabled ? pill('名单同步已关闭', 'warn') : !roster.fresh ? pill('名单过期：不停用任何人，也不新建', 'bad') : pill('名单有效', 'ok');
    return `<p class="muted">来源：HR 名单 <b>${count('hr_roster')}</b> · HR 单点登录 <b>${count('hr_sso')}</b> · 本地账号 <b>${count('local')}</b>。<b>HR 名单的账号由 HR 管理</b>：没有自己的密码，只能从 HR 进入，这里不改密码，也不能启用被名单停用的账号。</p>
    ${roster && roster.sent_by_hr ? `<div class="bar" style="margin:0 0 8px"><span class="muted">今天的 HR 名单 <b>${esc(roster.listed)}</b> 人 · 名单账号启用 <b>${esc(roster.accounts_active)}</b>、停用 <b>${esc(roster.accounts_inactive)}</b></span>${state}${act('看 HR 下发', () => show('hrsync'))}</div>` : ''}
    <details style="margin:0 0 10px"><summary class="muted">账号从哪里来</summary><ul class="muted" style="margin:6px 0 0;padding-left:18px">
      <li><b>HR 名单</b>：HR 每天下发今天能在本仓干活的人（家仓是本仓的 + 今天在本仓驻场的，组长也在内），WMS 按工号自动建号；姓名按 HR 的设置，只带「名 + 姓的首字母」或只带工号。本地已有同一工号的工人账号会被接管，不另建，原来的密码失效。</li>
      <li>名单里没有他了（驻场结束、家仓改了、离职），下一轮同步（约 1 分钟）就停用；名单过期时不停用任何人，只在异常中心告警。管理员停用的，名单不会再启用。</li>
      <li><b>HR 单点登录</b>：从 HR 一键进来时建的账号（管理员按 HR 的任命给）。<b>本地账号</b>：在这里建、用密码登录的；本地管理员账号名单从不动。</li>
      <li>客户账号（客户门户）永远看不到这个列表和工人的姓名。</li></ul></details>`;
  };
  SYS.newUser = () => {
    const r = SYS.rosterNote;
    modal(`<h3>新建账号</h3>${r ? `<p class="muted">工人账号一般不用在这里建：HR 名单每轮同步按工号自动建号（今天 ${esc(r.listed)} 人）。HR 名单管理的工号（今天的名单里有，或本仓已有这个工号的名单账号）不能再建本地密码账号：这个人从 HR 进入。</p>` : ''}<div class="row" id="usF"><label>用户名<input name="username"></label><label>姓名<input name="display_name"></label><label>初始密码（至少 12 位）<input name="password" type="password"></label><label>角色<select name="role"><option value="worker">仓库员工（PDA）</option><option value="admin">管理员</option><option value="client">客户（OMS）</option></select></label><label>工号（员工必填）<input name="employee_no"></label><label>客户代码（客户账号必填）<input name="client_code"></label></div><button class="primary" id="usGo">创建</button><p id="usErr" class="muted" style="color:var(--bad,#b3261e)" hidden></p>`);
    $('#usGo').onclick = async () => {
      const err = $('#usErr');
      err.hidden = true; err.textContent = '';
      try {
        await post('/api/v1/users', form('#usF'));
      } catch (e) {  // 409: the 工号 is HR's roster's (the server's Chinese reason), or the user name exists already
        err.textContent = SYS.userError(e.message); err.hidden = false; W.beep(false); return;
      }
      W.toast('已创建', true); W.beep(true); dlg.close(); SYS.settings();
    };
  };
  /* The server's answer to 新建账号, in Chinese: its own reason when it gave one (e.g. 「工号 E-1 由 HR 名单管理：请从 HR 进入，
     不要建本地账号」), the duplicate user name in words. */
  SYS.userError = msg => (/already exists/i.test(msg || '') ? '这个用户名本仓已经有了：换一个用户名' : msg || '没有建成');

  /* 期初 / 补录库存（批次） */
  SYS.openingStock = () => {
    modal(`<h3>期初 / 补录库存</h3><p class="muted">仅用于上线时导入期初库存或系统外到货补录；日常收货请走入库单。</p><div class="row" id="osF"><label>SKU<input name="sku"></label><label>库位<input name="location_code"></label><label>批次<input name="lot_code"></label><label>数量<input name="quantity" type="number"></label><label>收货日期（影响库龄）<input name="received_at" type="date"></label></div><button class="primary" id="osGo">入账</button>`);
    $('#osGo').onclick = async () => { const b = form('#osF'); if (b.received_at) b.received_at = new Date(b.received_at).toISOString(); else delete b.received_at; if (await run(() => post('/api/v1/inventory/lots', b), '已入账')) dlg.close(); };
  };

  window.SYS = SYS;
})();
