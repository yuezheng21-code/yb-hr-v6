/* Inbound booking (入仓预约) and dock scheduling board (月台调度) for the console and the client portal.
   Uses the page's global main/modal/act and the W library. */
(function () {
  const {$, $$, esc, get, post, put, run, table, badge, form, dt} = W;
  const YD = {};
  const staff = () => W.me && W.me.role !== 'client';
  const today = () => new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  const BK = {requested: ['待排期', 'warn'], scheduled: ['已排期·待确认', 'info'], confirmed: ['已确认', 'ok'], arrived: ['已到仓', 'info'],
    completed: ['已完成', 'ok'], rejected: ['已拒绝', 'mute'], cancelled: ['已取消', 'mute'], no_show: ['未到', 'bad']};
  const bk = s => badge((BK[s] || [s])[0], {x: (BK[s] || [0, ''])[1]});
  const KIND = {delivery: '送货', pickup: '提柜', outbound: '出库提货'};

  /* ── bookings ── */
  YD.bookings = async () => {
    const day = $('#bkDay')?.value || '', st = $('#bkSt')?.value ?? (staff() ? 'requested,scheduled,confirmed,arrived' : '');
    const rows = await get(`/api/v2/bookings?${day ? 'day=' + day + '&' : ''}status=${encodeURIComponent(st)}`);
    const n = x => rows.filter(b => b.status === x).length;
    main().innerHTML = W.guide({title: '入仓预约的流程', page: '入仓预约', jamAt: 8, facts: {待排期: n('requested'), 待确认: n('scheduled'), 已确认: n('confirmed'), 已到仓: n('arrived')},
      steps: [{label: '申请', n: n('requested'), state: n('requested') ? (staff() ? 'cur' : 'done') : 'done', help: '客户 / 船司 / 车行「新建预约」：货物类型、柜号或车牌、期望日期和时段，关联入库单或快拆柜。包裹入仓不需要预约。'},
        {label: '仓库排期', n: n('requested'), state: n('requested') && staff() ? 'cur' : 'done', help: '仓库按「时段作业能力」排时段并生成预约号；超能力要写原因。'},
        {label: '申请方确认', n: n('scheduled'), state: n('scheduled') ? 'cur' : 'done', help: '申请方「确认时段」，或「时段不行」退回重排。电话确认的由仓库代确认并写明谁确认。'},
        {label: '到仓报到', n: n('confirmed'), state: n('confirmed') ? 'todo' : 'done', help: '当天司机到仓在「月台实时监控」报到；无预约、非当天、未确认的需要管理员写放行原因。'},
        {label: '月台作业', state: 'todo', v: 'yard', help: '分配月台 → 卸货 / 装货 → 作业完成通知司机 → 司机签出；甩柜的移到堆场。'}]})
    + `<div class="card"><div class="bar"><h2 class="grow" style="margin:0">入仓预约</h2><input type="date" id="bkDay" value="${esc(day)}" style="width:auto">
    <select id="bkSt"><option value="requested,scheduled,confirmed,arrived">进行中</option><option value="requested">待排期</option><option value="scheduled">待确认</option><option value="confirmed">已确认</option><option value="">全部</option></select><button id="bkGo">查询</button>
    ${act('新建预约', YD.newBooking, 'primary')}${W.me.role === 'admin' ? act('时段作业能力', YD.rules) : ''}</div>
    <p class="muted">客户 / 船司 / 车行申请 → 仓库按作业能力排时段并生成预约号 → 申请方确认 → 到仓当天出现在月台实时监控图。包裹入仓无需预约：在入库单预报物流单号，到货逐个扫描核对。</p>
    ${table(rows, [['booking_no', '预约号'], ['client_code', '客户'], [b => esc(b.requester_type === 'client' ? '客户' : b.requester_type === 'shipping_line' ? '船司' : b.requester_type === 'trucker' ? '车行' : '仓库') + (b.requester_name ? ' · ' + esc(b.requester_name) : ''), '申请方'],
      [b => esc(b.cargo_type) + (b.container_size ? ' ' + esc(b.container_size) : ''), '类型'], [b => esc(b.container_no) + (b.vehicle_no ? '<br>' + esc(b.vehicle_no) : ''), '柜号 / 车牌'], [b => esc(b.asn_no || b.transload_no), '入库单 / 快拆柜'],
      [b => esc(b.requested_date || '') + ' ' + esc(b.requested_window || ''), '期望'], [b => esc(b.slot_local || ''), '预约时段'], [b => bk(b.status) + (b.capacity_override ? ' ' + badge('超能力', {x: 'warn'}) : ''), '状态'],
      [b => (W.me.role === 'admin' && ['requested', 'scheduled', 'confirmed'].includes(b.status) ? act(b.status === 'requested' ? '排期' : '改期', () => YD.schedule(b), b.status === 'requested' ? 'primary' : '') : '')
        + (b.status === 'scheduled' ? act(staff() ? '代确认' : '确认时段', () => YD.confirm(b), 'primary') + act('时段不行', () => YD.decline(b)) : '')
        + (['requested', 'scheduled', 'confirmed'].includes(b.status) ? act(staff() && b.status === 'requested' ? '拒绝' : '取消', async () => { const reason = prompt('原因'); if (reason && await run(() => post(`/api/v2/bookings/${b.id}/cancel`, {reason}), '已更新')) YD.bookings(); }, 'danger') : ''), '']], {empty: '没有预约'})}</div>`;
    W.guideBind(main(), v => show(v));
    $('#bkSt').value = st; $('#bkGo').onclick = YD.bookings;
  };

  YD.newBooking = async () => {
    const asns = (await get('/api/v2/inbound')).filter(a => ['draft', 'submitted'].includes(a.status));
    const tls = (await get('/api/v2/transload/containers')).filter(c => c.status === 'forecast');
    modal(`<h3>新建入仓预约</h3><div class="row" id="nbF">${staff() ? `<label>客户代码<input name="client_code"></label><label>申请方<select name="requester_type"><option value="client">客户</option><option value="shipping_line">船司</option><option value="trucker">车行</option><option value="warehouse">仓库</option></select></label><label>申请方名称<input name="requester_name"></label><label>联系方式<input name="requester_contact"></label>` : ''}
    <label>类型<select name="cargo_type"><option value="container">整柜</option><option value="truck">卡车 / 散货</option><option value="van">厢式货车</option></select></label>
    <label>绑定入库单<select name="asn_no"><option value=""></option>${asns.map(a => `<option value="${esc(a.asn_no)}">${esc(a.asn_no)} ${esc(a.container_no)} ${esc(a.client_code)}</option>`).join('')}</select></label>
    <label>绑定快拆柜<select name="transload_no"><option value=""></option>${tls.map(c => `<option value="${esc(c.container_no)}">${esc(c.container_no)} ${esc(c.client_code)}</option>`).join('')}</select></label>
    <label>柜号<input name="container_no" placeholder="绑定入库单时自动带出"></label><label>柜型<select name="container_size"><option></option><option>20GP</option><option>40GP</option><option>40HQ</option><option>45HQ</option></select></label><label>车牌<input name="vehicle_no"></label>
    <label>预计托数<input name="expected_pallets" type="number"></label><label>预计箱数<input name="expected_boxes" type="number"></label><label>期望日期<input name="requested_date" type="date" value="${today()}"></label><label>期望时段<input name="requested_window" placeholder="08:00-10:00 / 上午"></label></div>
    <label>备注<input id="nbN"></label><div id="nbSlots" class="muted"></div><button class="primary" id="nbGo">提交申请</button>`);
    const showSlots = async () => {
      const f = form('#nbF'); if (!f.requested_date) return;
      const slots = await get(`/api/v2/booking-slots?day=${f.requested_date}&cargo_type=${f.cargo_type}&days=3`).catch(() => []);
      $('#nbSlots').innerHTML = slots.length ? '可用时段参考：' + slots.filter(s => !s.past).map(s => `${s.date.slice(5)} ${s.start}-${s.end} ${s.free > 0 ? '余 ' + s.free : '<b style="color:#a3361b">满</b>'}`).join(' · ') : '该日期未配置接货时段';
    };
    $$('#nbF [name=requested_date], #nbF [name=cargo_type]').forEach(x => x.onchange = showSlots); showSlots();
    $('#nbGo').onclick = async () => { const b = form('#nbF'); b.notes = $('#nbN').value; if (await run(() => post('/api/v2/bookings', b), x => '已提交 ' + x.booking_no)) { dlg.close(); YD.bookings(); } };
  };

  YD.schedule = async (b) => {
    const day0 = b.requested_date || today();
    modal(`<h3>排期 ${esc(b.booking_no)}</h3><p class="muted">${esc(b.client_code)} · ${esc(b.cargo_type)} ${esc(b.container_no || b.vehicle_no)} · 期望 ${esc(b.requested_date || '')} ${esc(b.requested_window || '')}</p>
    <div class="bar"><input type="date" id="scDay" value="${day0}" style="width:auto"><button id="scLoad">查看时段</button></div><div id="scSlots"></div>
    <label>超出作业能力的放行原因（满档时必填）<input id="scOv"></label>`);
    const load = async () => {
      const slots = await get(`/api/v2/booking-slots?day=${$('#scDay').value}&cargo_type=${b.cargo_type}`);
      $('#scSlots').innerHTML = slots.length ? table(slots, [[s => `${s.start}–${s.end}`, '时段'], ['capacity', '能力'], ['used', '已排'], [s => s.free > 0 ? badge('余 ' + s.free, {x: 'ok'}) : badge('满', {x: 'bad'}), ''],
        [s => s.past ? '已过' : `<button class="sm primary" data-st="${s.start}">排到此时段</button>`, '']]) : '<div class="empty">该日未配置接货时段（时段作业能力）</div>';
      $$('[data-st]').forEach(x => x.onclick = async () => { if (await run(() => post(`/api/v2/bookings/${b.id}/schedule`, {day: $('#scDay').value, start: x.dataset.st, override_reason: $('#scOv').value}), r => `已排期 ${r.slot_local}，等待申请方确认`)) { dlg.close(); YD.bookings(); } });
    };
    $('#scLoad').onclick = load; load();
  };
  YD.confirm = async (b) => { const by = staff() ? prompt('谁确认的？（如：MSC 调度 张三 电话确认）') : ''; if (staff() && !by) return; if (await run(() => post(`/api/v2/bookings/${b.id}/confirm`, {confirmed_by: by || ''}), '已确认')) YD.bookings(); };
  YD.decline = async (b) => { const reason = prompt('为什么不能用这个时段？'); if (!reason) return; const d = prompt('新的期望日期（YYYY-MM-DD，可空）', b.requested_date || '') || null; const w = prompt('新的期望时段（可空）', '') || ''; if (await run(() => post(`/api/v2/bookings/${b.id}/decline`, {reason, requested_date: d, requested_window: w}), '已退回仓库重新排期')) YD.bookings(); };

  YD.rules = async () => {
    const rules = await get('/api/v2/booking-slot-rules');
    const days = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];
    const text = rules.map(r => `${r.weekday + 1},${r.start},${r.end},${r.cargo_type},${r.capacity}`).join('\n');
    modal(`<h3>接货时段与作业能力</h3><p class="muted">每行：星期(1=周一…7=周日),开始,结束,类型(container/truck/any),能力(该时段最多接几个)。例：<code>1,08:00,10:00,container,2</code>。保存会整体替换。</p>
    <textarea id="srT" rows="14" class="mono">${esc(text)}</textarea><div class="bar" style="margin-top:8px"><button id="srTpl">填入示例：周一至周五 4 个时段，柜 2 / 卡车 3</button><button class="primary" id="srGo">保存</button></div>
    ${table(rules, [[r => days[r.weekday], '星期'], [r => r.start + '–' + r.end, '时段'], ['cargo_type', '类型'], ['capacity', '能力']], {empty: '尚未配置'})}`);
    $('#srTpl').onclick = () => { const w = [['08:00', '10:00'], ['10:00', '12:00'], ['13:00', '15:00'], ['15:00', '17:00']]; $('#srT').value = [1, 2, 3, 4, 5].flatMap(d => w.flatMap(([a, b]) => [`${d},${a},${b},container,2`, `${d},${a},${b},truck,3`])).join('\n'); };
    $('#srGo').onclick = async () => {
      const body = $('#srT').value.split('\n').map(l => l.split(/[,;\t]/).map(x => x.trim())).filter(x => x[0]).map(([d, s, e, c, n]) => ({weekday: Number(d) - 1, start: s, end: e, cargo_type: c || 'any', capacity: Number(n || 0)}));
      if (await run(() => put('/api/v2/booking-slot-rules', body), '已保存')) dlg.close();
    };
  };

  /* ── dock board ── */
  YD.board = async () => {
    clearTimeout(YD._t);
    const d = await get('/api/v2/yard/board');
    const card = (v) => `<div style="margin-top:6px"><b>${esc(v.vehicle_no || v.container_no || v.description)}</b> ${v.container_no && v.vehicle_no ? esc(v.container_no) : ''} ${badge(KIND[v.kind] || v.kind, {x: 'info'})}${v.status === 'dropped' ? ' ' + badge(v.empty_container ? '空柜' : '甩柜', {x: 'warn'}) : ''}
      <div class="muted">${esc(v.client_code)} ${esc(v.booking_no)} · ${v.minutes} 分钟${v.late_minutes > 0 ? ' · 超出预约时段 ' + v.late_minutes + ' 分' : v.late_minutes < -60 ? ' · 提前 ' + (-v.late_minutes) + ' 分' : ''}</div>
      ${v.progress ? `<div class="muted">${esc(v.progress.ref)}：${v.progress.done}/${v.progress.total} ${esc(v.progress.unit)}</div><div style="height:6px;background:#eef2f6;border-radius:4px"><div style="height:6px;border-radius:4px;background:#1c2430;width:${Math.min(100, v.progress.total ? Math.round(v.progress.done / v.progress.total * 100) : 0)}%"></div></div>` : ''}
      <div class="bar" style="margin:6px 0 0">${v.status === 'at_dock' ? act('作业完成·通知司机', () => YD.act(v, 'done'), 'primary') + act('甩柜', () => YD.drop(v)) : ''}${v.status === 'done' ? act('司机签出', () => YD.act(v, 'check-out'), 'primary') + act('甩柜', () => YD.drop(v)) : ''}${v.status === 'dropped' ? act('移到堆场', () => YD.park(v)) + (v.empty_container ? '' : act('已卸空', () => YD.act(v, 'empty'))) : ''}${act('司机单', () => window.open(`/api/v2/yard/visits/${v.id}/slip`), '')}</div></div>`;
    const atDock = d.docks.filter(k => k.status !== 'free').length, late = d.expected.filter(b => b.late).length;
    main().innerHTML = W.guide({title: '月台的流程', page: '月台实时监控', jamAt: 4, facts: {等待区: d.waiting.length, 占用月台: atDock, 今日预约未到: d.expected.length, 已过时段: late, 甩柜_堆场: d.dropped.length, 今日签出: d.checked_out_today},
      warnings: [late ? `${late} 个预约已过时段还没到` : '', d.dropped.filter(v => v.status === 'dropped').length ? `${d.dropped.filter(v => v.status === 'dropped').length} 个甩柜还占着月台，移到堆场` : ''].filter(Boolean),
      steps: [{label: '报到', n: d.expected.length, state: d.expected.length ? 'cur' : 'done', help: '司机到仓按预约号「到仓报到」；无预约 / 提柜用对应按钮。报到后打印司机单（二维码），司机手机能看进度。'},
        {label: '等待区', n: d.waiting.length, state: d.waiting.length ? 'cur' : 'done', help: '有空月台就点「→ 月台」分配；按预约时段先后，到得早不插队。'},
        {label: '月台作业', n: atDock, state: atDock ? 'cur' : 'done', help: '卸货 / 装货，进度在卡片上。做完点「作业完成·通知司机」。'},
        {label: '签出', state: 'todo', help: '司机取单离场「司机签出」，月台释放。'},
        {label: '甩柜 / 堆场', n: d.dropped.length, state: d.dropped.some(v => v.status === 'dropped') ? 'bad' : 'done', help: '甩柜先「移到堆场」释放月台；重柜卸空后点「已卸空」，提柜走「提柜报到」。'}]})
    + `<div class="card"><div class="bar"><h2 class="grow" style="margin:0">月台实时监控 <span class="muted">${esc(d.date)} · 今日已签出 ${d.checked_out_today}</span></h2>${act('报到（无预约/出库提货）', () => YD.checkIn({}), '')}${act('提柜报到', () => YD.checkIn({kind: 'pickup'}))}${act('刷新', YD.board)}</div>
    ${MAPS.yardPlan(d)}</div>
    <div class="card"><h3 style="margin-top:0">等待区（${d.waiting.length}）</h3>${table(d.waiting, [['visit_no', '到访'], [v => esc(KIND[v.kind] || v.kind), '类型'], ['vehicle_no', '车牌'], ['container_no', '柜号'], ['client_code', '客户'], ['booking_no', '预约'], [v => v.minutes + ' 分钟', '已等'],
      [v => d.docks.filter(k => k.status === 'free').map(k => `<button class="sm" data-as="${v.id}" data-dock="${esc(k.dock)}">→ ${esc(k.dock)}</button>`).join(' ') || '<span class="muted">无空闲月台</span>', '分配月台'], [v => act('离场', () => YD.cancel(v), 'danger'), '']], {empty: '无车辆等待'})}</div>
    <div class="card"><h3 style="margin-top:0">今日预约未到（${d.expected.length}）</h3>${table(d.expected, [['booking_no', '预约号'], [b => esc(b.slot_local) + (b.late ? ' ' + badge('已过时段', {x: 'bad'}) : ''), '时段'], ['client_code', '客户'], [b => esc(b.container_no || ''), '柜号'], ['vehicle_no', '车牌'], [b => esc(b.asn_no || b.transload_no), '单号'], [b => bk(b.status), '状态'], [b => act('到仓报到', () => YD.checkIn({booking_no: b.booking_no, container_no: b.container_no, vehicle_no: b.vehicle_no}), 'primary'), '']], {empty: '今日预约都已到仓'})}</div>
    <div class="card"><h3 style="margin-top:0">甩柜 / 堆场（${d.dropped.length}）</h3>${table(d.dropped, [['container_no', '柜号'], ['description', '描述'], [v => v.status === 'dropped' ? badge('月台 ' + v.dock, {x: 'bad'}) : badge('堆场', {x: 'info'}), '位置'], [v => v.empty_container ? '空柜' : '重柜', ''], ['client_code', '客户'], [v => dt(v.dropped_at), '甩柜时间'],
      [v => (v.status === 'parked' ? d.docks.filter(k => k.status === 'free').slice(0, 3).map(k => `<button class="sm" data-as="${v.id}" data-dock="${esc(k.dock)}">回月台 ${esc(k.dock)}</button>`).join(' ') : ''), '']], {empty: '无甩柜'})}</div>`;
    MAPS.wireYard(d, card, YD.board);
    $$('[data-as]').forEach(b => b.onclick = async () => { if (await run(() => post(`/api/v2/yard/visits/${b.dataset.as}/assign`, {dock_code: b.dataset.dock}), `已分配 ${b.dataset.dock}`)) YD.board(); });
    W.guideBind(main(), v => show(v));
    YD._t = setTimeout(() => { if ($('#side a.on')?.dataset.v === 'yard' && !dlg.open) YD.board().catch(() => {}); }, 20000);
  };
  YD.act = async (v, a) => { if (dlg.open) dlg.close(); const r = await run(() => post(`/api/v2/yard/visits/${v.id}/${a}`), x => x.warning ? '⚠ ' + x.warning : '已更新'); if (r) YD.board(); };
  YD.drop = async (v) => { if (dlg.open) dlg.close(); const empty = confirm('留下的是空柜吗？（确定=空柜，取消=重柜待卸）'); const desc = prompt('柜子 / 挂车描述（柜号、颜色、挂车牌）', v.container_no || '') || ''; if (await run(() => post(`/api/v2/yard/visits/${v.id}/drop`, {empty, description: desc}), '已甩柜，月台仍占用')) YD.board(); };
  YD.park = async (v) => { if (dlg.open) dlg.close(); const spot = prompt('堆场位置', 'Y-01'); if (spot !== null && await run(() => post(`/api/v2/yard/visits/${v.id}/park`, {spot}), '已移到堆场，月台释放')) YD.board(); };
  YD.cancel = async (v) => { const reason = prompt('离场原因'); if (reason && await run(() => post(`/api/v2/yard/visits/${v.id}/cancel`, {reason}), '已离场')) YD.board(); };
  YD.checkIn = (pre) => {
    modal(`<h3>${pre.kind === 'pickup' ? '提柜报到' : '到仓报到'}</h3><div class="row" id="ciF"><label>预约号<input name="booking_no" value="${esc(pre.booking_no || '')}"></label><label>类型<select name="kind"><option value="delivery">送货</option><option value="pickup" ${pre.kind === 'pickup' ? 'selected' : ''}>提柜（甩柜/空柜）</option><option value="outbound">出库提货</option></select></label>
    <label>车牌<input name="vehicle_no" value="${esc(pre.vehicle_no || '')}"></label><label>柜号<input name="container_no" value="${esc(pre.container_no || '')}"></label><label>描述（无柜号时）<input name="description"></label><label>司机<input name="driver_name"></label><label>司机电话<input name="driver_phone"></label>
    ${W.me.role === 'admin' ? '<label>无预约 / 非当天 / 未确认的放行原因<input name="override_reason"></label>' : ''}</div><button class="primary" id="ciGo">报到</button><div id="ciOut"></div>`);
    $('#ciGo').onclick = async () => {
      const r = await run(() => post('/api/v2/yard/check-in', form('#ciF')), x => x.message); if (!r) return;
      $('#ciOut').innerHTML = `<p class="badge ok">${esc(r.message)}</p><p>司机状态页：<a href="${esc(r.driver_link)}" target="_blank">${esc(location.origin + r.driver_link)}</a></p><button id="ciSlip">打印司机单（二维码）</button>`;
      $('#ciSlip').onclick = () => W.openUrl(`/api/v2/yard/visits/${r.id}/slip`, '司机单');
    };
  };

  window.YD = YD;
})();
