/* Warehouse set-up and back-office pages of the console: dock appointments, locations,
   replenishment, count-variance review, ERP work tasks, bulk import/export, operation history and
   system settings. Uses the page's global `main()`, `modal()`, `act()` and the W library. */
(function () {
  const {$, $$, esc, get, post, put, run, table, badge, form, dt, uid} = W;
  const S = W.statusMap;
  const SYS = {};
  const isAdmin = () => W.me && W.me.role === 'admin';
  const enc = encodeURIComponent;

  /* ── 月台预约 / 车辆 ── */
  SYS.yard = async () => {
    const from = new Date(); from.setHours(0, 0, 0, 0); const to = new Date(from); to.setDate(to.getDate() + 7);
    const [yard, appts] = await Promise.all([get('/api/v1/yard'), get(`/api/v1/yard/appointments?from_at=${enc(from.toISOString())}&to_at=${enc(to.toISOString())}`)]);
    main().innerHTML = `<div class="card"><div class="bar"><h2 class="grow" style="margin:0">月台 / 车辆预约</h2>${act('新建预约', SYS.newAppt, 'primary')}</div>
    <h3>垛口占用</h3>${table(yard.docks, [['dock', '垛口'], [d => badge(d.status === 'free' ? '空闲' : '占用', {x: d.status === 'free' ? 'ok' : 'warn'}), '状态'], ['vehicle', '车辆'], ['container', '柜号'], ['appointment_no', '预约'], [d => dt(d.since), '开始']], {empty: '未配置垛口库位（库位类型 dock）'})}
    <h3>未来 7 天预约</h3>${table(appts, [['appointment_no', '预约号'], ['vehicle_no', '车牌'], ['container_no', '柜号'], ['carrier_name', '承运商'], ['cargo_type', '类型'], ['expected_pallets', '托数'], [a => dt(a.scheduled_start) + ' – ' + new Date(a.scheduled_end).toLocaleTimeString('zh-CN', {hour: '2-digit', minute: '2-digit'}), '时段'], [a => badge(a.status, S), '状态'], ['dock_code', '垛口'],
      [a => (a.status === 'scheduled' ? act('到场', () => SYS.apptStep(a, 'arrive')) + (isAdmin() ? act('取消', () => SYS.apptStep(a, 'cancel'), 'danger') : '') : '') + (a.status === 'arrived' ? act('分配垛口', async () => { const d = prompt('垛口库位编码'); if (d && await run(() => post(`/api/v1/yard/appointments/${a.id}/assign-dock`, {dock_code: d}), '已分配')) SYS.yard(); }, 'primary') : '') + (a.status === 'unloading' ? act('卸货完成 / 释放垛口', () => SYS.apptStep(a, 'complete')) : ''), '']], {empty: '暂无预约'})}</div>`;
  };
  SYS.apptStep = async (a, step) => { if (await run(() => post(`/api/v1/yard/appointments/${a.id}/${step}`), '已更新')) SYS.yard(); };
  SYS.newAppt = () => {
    modal(`<h3>新建到货预约</h3><div class="row" id="apF"><label>车牌<input name="vehicle_no"></label><label>柜号<input name="container_no"></label><label>承运商<input name="carrier_name"></label><label>类型<select name="cargo_type"><option value="container">整柜</option><option value="truck">卡车</option><option value="pallet">托盘</option><option value="parcel">快递</option><option value="other">其他</option></select></label>
    <label>预计托数<input name="expected_pallets" type="number" value="0"></label><label>开始<input name="scheduled_start" type="datetime-local"></label><label>结束<input name="scheduled_end" type="datetime-local"></label><label>备注<input name="notes"></label></div><p class="muted">系统按垛口容量校验时段重叠。</p><button class="primary" id="apGo">预约</button>`);
    $('#apGo').onclick = async () => { const b = form('#apF'); b.scheduled_start = new Date(b.scheduled_start).toISOString(); b.scheduled_end = new Date(b.scheduled_end).toISOString(); if (await run(() => post('/api/v1/yard/appointments', b), '已预约')) { dlg.close(); SYS.yard(); } };
  };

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
    main().innerHTML = `<div class="card"><h2>盘点差异审核</h2><p class="muted">盘点差异不直接改库存：审核通过后再提交，才会调整账面并写入 ERP 同步。</p>
    ${table(rows, [[r => dt(r.created_at), '时间'], ['sku', 'SKU'], ['client_code', '客户'], ['location', '库位'], ['book_qty', '账面'], ['counted_qty', '实盘'], [r => badge((r.variance_qty > 0 ? '+' : '') + r.variance_qty, {x: r.variance_qty ? 'warn' : 'ok'}), '差异'], ['reason', '原因'], [r => badge(r.status, S), '状态'],
      [r => isAdmin() ? (r.status === 'pending_review' ? act('通过', () => SYS.review(r, 'approve'), 'primary') + act('驳回', () => SYS.review(r, 'reject'), 'danger') : '') + (r.status === 'ready_to_submit' ? act('提交调整', async () => { if (await run(() => post(`/api/v1/flow-pool/${r.id}/submit`), '已提交，库存已调整')) SYS.flow(); }, 'primary') : '') : '', '']], {empty: '没有差异'})}</div>`;
  };
  SYS.review = async (r, decision) => {
    const note = prompt(decision === 'approve' ? '审核意见' : '驳回原因', ''); if (note === null) return;
    let approved = r.variance_qty;
    if (decision === 'approve') { const v = prompt('批准调整数量', String(r.variance_qty)); if (v === null) return; approved = Number(v); }
    if (await run(() => post(`/api/v1/flow-pool/${r.id}/review`, {decision, approved_qty: approved, note}), '已审核')) SYS.flow();
  };

  /* ── ERP 作业指令 ── */
  SYS.tasks = async () => {
    const rows = await get('/api/v1/tasks');
    const next = {released: ['accepted'], accepted: ['in_progress'], in_progress: ['completed', 'exception'], exception: ['in_progress', 'cancelled']};
    const names = {accepted: '接单', in_progress: '开始', completed: '完成', exception: '异常', cancelled: '取消'};
    main().innerHTML = `<div class="card"><h2>ERP 作业指令</h2><p class="muted">上游 ERP（人力/作业系统）下发的工作指令：入库、出库、退货、调拨、服务。只含作业范围，不含商业订单数据。</p>
    ${table(rows, [['external_ref', '指令号'], ['kind', '类型'], ['client_code', '客户'], ['priority', '优先级'], [r => badge(r.status, S), '状态'], ['assigned_employee_no', '执行人'], [r => dt(r.due_at), '截止'], [r => esc(JSON.stringify(r.payload)).slice(0, 160), '内容'],
      [r => (next[r.status] || []).map(s => act(names[s], async () => { const note = s === 'exception' || s === 'cancelled' ? prompt('原因') : ''; if (note === null) return; if (await run(() => post(`/api/v1/tasks/${r.id}/transition`, {status: s, note: note || ''}), '已更新')) SYS.tasks(); }, s === 'completed' ? 'primary' : '')).join(''), '']], {empty: '没有作业指令'})}</div>`;
  };

  /* ── 批量导入导出 ── */
  SYS.bulk = async () => {
    const mods = await get('/api/v1/bulk/modules');
    main().innerHTML = `<div class="card"><h2>批量导入 / 导出</h2><p class="muted">按部门模板导入工作指令：先预览校验，再确认提交；错误行可下载修改后重传。实物库存变动仍需扫码或审批流程。</p>
    ${table(mods, [['title', '模块'], ['department', '部门'], [m => act('模板', () => W.download(`/api/v1/bulk/templates/${m.code}.csv`, m.code + '-template.csv')) + act('导出任务', () => W.download(`/api/v1/bulk/exports/${m.code}.csv`, m.code + '-tasks.csv')) + (m.exports || []).map(d => act(d.title, () => W.download(`/api/v1/bulk/data-exports/${d.dataset}.csv`, d.dataset + '.csv'))).join('') + (isAdmin() ? act('导入', () => SYS.import(m), 'primary') : ''), '']])}</div>`;
  };
  SYS.import = (m) => {
    modal(`<h3>导入：${esc(m.title)}</h3><input type="file" id="bkF" accept=".csv,text/csv"><button class="primary" id="bkGo" style="margin-top:10px">预览校验</button><div id="bkOut"></div>`);
    $('#bkGo').onclick = async () => {
      const f = $('#bkF').files[0]; if (!f) return W.toast('请选择 CSV', false);
      const text = await f.text();
      const job = await run(() => post('/api/v1/bulk/imports/preview', {module_code: m.code, file_name: f.name, csv_text: text}), j => `共 ${j.total_rows} 行：有效 ${j.valid_rows}，拒绝 ${j.rejected_rows}`); if (!job) return;
      $('#bkOut').innerHTML = table(job.row_results.filter(r => r.errors && r.errors.length).slice(0, 50), [['row', '行'], [r => esc((r.errors || []).join('；')), '错误']], {empty: '全部有效'})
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
    const [users, sync] = await Promise.all([get('/api/v2/users'), get('/api/v1/erp-sync')]);
    main().innerHTML = `<div class="card"><div class="bar"><h2 class="grow" style="margin:0">账号</h2>${act('新建账号', SYS.newUser, 'primary')}</div>
    ${table(users, [['username', '用户名'], ['display_name', '姓名'], ['role', '角色'], ['employee_no', '工号'], ['client_code', '客户'], [u => u.active ? badge('启用', {x: 'ok'}) : badge('停用', {x: 'mute'}), '状态'],
      [u => act(u.active ? '停用' : '启用', async () => { if (await run(() => put(`/api/v2/users/${u.id}/active`, {active: !u.active}), '已更新')) SYS.settings(); }, u.active ? 'danger' : ''), '']])}</div>
    <div class="card"><h2>上游 ERP 连接</h2><p class="muted">ERP 下发作业指令用 X-API-Key；仓库作业事件通过同步队列回传 ERP。</p><div class="row" id="erpF"><label>ERP 仓库编码<input name="warehouse_code"></label><label>API Key（至少 20 位，加密保存）<input name="api_key" type="password"></label></div>${act('保存 ERP 连接', async () => { await run(() => put('/api/v1/settings/erp', form('#erpF')), '已保存'); })}
    <h3>同步队列（最近）</h3>${table(sync.slice(0, 200), [['operation_id', '事件'], [r => badge(r.state, {x: r.state === 'sent' ? 'ok' : r.state === 'blocked' ? 'bad' : 'warn'}), '状态'], ['attempts', '次数'], ['last_error', '错误'], [r => dt(r.sent_at), '发送'], [r => r.state !== 'sent' ? act('重试', async () => { if (await run(() => post(`/api/v1/erp-sync/${r.id}/retry`), '已重新排队')) SYS.settings(); }) : '', '']], {empty: '队列为空'})}</div>
    <div class="card"><h2>全量演示数据 + 功能自检</h2><p class="muted">按真实业务流程走一遍全部功能（入库、上架、各类订单、实时面单、交接、拦截、缺货、退货、换标、盘点、快拆、月台、开放 API、标签、计费、监控），并把各状态的数据留在系统里供演示和培训。全部数据属于客户 DEMO-EC / DEMO-TL、DEMO- 库位和 demo.* 账号，不影响真实客户、报价和库存；可重复执行。约需 10–60 秒。</p>
    ${act('灌入全量演示数据并自检', SYS.demoFull, 'primary')} ${act('仅旧版练习数据', () => run(() => post('/api/v1/admin/demo-data'), '已添加'))}<div id="demoOut"></div></div>`;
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
  SYS.newUser = () => {
    modal(`<h3>新建账号</h3><div class="row" id="usF"><label>用户名<input name="username"></label><label>姓名<input name="display_name"></label><label>初始密码（至少 12 位）<input name="password" type="password"></label><label>角色<select name="role"><option value="worker">仓库员工（PDA）</option><option value="admin">管理员</option><option value="client">客户（OMS）</option></select></label><label>工号（员工必填）<input name="employee_no"></label><label>客户代码（客户账号必填）<input name="client_code"></label></div><button class="primary" id="usGo">创建</button>`);
    $('#usGo').onclick = async () => { if (await run(() => post('/api/v1/users', form('#usF')), '已创建')) { dlg.close(); SYS.settings(); } };
  };

  /* 期初 / 补录库存（批次） */
  SYS.openingStock = () => {
    modal(`<h3>期初 / 补录库存</h3><p class="muted">仅用于上线时导入期初库存或系统外到货补录；日常收货请走入库单。</p><div class="row" id="osF"><label>SKU<input name="sku"></label><label>库位<input name="location_code"></label><label>批次<input name="lot_code"></label><label>数量<input name="quantity" type="number"></label><label>收货日期（影响库龄）<input name="received_at" type="date"></label></div><button class="primary" id="osGo">入账</button>`);
    $('#osGo').onclick = async () => { const b = form('#osF'); if (b.received_at) b.received_at = new Date(b.received_at).toISOString(); else delete b.received_at; if (await run(() => post('/api/v1/inventory/lots', b), '已入账')) dlg.close(); };
  };

  window.SYS = SYS;
})();
