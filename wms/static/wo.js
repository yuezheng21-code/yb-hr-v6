/* 作业中枢 · 标准工单 (console views `workorders` and `womap`): the warehouse owner's work arrives as files
   (CSV / Excel) → canonical work orders → 待映射 / 待接单 → 接单 (scope + capacity) or 拒单 (reason code) → 放行
   (return / VAS / inbound order or WorkTask) → follows the internal object until done.
   Rule shown everywhere: on Werkvertrag / Dienstvertrag work packages the warehouse owner never names our
   workers — a named worker in the file is ignored and logged; only 派遣 (aueg, Rental 579) packages keep it.
   API: /api/v2/work-orders*, /api/v2/work-order-mappings, /api/v2/external-systems (ext/workorders.py).
   Uses the page's global main(), modal(), act(), dlg and show(). */
(function () {
  const {$, $$, esc, get, post, put, run, table, dt} = W;
  const WO = {};
  const isAdmin = () => W.me && W.me.role === 'admin';
  const enc = encodeURIComponent;
  const ST_CLS = {received: 'warn', pending_mapping: 'bad', accepted: 'info', rejected: 'mute', released: 'info', in_progress: 'warn',
    done: 'ok', exception: 'bad', cancelled: 'mute'};
  const DM_CLS = {werkvertrag: 'info', dienstvertrag: 'info', aueg: 'warn'};
  const DM_SHORT = {werkvertrag: '承揽', dienstvertrag: '服务合同', aueg: '派遣'};
  const pill = (label, cls) => `<span class="badge ${esc(cls || '')}">${esc(label)}</span>`;
  const RULE = '承揽（Yuan Bo）和服务合同（CDW）的工单只描述结果：仓库方不能点名我们的工人，文件里带的指定工号一律忽略并记日志，派谁由我方调度员决定。只有派遣（Rental 579）工作包可以保留客户指定的工号。';
  let META = null;
  const meta = async () => META || (META = await get('/api/v2/work-orders/meta'));
  const b64 = buf => { const u = new Uint8Array(buf); let s = ''; for (let i = 0; i < u.length; i += 0x8000) s += String.fromCharCode.apply(null, u.subarray(i, i + 0x8000)); return btoa(s); };
  const filt = WO.filt = WO.filt || {status: 'received', system_id: '', q: '', task_type: '', delivery_model: '', priority: ''};

  /* ── 工单中枢 ── */
  WO.page = async () => {
    const [m, sum, systems] = await Promise.all([meta(), get('/api/v2/work-orders/summary'), get('/api/v2/external-systems')]);
    const c = sum.counts, qs = new URLSearchParams(filt);
    const rows = await get('/api/v2/work-orders?' + qs);
    const facet = (key, name, options) => `<label>${name}<select data-wo-filter="${key}">
      <option value="">全部</option>${Object.entries(options).map(([v,label]) =>
        `<option value="${esc(v)}" ${filt[key] === v ? 'selected' : ''}>${esc(label)}</option>`).join('')}</select></label>`;
    const st = (n, state) => n ? state : 'done';
    main().innerHTML = W.guide({title: '工单中枢的流程', page: '工单中枢', jamAt: 20, go: v => (v === 'womap' ? show('womap') : WO.setStatus(v)),
      note: '仓库方的 WMS / ERP 是库存主账；我们接工单 → 派人 → 执行 → 回传结果',
      facts: {待映射: c.pending_mapping, 待接单: c.received, 已接单: c.accepted, 已放行: c.released, 执行中: c.in_progress, 异常: c.exception, 已完成: c.done},
      warnings: [c.pending_mapping ? `${c.pending_mapping} 张工单没有对应的工作包（${sum.pending_groups} 组），不能接单` : '', c.exception ? `${c.exception} 张工单异常` : ''].filter(Boolean),
      steps: [{label: '收单', state: 'done', help: '仓库方的工单现在走文件通道：在下面「导入工单」上传 CSV / Excel（先「预览校验」再「导入」）。同一个文件导两次不会重复建单；错误行下载 CSV 改好再导。文件里的收件人等终端客户信息不会保存。'},
        {label: '待映射', n: c.pending_mapping, state: c.pending_mapping ? 'bad' : 'done', v: 'womap', help: '没有对应工作包的工单停在这里：不接单、不派工、不开票。去「工单映射」按一组补一条映射（单据类型 + 货主 + 作业类型 → 工作包），或等 HR 下发映射表；补完自动变成待接单。'},
        {label: '待接单', n: c.received, state: st(c.received, 'cur'), v: 'received', help: '勾选后「批量接单」或逐张「接单」：系统检查合同范围（货主）、AVV、截止时间和工作包日产能。做不了的点「拒单」并选原因代码（产能不足 / 超出范围 / 资料不全 …）。SLA 从接单那一刻起算。'},
        {label: '放行', n: c.accepted, state: st(c.accepted, 'cur'), v: 'accepted', help: '已接单的点「放行」：退货鉴定 → 退货单，换标 / 组套等 → 增值单，收货 → 入库单（这三种要求货主在本仓建了客户和商品资料），其它或仓库方主账的 → 作业任务。SOP 修订在放行时冻结。' + RULE},
        {label: '执行', n: (c.released || 0) + (c.in_progress || 0), state: st((c.released || 0) + (c.in_progress || 0), 'cur'), v: 'released,in_progress', help: '调度员派人，工人在 PDA 上做；工单状态跟着内部单据自动变（作业任务 / 退货单 / 增值单 / 入库单）。仓库方撤单用「取消」：没开工的连内部单据一起取消，已开工的生成异常给调度员。'},
        {label: '完成', n: c.done, state: c.done ? 'done' : 'todo', v: 'done', help: '完成后结果回传仓库方（接口阶段 P1）；有争议的行不开票。'}]})
    + `<div class="card"><div class="bar"><h2 class="grow" style="margin:0">工单中枢</h2>
        <select id="woSys"><option value="">全部外部系统</option>${systems.map(s => `<option value="${esc(s.id)}">${esc(s.code)} · ${esc(s.name)}</option>`).join('')}</select>
        ${facet('task_type','作业类型',m.task_types)}
        ${facet('delivery_model','合同模式',m.delivery_models)}
        ${facet('priority','时效',{standard:'标准',rush:'加急'})}
        <input id="woQ" placeholder="单号" style="width:140px;min-width:0" value="${esc(filt.q)}"><button id="woGo" class="sm">查询</button>
        ${isAdmin() ? act('批量接单（勾选的）', WO.acceptChecked, 'primary') : ''}</div>
      <div class="muted">当前显示 ${rows.length} 张${rows.length === 500 ? '（最多 500 张）' : ''} · 状态栏为全仓数量 <button id="woClear" class="sm">清空全部筛选</button></div>
      <div class="bar" id="woTabs">${[['received', '待接单'], ['pending_mapping', '待映射'], ['accepted', '已接单'], ['released,in_progress', '执行中'], ['exception', '异常'], ['done', '已完成'], ['rejected', '已拒单'], ['cancelled', '已取消'], ['', '全部']]
        .map(([v, l]) => `<button class="sm ${filt.status === v ? 'primary' : ''}" data-st="${v}">${l}${v && !v.includes(',') ? ' ' + (c[v] || 0) : v ? ' ' + ((c.released || 0) + (c.in_progress || 0)) : ''}</button>`).join('')}</div>
      <p class="muted">${esc(RULE)}</p>
      ${table(rows, [[r => r.can.accept && isAdmin() ? `<input type="checkbox" class="wosel" value="${esc(r.id)}">` : '', ''],
        [r => `<b>${esc(r.external_doc_no)}</b>${r.external_version !== '1' ? ` <span class="muted">v${esc(r.external_version)}</span>` : ''}`, '单号'], ['system_code', '系统'], ['external_doc_type', '单据类型'], ['owner_code', '货主'], ['task_type_label', '作业类型'],
        [r => r.work_package_code ? esc(r.work_package_code) + (r.operation_code ? `<div class="muted">${esc(r.operation_code)}</div>` : '') : pill('待映射', 'bad'), '工作包'],
        [r => r.delivery_model ? pill(DM_SHORT[r.delivery_model] || r.delivery_model, DM_CLS[r.delivery_model]) : '', '合同模式'],
        [r => r.priority === 'rush' ? pill('加急', 'bad') : '标准', '时效'], [r => dt(r.due_at), '截止'], [r => `${r.line_count} 行 / ${r.total_qty} 件`, '明细'],
        [r => pill(r.status_label, ST_CLS[r.status]) + (r.internal_no ? `<div class="muted">${esc(r.internal_no)}</div>` : '') + (r.reject_reason_label ? `<div class="muted">${esc(r.reject_reason_label)}</div>` : ''), '状态'],
        [r => act('详情', () => WO.detail(r.id)) + (isAdmin() ? (r.can.accept ? act('接单', () => WO.accept(r), 'primary') : '') + (r.can.release ? act('放行', () => WO.release(r), 'primary') : '')
          + (r.can.reject ? act('拒单', () => WO.reject(r), 'danger') : '') + (r.can.cancel && !r.can.reject ? act('取消', () => WO.cancel(r), 'danger') : '') : ''), '']],
        {empty: filt.status === 'received' ? '没有待接单的工单' : '没有工单'})}</div>`
    + (isAdmin() ? WO.importCard(systems) : '');
    W.guideBind(main(), v => (v === 'womap' ? show('womap') : WO.setStatus(v)));
    $$('[data-wo-filter]').forEach(el => el.onchange = () => {
      filt[el.dataset.woFilter] = el.value;
      filt.q = $('#woQ').value.trim();
      WO.page();
    });
    $('#woClear').onclick = () => { Object.keys(filt).forEach(key => { filt[key] = ''; }); WO.page(); };
    $('#woSys').value = filt.system_id;
    $('#woSys').onchange = () => { filt.system_id = $('#woSys').value; WO.page(); };
    $('#woGo').onclick = () => { filt.q = $('#woQ').value.trim(); WO.page(); };
    $('#woQ').onkeydown = e => { if (e.key === 'Enter') $('#woGo').click(); };
    $$('#woTabs [data-st]').forEach(b => b.onclick = () => WO.setStatus(b.dataset.st));
  };
  WO.setStatus = s => { filt.status = s; WO.page(); };

  WO.accept = async r => { if (await run(() => post(`/api/v2/work-orders/${r.id}/accept`), '已接单，SLA 开始计时')) WO.page(); };
  WO.acceptChecked = async () => {
    const ids = $$('.wosel').filter(x => x.checked).map(x => x.value);
    if (!ids.length) return W.toast('先勾选待接单的工单', false);
    const res = await run(() => post('/api/v2/work-orders/accept-batch', {ids}), x => `接单 ${x.accepted} 张` + (x.refused ? `，${x.refused} 张不能接` : ''));
    if (!res) return;
    if (res.refused) modal(`<h3>不能接单的工单</h3><p class="muted">按原因拒单（选对应的原因代码），或修正后再接。</p>${table(res.results.filter(x => !x.ok), [['id', '工单'], [x => esc(x.error), '原因']])}`);
    WO.page();
  };
  WO.reject = async r => {
    const m = await meta();
    modal(`<h3>拒单：${esc(r.external_doc_no)}</h3><p class="muted">拒单原因会回传仓库方（接口阶段），请选最准确的一项。</p>
      <div class="row" id="rjF"><label>原因<select name="reason_code">${Object.entries(m.reject_reasons).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join('')}</select></label>
      <label style="flex:2">说明（选「其他」时必填）<input name="note" maxlength="500"></label></div><button class="primary" id="rjGo">确认拒单</button>`);
    $('#rjGo').onclick = async () => { if (await run(() => post(`/api/v2/work-orders/${r.id}/reject`, form2('#rjF')), '已拒单')) { dlg.close(); WO.page(); } };
  };
  const form2 = sel => W.form(sel);
  WO.release = async r => {
    const m = await meta();
    modal(`<h3>放行：${esc(r.external_doc_no)}</h3><p class="muted">「自动」按作业类型生成：退货鉴定 → 退货单，换标 / 组套 / 拆套 / 拍照 / 质检 / 重新包装 → 增值单，收货 / 卸柜 → 入库单（这三种要求货主 ${esc(r.owner_code)} 在本仓建了客户和商品资料，否则自动作为作业任务）；其它作业 → 作业任务。</p>
      <p class="muted">${r.delivery_model === 'aueg' ? (r.requested_employee_no ? `派遣工作包：作业任务会指派给客户指定的 ${esc(r.requested_employee_no)}。` : '派遣工作包：客户没有指定工号，由调度员派人。') : '承揽 / 服务合同：任务不指派任何人，由我方调度员派工。'}</p>
      <div class="row" id="rlF"><label>放行为<select name="target">${Object.entries(m.release_targets).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join('')}</select></label></div><button class="primary" id="rlGo">确认放行</button>`);
    $('#rlGo').onclick = async () => {
      const out = await run(() => post(`/api/v2/work-orders/${r.id}/release`, form2('#rlF')), x => `已放行：${x.internal_no}`);
      if (out) { dlg.close(); WO.page(); }
    };
  };
  WO.cancel = async r => {
    const reason = prompt(`取消工单 ${r.external_doc_no}？请写原因（例如：仓库方撤单）。已开工的会生成异常给调度员；已完成的部分照常计费。`, '');
    if (!reason) return;
    if (await run(() => post(`/api/v2/work-orders/${r.id}/cancel`, {reason}), '已取消')) WO.page();
  };

  WO.detail = async id => {
    const d = await get('/api/v2/work-orders/' + id);
    const f = (k, v) => `<div><span class="muted">${esc(k)}</span><br><b>${v}</b></div>`;
    modal(`<h3>工单 ${esc(d.external_doc_no)} <span class="muted">v${esc(d.external_version)}</span> ${pill(d.status_label, ST_CLS[d.status])}</h3>
      <div class="row" style="gap:18px">${f('外部系统', esc(d.system_code))}${f('单据类型', esc(d.external_doc_type))}${f('货主', esc(d.owner_code))}${f('作业类型', esc(d.task_type_label))}
      ${f('工作包', esc(d.work_package_code || '待映射'))}${f('作业代码', esc(d.operation_code || '—'))}${f('合同模式', esc(d.delivery_model_label || '—'))}${f('时效', d.priority === 'rush' ? '加急' : '标准')}
      ${f('最早开始', esc(dt(d.earliest_start) || '—'))}${f('截止', esc(dt(d.due_at) || '—'))}${f('接单（SLA 起点）', esc(dt(d.accepted_at) || '—'))}${f('放行为', esc(d.internal_no ? d.internal_type + ' ' + d.internal_no : '—'))}
      ${f('含终端客户数据', d.contains_personal_data ? '是（需 AVV）' : '否')}${f('客户指定工号', esc(d.requested_employee_no || (d.delivery_model === 'aueg' ? '无' : '不适用（非派遣）')))}</div>
      ${d.result_spec ? `<p><span class="muted">结果要求</span><br>${esc(d.result_spec)}</p>` : ''}
      ${d.required_evidence.length ? `<p><span class="muted">证据要求</span> ${d.required_evidence.map(e => esc(e.type) + ' × ' + esc(e.count)).join('，')}</p>` : ''}
      ${d.sop_revision ? `<p><span class="muted">冻结的 SOP 修订</span> ${esc(d.sop_revision.sop_code || '')} v${esc(d.sop_revision.version ?? '')} <span class="mono">${esc(String(d.sop_revision.hash || '').slice(0, 12))}</span></p>` : ''}
      <h4>明细</h4>${table(d.lines, [['line_no', '#'], ['sku', 'SKU'], ['fnsku', 'FNSKU'], ['lpn', 'LPN'], ['serial_no', '序列号'], ['qty', '数量'], ['disposition_hint', '预处置'], ['target_sku', '新 SKU']], {empty: '没有明细行'})}
      ${d.versions.length > 1 ? '<h4>版本</h4>' + table(d.versions, [['external_version', '版本'], [v => esc(v.status), '状态'], [v => dt(v.received_at), '收到']]) : ''}
      <h4>记录（指令留痕）</h4>${table(d.events, [[e => dt(e.created_at), '时间'], ['event', '事件'], ['detail', '说明']], {empty: '暂无'})}`);
  };

  /* file channel */
  WO.importCard = systems => `<div class="card"><div class="bar"><h2 class="grow" style="margin:0">导入工单（CSV / Excel）</h2>
      ${systems.length ? act('下载列模板', () => WO.template(false)) + act('派遣工作包模板（含指定工号）', () => WO.template(true)) : ''}</div>
    ${systems.length ? `<p class="muted">一行 = 一行明细；同一单号 + 版本的多行合成一张工单，后面的行表头字段可以留空。表头认中文或英文（单号 / doc_no、货主 / owner_code、作业类型 / task_type、数量 / qty …），也可以在「工单映射 / 外部系统」给每个系统配自己的列名。不认识的列（例如收件人、地址）直接丢弃，不保存。</p>
    <div class="row"><label>外部系统<select id="impSys">${systems.filter(s => s.active).map(s => `<option value="${esc(s.id)}">${esc(s.code)} · ${esc(s.name)}</option>`).join('')}</select></label>
      <label style="flex:2">文件<input type="file" id="impF" accept=".csv,.txt,.xlsx,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"></label></div>
    <div class="bar">${act('预览校验（不建单）', () => WO.doImport(true))}${act('导入', () => WO.doImport(false), 'primary')}</div><div id="impOut"></div>`
    : `<p class="muted">还没有登记仓库方的系统。先到「工单映射 / 外部系统」登记一个（文件通道选「文件」），再回来导入。</p>${act('去登记外部系统', () => show('womap'), 'primary')}`}</div>`;
  WO.template = aueg => { const s = $('#impSys')?.value || ''; return run(() => W.download(`/api/v2/work-orders/template.csv?system_id=${enc(s)}${aueg ? '&aueg=1' : ''}`, aueg ? 'work_orders_template_aueg.csv' : 'work_orders_template.csv')); };
  WO.doImport = async dryRun => {
    const file = $('#impF').files[0], system_id = $('#impSys').value;
    if (!file) return W.toast('请先选择 CSV 或 Excel 文件', false);
    if (file.size > 5_000_000) return W.toast('文件超过 5 MB，请拆成几个文件', false);
    const body = {system_id, file_name: file.name, file_base64: b64(await file.arrayBuffer()), dry_run: dryRun};
    const r = await run(() => post('/api/v2/work-orders/import', body), x => dryRun ? `预览：${x.orders} 张单，${x.rejected_rows} 行有错` : `导入完成：新建 ${x.counts.created} 张`);
    if (!r) return;
    const n = r.counts;
    $('#impOut').innerHTML = `<p>${esc(r.file_name)}：共 ${r.total_rows} 行 / ${r.orders} 张单 · ${dryRun ? `将新建 ${n.would_create}` : `新建 ${n.created}（其中待映射 ${n.pending_mapping}）`} · 已导入过 ${n.duplicate} · 旧版本忽略 ${n.stale} · 拒绝 ${n.rejected} 张（${r.rejected_rows} 行）${n.assignee_ignored ? ` · 指定工号已忽略 ${n.assignee_ignored} 张（非派遣工作包）` : ''}</p>
      ${r.ignored_columns.length ? `<p class="muted">没有导入的列（不认识或不需要，未保存）：${r.ignored_columns.map(esc).join('、')}</p>` : ''}
      <div class="bar">${r.errors_csv_url ? act('下载错误行 CSV', () => run(() => W.download(r.errors_csv_url, 'work_orders_import_errors.csv')), 'danger') : ''}${dryRun && (n.would_create || 0) ? act('确认导入', () => WO.doImport(false), 'primary') : ''}${!dryRun ? act('刷新列表', () => { filt.status = n.pending_mapping ? 'pending_mapping' : 'received'; WO.page(); }) : ''}</div>
      ${table(r.rows.filter(x => x.result !== 'created').slice(0, 100), [['row', '行'], ['doc_no', '单号'], ['version', '版本'], [x => pill({rejected: '拒绝', duplicate: '已导入过', stale: '旧版本', would_create: '将新建'}[x.result] || x.result, {rejected: 'bad', duplicate: 'mute', stale: 'mute', would_create: 'ok'}[x.result]), '结果'], [x => esc(x.message), '说明']], {empty: '全部新建成功'})}`;
  };

  /* ── 工单映射 / 外部系统 ── */
  WO.mappings = async () => {
    const [m, maps, pool, systems] = await Promise.all([meta(), get('/api/v2/work-order-mappings'), get('/api/v2/work-orders/pending-mapping'), get('/api/v2/external-systems')]);
    const pend = pool.reduce((a, g) => a + g.count, 0);
    main().innerHTML = W.guide({title: '工单映射的流程', page: '工单映射 / 外部系统', go: v => show(v),
      facts: {外部系统: systems.length, 映射: maps.length, HR下发: maps.filter(x => x.source === 'hr_snapshot').length, 待映射组: pool.length, 待映射工单: pend},
      warnings: pool.length ? [`${pool.length} 组 / ${pend} 张工单待映射`] : [],
      steps: [{label: '登记外部系统', n: systems.length, state: systems.length ? 'done' : 'cur', help: '每个仓库方的 WMS / ERP 登记一次：代码、类型（领星 / 易仓 / 通用 CSV …）、合同范围内的货主代码、是否已签 AVV。这里不放任何密钥。'},
        {label: '配列模板', state: systems.length ? 'done' : 'todo', help: '仓库方导出的表头和我们的标准字段对不上时，在系统里配「列模板」（标准字段 → 对方表头），之后那家的文件直接导。'},
        {label: '映射到工作包', n: maps.length, state: maps.length ? 'done' : 'cur', help: '（单据类型 + 货主 + 作业类型）→ 工作包 + 作业代码 + 合同模式。工作包和映射表的主账在 HR：HR 下发的行（「HR 下发」）在这里只读；HR 还没下发时先建「本地」映射。日产能 > 0 时接单会检查当天已接的量。'},
        {label: '待映射清零', n: pend, state: pend ? 'bad' : 'done', v: 'workorders', help: '下面「待映射」每一组点「按这一组建映射」，填工作包后保存，这组工单自动变成待接单，异常中心的提醒自动关闭。'}]})
    + `<div class="card"><h2>待映射（${pend} 张）</h2>${table(pool, [['system_code', '系统'], ['external_doc_type', '单据类型'], ['owner_code', '货主'], ['task_type_label', '作业类型'], ['count', '工单数'], [g => g.doc_nos.map(esc).join('、'), '单号示例'], [g => dt(g.oldest_received_at), '最早收到'],
        [g => isAdmin() ? act('按这一组建映射', () => WO.editMapping({external_system_id: g.external_system_id, external_doc_type: g.external_doc_type, owner_code: g.owner_code, task_type: g.task_type}, systems), 'primary') : '', '']], {empty: '没有待映射的工单'})}</div>
    <div class="card"><div class="bar"><h2 class="grow" style="margin:0">映射表</h2>${isAdmin() ? act('新建本地映射', () => WO.editMapping({}, systems), 'primary') : ''}</div>
      <p class="muted">空 = 任意。越具体的映射越优先（系统 > 货主 > 单据类型 > 作业类型）；同样具体时 HR 下发的优先。${esc(RULE)}</p>
      ${table(maps, [[x => pill(x.source_label, x.source === 'hr_snapshot' ? 'ok' : ''), '来源'], [x => esc(x.system_code || '任意'), '系统'], [x => esc(x.external_doc_type || '任意'), '单据类型'], [x => esc(x.owner_code || '任意'), '货主'], ['task_type_label', '作业类型'],
        [x => `<b>${esc(x.work_package_code)}</b>`, '→ 工作包'], ['operation_code', '作业代码'], [x => pill(DM_SHORT[x.delivery_model] || x.delivery_model, DM_CLS[x.delivery_model]), '合同模式'],
        [x => x.daily_capacity ? `${x.daily_capacity} ${m.capacity_units[x.capacity_unit] || ''}/天` : '不限', '日产能'], [x => esc(m.release_targets[x.release_target] || x.release_target), '放行为'],
        [x => isAdmin() && x.source === 'local' ? act('编辑', () => WO.editMapping(x, systems)) + act('停用', async () => { if (!confirm('停用这条映射？还没接单的工单会重新匹配，匹配不上的回到待映射。')) return; if (await run(() => W.api('/api/v2/work-order-mappings/' + x.id, {method: 'DELETE'}), r => `已停用，${r.remapped} 张工单重新匹配`)) WO.mappings(); }, 'danger') : (x.source === 'hr_snapshot' ? '<span class="muted">在 HR 改</span>' : ''), '']], {empty: '还没有映射'})}</div>
    <div class="card"><div class="bar"><h2 class="grow" style="margin:0">外部系统（仓库方的 WMS / ERP）</h2>${isAdmin() ? act('登记外部系统', () => WO.editSystem({}), 'primary') : ''}</div>
      ${table(systems, [['code', '代码'], ['name', '名称'], ['system_type_label', '类型'], ['kind_label', '通道'], [s => esc(s.owners.join('、') || '任意'), '合同范围（货主）'], [s => s.settings.avv_signed ? pill('已签', 'ok') : pill('未签', 'warn'), 'AVV'],
        [s => Object.keys(s.settings.columns || {}).length ? Object.keys(s.settings.columns).length + ' 列' : '标准列名', '列模板'], [s => s.active ? '启用' : pill('停用', 'mute'), ''],
        [s => isAdmin() ? act('编辑', () => WO.editSystem(s)) : '', '']], {empty: '还没有登记外部系统'})}</div>`;
    W.guideBind(main(), v => show(v));
  };

  WO.editMapping = async (x, systems) => {
    const m = await meta();
    const opt = (obj, cur, any) => (any ? `<option value="">${any}</option>` : '') + Object.entries(obj).map(([k, v]) => `<option value="${esc(k)}" ${k === cur ? 'selected' : ''}>${esc(v)}</option>`).join('');
    modal(`<h3>${x.id ? '编辑' : '新建'}本地映射</h3><p class="muted">工作包代码和作业代码照 HR 里的写（HR → 工作包）。HR 下发映射表后，同样的行以 HR 为准。</p>
      <div class="row" id="mpF"><label>外部系统<select name="external_system_id"><option value="">任意系统</option>${systems.map(s => `<option value="${esc(s.id)}" ${s.id === x.external_system_id ? 'selected' : ''}>${esc(s.code)}</option>`).join('')}</select></label>
      <label>单据类型（空=任意）<input name="external_doc_type" value="${esc(x.external_doc_type || '')}" placeholder="return / asn / vas …"></label><label>货主（空=任意）<input name="owner_code" value="${esc(x.owner_code || '')}"></label>
      <label>作业类型<select name="task_type">${opt(m.task_types, x.task_type || '', '任意')}</select></label>
      <label>工作包代码（必填）<input name="work_package_code" value="${esc(x.work_package_code || '')}"></label><label>作业代码<input name="operation_code" value="${esc(x.operation_code || '')}" placeholder="RET_GRADE / REP_LABOR …"></label>
      <label>合同模式<select name="delivery_model" id="mpDM">${opt(m.delivery_models, x.delivery_model || 'werkvertrag')}</select></label>
      <label>日产能（0=不限）<input name="daily_capacity" type="number" min="0" value="${esc(x.daily_capacity ?? 0)}"></label><label>产能单位<select name="capacity_unit">${opt(m.capacity_units, x.capacity_unit || 'orders')}</select></label>
      <label>放行为<select name="release_target">${opt(m.release_targets, x.release_target || 'auto')}</select></label><label style="flex:2">备注<input name="notes" value="${esc(x.notes || '')}"></label></div>
      <p class="muted" id="mpHint"></p><button class="primary" id="mpGo">保存</button>`);
    const hint = () => { $('#mpHint').textContent = $('#mpDM').value === 'aueg' ? '派遣：只有签了派遣合同（Rental 579）的工作包才选这个——客户可以指定工号，AÜG 的全部义务都要履行。' : RULE; };
    $('#mpDM').onchange = hint; hint();
    $('#mpGo').onclick = async () => {
      const b = W.form('#mpF'); b.external_system_id = b.external_system_id || null; b.owner_code = b.owner_code || null;
      const out = await run(() => x.id ? put('/api/v2/work-order-mappings/' + x.id, b) : post('/api/v2/work-order-mappings', b), r => `已保存，${r.remapped} 张工单重新匹配`);
      if (out) { dlg.close(); WO.mappings(); }
    };
  };

  WO.editSystem = async s => {
    const m = await meta(), st = s.settings || {}, cols = st.columns || {};
    const opt = (obj, cur) => Object.entries(obj).map(([k, v]) => `<option value="${esc(k)}" ${k === cur ? 'selected' : ''}>${esc(v)}</option>`).join('');
    modal(`<h3>${s.id ? '编辑' : '登记'}外部系统</h3><p class="muted">这里不放任何密钥或口令。接口凭证在接口阶段加密保存在本仓 WMS，不进 HR。</p>
      <div class="row" id="esF"><label>代码（字母数字${s.id ? '；已有工单后不能改' : ''}）<input name="code" value="${esc(s.code || '')}" placeholder="LX-OWNER1"></label><label>名称<input name="name" value="${esc(s.name || '')}"></label>
      <label>类型<select name="system_type">${opt(m.system_types, s.system_type || 'generic_csv')}</select></label><label>通道<select name="kind">${opt(m.system_kinds, s.kind || 'file')}</select></label>
      <label style="flex:2">合同范围内的货主代码（逗号分隔，空=任意）<input name="owner_scope" value="${esc((s.owners || []).join(', '))}"></label><label class="chk"><input type="checkbox" name="active" ${s.active !== false ? 'checked' : ''}>启用</label></div>
      <div class="row" id="esS"><label class="chk"><input type="checkbox" name="avv_signed" ${st.avv_signed ? 'checked' : ''}>已签 AVV（含终端客户数据的工单才能接）</label>
      <label>默认单据类型<input name="default_doc_type" value="${esc(st.default_doc_type || '')}"></label><label>默认作业类型<select name="default_task_type"><option value="">（无）</option>${opt(m.task_types, st.default_task_type || '')}</select></label>
      <label>默认货主<input name="default_owner_code" value="${esc(st.default_owner_code || '')}"></label>
      <label>分隔符<select name="delimiter"><option value="">自动</option>${[[',', ', 逗号'], [';', '; 分号'], ['\t', '制表符'], ['|', '| 竖线']].map(([k, v]) => `<option value="${esc(k)}" ${st.delimiter === k ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
      <label>编码<select name="encoding">${['auto', 'utf-8', 'gb18030', 'cp1252'].map(k => `<option ${st.encoding === k ? 'selected' : ''}>${k}</option>`).join('')}</select></label></div>
      <h4>列模板（对方表头，空 = 用标准列名或中文别名）</h4><div class="row" id="esC">${m.columns.filter(c => !c.aueg_only).map(c => `<label>${esc(c.label)} <span class="muted">${esc(c.field)}</span><input name="${esc(c.field)}" value="${esc(cols[c.field] || '')}"></label>`).join('')}</div>
      <button class="primary" id="esGo">保存</button>`);
    $('#esGo').onclick = async () => {
      const b = W.form('#esF'), extra = W.form('#esS'), columns = W.form('#esC');
      b.settings = Object.assign({}, st, extra, {columns: Object.fromEntries(Object.entries(columns).filter(([, v]) => v))});
      const out = await run(() => s.id ? put('/api/v2/external-systems/' + s.id, b) : post('/api/v2/external-systems', b), '已保存');
      if (out) { dlg.close(); WO.mappings(); }
    };
  };

  window.WO = WO;
})();
