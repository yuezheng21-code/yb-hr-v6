/* Transload (快拆) pages shared by the console and the client portal. Uses the page's global
   `main()`, `modal(html)` and `act(label, fn, cls)` helpers and the W library. */
(function () {
  const {$, $$, esc, get, post, put, run, table, badge, dt} = W;
  const S = W.statusMap;
  const TL = {};
  const staff = () => W.me && W.me.role !== 'client';
  const enc = encodeURIComponent;
  const parseTab = txt => txt.split('\n').map(l => l.split(/\t|,|;/).map(x => x.trim())).filter(x => x[0]);

  TL.containers = async () => {
    const rows = await get('/api/v2/transload/containers');
    const n = x => rows.filter(r => r.status === x).length, diff = rows.filter(r => r.status !== 'closed' && r.stats.total.boxes_difference).length;
    main().innerHTML = W.guide({title: '快拆柜的流程', page: '快拆柜', jamAt: 5, facts: {预报中: n('forecast'), 卸柜中: n('gated_in'), 已结柜: n('closed'), 箱数有差异: diff},
      warnings: diff ? [`${diff} 个柜子实收箱数和预报不一致`] : [],
      steps: [{label: '柜子预报 + 托唛', n: n('forecast'), state: n('forecast') ? 'cur' : 'done', help: '客户 / 仓库「新建柜子预报」：粘贴每个目的仓的托数、箱数、方数 → 生成托唛打印贴托。托数可以追加。'},
        {label: '入仓预约', state: 'done', v: 'bookings', help: '整柜到仓前做预约并确认时段；到仓在月台报到。'},
        {label: '收柜 · 逐托收货', n: n('gated_in'), state: n('gated_in') ? 'cur' : 'done', help: '收柜拍闭门 / 开门 / 铅封照（客户要求时录开柜视频）；每托扫托唛录实收箱数，混货箱按箱号清单识别。'},
        {label: '箱数差异', n: diff, state: diff ? 'bad' : 'done', help: '实收 ≠ 预报的目的仓先核对再结柜；差异自动通知客户。'},
        {label: '结柜', state: n('gated_in') ? 'todo' : 'done', help: '全部托收完「结柜」：拆柜费记账，托盘进「发运计划」。'},
        {label: '装车出库', state: 'todo', v: 'tlloads', help: '按目的仓建发运计划 → 扫托唛装车 → 发运；统计在「快拆统计」。'}]})
    + `<div class="card"><div class="bar"><h2 class="grow" style="margin:0">快拆柜（预报 · 托唛 · 收柜/结柜）</h2>${act('新建柜子预报', TL.newContainer, 'primary')}</div>
    ${table(rows, [['container_no', '柜号'], ['client_code', '客户'], ['container_size', '柜型'], ['arrival_date', '到柜日期'], [r => badge(r.status, S), '状态'],
      [r => `${r.stats.total.received}/${r.stats.total.pallets}`, '已收/托'], [r => `${r.stats.total.boxes_received}/${r.stats.total.boxes_forecast}`, '实收/预报箱'],
      [r => r.stats.total.boxes_difference ? badge((r.stats.total.boxes_difference > 0 ? '+' : '') + r.stats.total.boxes_difference, {x: 'bad'}) : '', '差异'],
      [r => `${r.stats.total.loaded}`, '已出库托'], [r => act('详情', () => TL.detail(r.id)), '']], {empty: '还没有快拆柜预报'})}</div>`;
    W.guideBind(main(), v => show(v));
  };

  TL.newContainer = () => {
    modal(`<h3>新建快拆柜预报</h3><div class="row" id="tlF">${staff() ? '<label>客户代码<input name="client_code"></label>' : ''}<label>柜号（提单号/封号）<input name="container_no"></label>
    <label>柜型<select name="container_size"><option></option><option>20GP</option><option>40GP</option><option>40HQ</option><option>45HQ</option></select></label><label>到柜日期<input name="arrival_date" type="date"></label></div>
    <label>柜内预报明细（从 Excel 直接粘贴，每行：目的仓 Tab 托盘数(预估) Tab 总箱数 Tab 总方数）<textarea id="tlD" rows="6" placeholder="FRA1	10	320	18.5"></textarea></label>
    <label>箱号清单（可选，每行：箱号 Tab 目的仓；用于逐箱扫码时识别混货）<textarea id="tlB" rows="3"></textarea></label>
    <p class="muted">托盘数是预估：之后可随时追加托唛（编号顺延不重复），未用的托唛可以废弃。收货时逐托录入实收箱数，按目的仓与预报总箱数对比。</p><button class="primary" id="tlGo">生成预报 + 托唛</button>`);
    $('#tlGo').onclick = async () => {
      const b = W.form('#tlF'); if (!b.arrival_date) delete b.arrival_date;
      b.dests = parseTab($('#tlD').value).map(([dest, p, bx, c]) => ({dest, pallets: Number(p || 0), boxes: Number(bx || 0), cbm: Number(c || 0)}));
      b.box_list = parseTab($('#tlB').value).map(([code, dest]) => ({code, dest: dest || ''}));
      const r = await run(() => post('/api/v2/transload/containers', b), x => `已生成 ${x.pallets.length} 个托唛`);
      if (r) { dlg.close(); TL.detail(r.id); }
    };
  };

  TL.print = async (cid, codes, reason) => {
    let q = codes && codes.length ? `codes=${enc(codes.join(','))}&` : '';
    if (reason) q += `reason=${enc(reason)}&`;
    const how = await run(() => W.printLabels(`/api/v2/transload/containers/${cid}/labels?${q}`, {name: 'pallet-marks'}));
    if (how) W.toast(how === 'html' ? '已打开打印窗口（100×100 标签）' : how === 'browserprint' ? '已发送到 Zebra 打印机' : '已下载打印文件（.prn），用打印机工具发送', true);
    return how;
  };

  TL.detail = async (id) => {
    const c = await get('/api/v2/transload/containers/' + id);
    const st = c.stats;
    const canEdit = !['closed', 'cancelled'].includes(c.status);
    modal(`${W.statusFlow(['forecast', 'gated_in', 'closed'], {forecast: '预报', gated_in: '已收柜 · 卸柜中', closed: '已结柜'}, c.status === 'cancelled' ? 'forecast' : c.status, c.status === 'cancelled' ? 'forecast' : null)}<h3>${esc(c.container_no)} ${badge(c.status, S)} <span class="muted">${esc(c.client_code)} · ${esc(c.container_size)} · 到柜 ${esc(c.arrival_date || '-')}</span></h3>
    <div class="bar">${act('打印未打印托唛', async () => { if (await TL.print(c.id)) TL.detail(id); }, 'primary')}${act('补打选中托唛', async () => {
      const codes = $$('.tlsel').filter(x => x.checked).map(x => x.value); if (!codes.length) return W.toast('先勾选托唛', false);
      const reason = prompt('补打原因（必填，例如：标签破损）'); if (!reason) return; if (await TL.print(c.id, codes, reason)) TL.detail(id);
    })}${canEdit ? act('追加托唛', () => TL.append(c)) + act('废弃全部未收货托唛', async () => { if (confirm('废弃所有未收货的托唛？') && await run(() => post(`/api/v2/transload/containers/${c.id}/void-unused`), r => `已废弃 ${r.voided} 个`)) TL.detail(id); }, 'danger') + act('导入箱号清单', () => TL.boxList(c)) : ''}
    ${staff() && c.status === 'forecast' ? act('收柜（拍照）', () => TL.gateIn(c), 'primary') : ''}${staff() && c.status === 'gated_in' ? act('结柜（拍空柜照）', () => TL.close(c), 'primary') : ''}
    ${c.status === 'forecast' ? act('取消预报', async () => { if (confirm('取消该柜预报？') && await run(() => post(`/api/v2/transload/containers/${c.id}/cancel`), '已取消')) TL.detail(id); }, 'danger') : ''}</div>
    <h3>按目的仓对比（以总箱数为准）</h3>${table(st.by_dest, [['dest', '目的仓'], ['pallets_forecast', '预报托'], ['pallets', '托唛'], ['received', '已收托'], ['putaway', '已上架'], ['loaded', '已出库'], ['void', '废弃'],
      ['boxes_forecast', '预报箱'], ['boxes_received', '实收箱'], [r => r.boxes_difference ? badge((r.boxes_difference > 0 ? '+' : '') + r.boxes_difference, {x: 'bad'}) : '✓', '差异'], ['cbm_forecast', '预报方']])}
    <h3>托盘明细 <span class="muted">箱号清单 ${c.box_list_count} 条</span></h3>${table(c.pallets, [[p => p.status === 'void' ? '' : `<input type="checkbox" class="tlsel" value="${esc(p.code)}">`, ''], ['label', '托盘号'], [p => badge(p.status, S) + (p.needs_return ? ' ' + badge('待回库确认', {x: 'bad'}) : '') + (p.remainder_of ? ' ' + badge('余托', {x: 'info'}) : ''), '状态'],
      [p => p.status === 'created' ? (p.scanned_boxes ? p.scanned_boxes + '（扫码中）' : '') : p.actual_boxes, '实收箱'], ['receive_mode', '方式'], ['location', '库位'], ['plan_no', '计划'], ['print_count', '打印次数'], [p => dt(p.received_at), '收货时间'],
      [p => p.status === 'created' && canEdit ? act('废弃', async () => { if (await run(() => post(`/api/v2/transload/pallets/${enc(p.code)}/void`), '已废弃')) TL.detail(id); }, 'danger') : p.status === 'void' && canEdit ? act('恢复', async () => { if (await run(() => post(`/api/v2/transload/pallets/${enc(p.code)}/unvoid`), '已恢复')) TL.detail(id); }) : '', '']])}
    <h3>照片</h3><div>${W.photoStrip(c.photos) || '<span class="muted">暂无</span>'}</div>`);
    W.loadPhotos($('#dlgBody'));
  };

  TL.append = (c) => {
    const dests = c.stats.by_dest.map(d => d.dest);
    modal(`<h3>追加托唛 ${esc(c.container_no)}</h3><div class="row" id="apF"><label>目的仓<input name="dest" list="apL" value="${esc(dests[0] || '')}"><datalist id="apL">${dests.map(d => `<option>${esc(d)}</option>`).join('')}</datalist></label><label>追加数量<input name="count" type="number" value="1"></label><label>每托方数（可空）<input name="cbm_per_pallet" type="number" step="0.01"></label></div>
    <p class="muted">托盘号从该目的仓当前最大号顺延，永不重复。</p><button class="primary" id="apGo">追加并打印</button>`);
    $('#apGo').onclick = async () => { const r = await run(() => post(`/api/v2/transload/containers/${c.id}/append`, W.form('#apF')), x => `已追加 ${x.created.length} 个`); if (r) { await TL.print(c.id); TL.detail(c.id); } };
  };

  TL.boxList = (c) => {
    modal(`<h3>导入箱号清单 ${esc(c.container_no)}</h3><label>每行：箱号 Tab 目的仓<textarea id="blT" rows="10"></textarea></label><button class="primary" id="blGo">导入</button>`);
    $('#blGo').onclick = async () => { const lines = parseTab($('#blT').value).map(([code, dest]) => ({code, dest: dest || ''})); if (await run(() => post(`/api/v2/transload/containers/${c.id}/box-list`, {lines}), r => `新增 ${r.added}，更新 ${r.updated}`)) TL.detail(c.id); };
  };

  TL.photos = async (kinds, title) => {
    const r = await W.photoSheet(title || '拍照', kinds);
    return r ? r.ids : null;
  };

  TL.gateIn = async (c) => {
    const need = await W.get(`/api/v2/photo-requirements?step=container_in&client_code=${encodeURIComponent(c.client_code || '')}`);
    const r = await W.photoSheet('收柜 ' + c.container_no, need,
      [{name: 'seal_no', label: '铅封号（可空）'}, {name: 'seal_intact', label: '铅封完好', type: 'check', value: true}]); if (!r) return;
    if (await run(() => post(`/api/v2/transload/containers/${c.id}/gate-in`, {photo_ids: r.ids, seal_no: r.values.seal_no, seal_intact: r.values.seal_intact}), '已收柜，可以开始扫码收货')) TL.detail(c.id);
  };

  TL.close = async (c) => {
    const left = c.pallets.filter(p => p.status === 'created').length;
    if (left && !confirm(`该柜还有 ${left} 个托盘未收货，确认仍要结柜？结柜后不能再收货，未收托唛将作废并通知客户。`)) return;
    const ids = await TL.photos([['empty', '空柜照']]); if (!ids) return;
    if (await run(() => post(`/api/v2/transload/containers/${c.id}/close`, {photo_ids: ids, confirm_incomplete: !!left}), '已结柜')) TL.detail(c.id);
  };

  TL.plans = async () => {
    const rows = await get('/api/v2/transload/plans');
    main().innerHTML = `<div class="card"><div class="bar"><h2 class="grow" style="margin:0">快拆出库计划</h2>${act('新建出库计划', TL.newPlan, 'primary')}</div>
    <p class="muted">只能选择已收货、未出库的托盘；装车时只有计划内的托唛能扫码装车。计划少了可在装车时临时增补（需原因），计划多了在这里移除。</p>
    ${table(rows, [['plan_no', '计划号'], ['client_code', '客户'], ['dest', '目标仓'], [r => badge(r.status, S), '状态'], ['pallet_count', '托数'], ['boxes', '箱数'], [r => r.loading ? `${esc(r.loading.load_no)} ${badge(r.loading.status, S)}` : '', '装车单'], [r => dt(r.created_at), '创建'],
      [r => act('明细', () => TL.planDetail(r.id)) + (r.status === 'open' ? act('取消', async () => { if (await run(() => post(`/api/v2/transload/plans/${r.id}/cancel`), '已取消')) TL.plans(); }, 'danger') : ''), '']], {empty: '暂无出库计划'})}</div>`;
  };

  TL.newPlan = async () => {
    modal(`<h3>新建出库计划</h3><div class="row"><label>目标仓（必填）<input id="npD"></label><label>筛选柜子<select id="npC"><option value="">全部</option></select></label></div><div class="bar">${act('加载可出库托盘', load)}</div><div id="npList"></div>
    <label>备注<input id="npN"></label>${W.me.role === 'admin' ? '<label>目的仓不一致的放行原因（管理员）<input id="npO"></label>' : ''}<button class="primary" id="npGo">生成出库计划</button>`);
    const cs = await get('/api/v2/transload/containers');
    $('#npC').innerHTML += cs.filter(c => c.status !== 'cancelled').map(c => `<option value="${c.id}">${esc(c.container_no)}</option>`).join('');
    async function load() {
      const rows = await get(`/api/v2/transload/plannable?dest=${enc($('#npD').value)}&container_id=${$('#npC').value}`);
      $('#npList').innerHTML = table(rows, [[p => `<input type="checkbox" class="npsel" value="${esc(p.code)}" checked>`, ''], ['container_no', '柜号'], ['label', '托盘'], ['actual_boxes', '箱数'], ['location', '库位'], [p => dt(p.received_at), '收货']], {empty: '没有可出库的托盘'});
    }
    $('#npGo').onclick = async () => {
      const codes = $$('.npsel').filter(x => x.checked).map(x => x.value); if (!codes.length) return W.toast('请选择托盘', false);
      if (await run(() => post('/api/v2/transload/plans', {dest: $('#npD').value, pallet_codes: codes, notes: $('#npN').value, override_reason: $('#npO') ? $('#npO').value : ''}), r => `已生成 ${r.plan_no}`)) { dlg.close(); TL.plans(); }
    };
  };

  TL.planDetail = async (pid) => {
    const p = (await get('/api/v2/transload/plans')).find(x => x.id === pid);
    modal(`<h3>${esc(p.plan_no)} → ${esc(p.dest)} ${badge(p.status, S)}</h3><p class="muted">${p.pallet_count} 托 / ${p.boxes} 箱</p>
    ${table(p.pallets, [['container_no', '柜号'], ['label', '托盘'], ['actual_boxes', '箱数'], ['location', '库位'], [x => badge(x.status, S) + (x.temp_added ? ' ' + badge('临时增补', {x: 'warn'}) : ''), '状态'], ['reason', '原因'],
      [x => ['open', 'loading'].includes(p.status) && x.status !== 'loaded' ? act('移除', async () => { if (confirm(p.status === 'loading' ? '该计划正在装车：若此托已上车，移除后必须拉回原库位并确认。继续？' : '从计划移除？') && await run(() => post(`/api/v2/transload/plans/${pid}/remove`, {codes: [x.code]}), '已移除')) TL.planDetail(pid); }, 'danger') : '', '']])}`);
  };

  TL.loads = async () => {
    const rows = await get('/api/v2/transload/loadings');
    main().innerHTML = `<div class="card"><h2>装车记录（出库单）</h2><p class="muted">装车在 PDA 操作：拍车牌照、垛口照 → 选出库计划 → 逐托扫码 → 拍柜满照结束。</p>
    ${table(rows, [['load_no', '出库单'], ['plan_no', '计划'], ['client_code', '客户'], ['dest', '目标仓'], ['dock', '垛口'], ['vehicle_no', '车牌'], [r => badge(r.status, S), '状态'], ['pallets', '托'], ['boxes', '箱'], [r => dt(r.started_at), '开始'], [r => dt(r.ended_at), '结束'],
      [r => act('明细', () => TL.loadDetail(r)), '']], {empty: '暂无装车记录'})}</div>`;
  };

  TL.loadDetail = (r) => {
    modal(`<h3>${esc(r.load_no)} ${badge(r.status, S)}</h3><p class="muted">${esc(r.plan_no)} → ${esc(r.dest)} · 垛口 ${esc(r.dock)} · ${esc(r.vehicle_no)}</p>
    ${table(r.items, [['container_no', '柜号'], ['label', '托盘'], ['boxes', '装车箱数'], [x => x.split_from_boxes ? `尾托：${x.split_from_boxes} → ${x.boxes}，余托 ${esc(x.remainder || '')}` : '', '拆托']])}
    ${r.not_loaded.length ? '<h3>计划内未装车</h3>' + table(r.not_loaded, [['label', '托盘'], ['actual_boxes', '箱数'], ['location', '库位']]) : ''}
    ${r.pending_returns.length ? '<h3>待回库确认</h3>' + table(r.pending_returns, [['label', '托盘'], ['location', '原库位']]) : ''}
    <h3>照片</h3>${W.photoStrip(r.photos) || '<span class="muted">暂无</span>'}`);
    W.loadPhotos($('#dlgBody'));
  };

  TL.stats = async () => {
    const d = await get('/api/v2/transload/stats');
    main().innerHTML = `<div class="card"><div class="bar"><h2 class="grow" style="margin:0">快拆统计对比</h2><span class="muted">在库 ${d.in_stock.pallets} 托 / ${d.in_stock.boxes} 箱</span>${act('导出托盘明细 CSV', () => W.download('/api/v2/transload/pallets.csv', 'transload-pallets.csv'))}</div>
    ${table(d.rows, [['container_no', '柜号'], ['client_code', '客户'], [r => badge(r.status, S), '柜状态'], ['dest', '目的仓'], ['boxes_forecast', '预报箱'], ['boxes_received', '实收箱'],
      [r => r.boxes_difference ? badge((r.boxes_difference > 0 ? '+' : '') + r.boxes_difference, {x: 'bad'}) : '✓', '差异'], ['pallets', '托'], ['received', '已收'], ['loaded', '已出库'], ['boxes_loaded', '出库箱'], ['void', '废弃']], {empty: '暂无数据'})}</div>`;
  };

  window.TL = TL;
})();
