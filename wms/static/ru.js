/* 退货逐件（控制台和客户门户）：docs/逆向处理与售后维修专项方案.md W1 / W2 / W4，docs/逆向处理默认标准.md 第二–四、七节。
   views: runits    退货逐件列表（按序列号 / IMEI / 单件号 / SKU / RMA / 任务号查，状态筛选，锂电隔离标红）+ 单件详情（轨迹、
                    照片、等级、处置、SOP 修订）+ 导出 CSV；
          ruapprove 销毁 / 拆件审批（批准要写审批人、原因、产品还是废物；拒绝要写原因）；
          gradestd  等级标准（管理员）：版本、等级、按使用状态的渠道、必拍照片、审批、测试规则、开箱视频门槛。
   角色：管理员看全部；客户（客户门户）只看自己的件和自己的审批；工人只用 PDA（后台这里只给一句提示）。
   API: /api/v2/return-units*（ext/return_units.py）、/api/v2/grade-standards*（ext/grading.py）、/api/v2/hr-sync/sop-revisions/{id}。
   Uses the page's global main(), modal(), dlg and show(). */
(function () {
  const {$, $$, esc, get, post, put, run, table, dt, money} = W;
  const RU = {};
  const enc = encodeURIComponent;
  const role = () => (W.me && W.me.role) || '';
  const isAdmin = () => role() === 'admin', isClient = () => role() === 'client';
  const OPEN = ['received', 'inspecting', 'inspected', 'graded', 'dispositioned', 'battery_quarantine'];
  const ST_CLS = {received: '', inspecting: 'warn', inspected: 'info', graded: 'info', dispositioned: 'info', awaiting_repair: 'warn',
    released: 'ok', battery_quarantine: 'bad', cancelled: 'mute'};
  const DS_CLS = {proposed: 'info', awaiting_approval: 'warn', approved: 'ok', rejected: 'bad', done: 'ok'};
  const STEP = {receive: '登记', start: '开始初检', inspect: '初检', test: '功能测试', grade: '分级', disposition: '定处置', approve: '客户批准',
    reject: '客户拒绝', relabel: '换标', repack: '重新包装', clean: '清洁', evidence: '补充证据', battery_stop: '锂电停止', battery: '锂电判定',
    release: '放行', cancel: '取消', legacy_inspect: '旧鉴定（按 SKU）'};
  const PHOTO_STEP_LABELS = {receive: '收货（包裹）', inspect: '初检（每件都拍）', inspect_if_serial: '初检：有序列号 / IMEI 时加拍',
    inspect_if_defect: '初检：有缺陷时加拍', test: '功能测试', grade: '分级', battery: '锂电判定'};
  const CHANNELS = {new: '新品', open_box: '开封品 / B-Ware', used: '二手', refurbished: '翻新', b_stock: 'B 品'};
  // where a sellable grade of each use state goes (channels.<use state>.sellable_disposition): sealed '' = the grade's default;
  // the others never restock / repack_relabel (UWG), '' there means b_stock
  const SEALED_SELLABLE = ['', 'restock', 'repack_relabel', 'b_stock'];
  const OPENED_SELLABLE = ['b_stock', 'quarantine', 'liquidation', 'return_to_client', 'rtv'];
  const sellableOf = (k, ch) => (ch && ch.sellable_disposition) || (k === 'sealed' ? '' : 'b_stock');
  const TABS = [['open', '处理中'], ['battery', '锂电隔离'], ['approval', '等客户审批'], ['repair', '待维修'], ['released', '已放行'], ['all', '全部']];
  const TAB_STATUS = {open: OPEN.join(','), battery: 'battery_quarantine', approval: 'dispositioned', repair: 'awaiting_repair', released: 'released', all: ''};
  const inTab = (u, t) => (t === 'open' ? OPEN.includes(u.status) : t === 'battery' ? u.status === 'battery_quarantine' : t === 'approval' ? u.disposition_status === 'awaiting_approval'
    : t === 'repair' ? u.status === 'awaiting_repair' : t === 'released' ? u.status === 'released' : u.status !== 'cancelled' || t === 'all');
  const filt = RU.filt = RU.filt || {tab: 'open', q: '', return_id: '', task_id: '', label: ''};
  const pill = (label, cls) => `<span class="badge ${esc(cls || '')}">${esc(label)}</span>`;
  const eur = minor => (minor === null || minor === undefined || minor === '' ? '' : money(minor));
  let META = null;
  const meta = async () => {
    if (!META) { META = await get('/api/v2/grade-standards/meta'); Object.assign(W.PHOTO_LABELS, META.photo_kinds, META.video_kinds); }
    return META;
  };
  const kindLabel = k => (META && (META.photo_kinds[k] || META.video_kinds[k])) || k;
  // outer box / shipping label photos carry the end customer's name and address: client accounts do not see them
  const LABEL_KINDS = ['outer_box', 'shipping_label'];
  /* Thumbnails (with the auth header, like W.loadPhotos); a photo the account may not open (403, e.g. a label photo for a
     client account) or that is gone gets a placeholder instead of a broken image. */
  function loadPhotos(root) {
    $$('img[data-photo]', root).forEach(async img => {
      try {
        const r = await fetch('/api/v2/photos/' + enc(img.dataset.photo), {headers: {Authorization: 'Bearer ' + W.token}});
        if (r.ok) { img.src = URL.createObjectURL(await r.blob()); return; }
        const ph = document.createElement('span');
        ph.className = 'ru-noph';
        ph.textContent = r.status === 403 ? '看不到：面单 / 外箱上有终端客户的姓名和地址' : '照片读不到';
        (img.closest('a') || img).replaceWith(ph);
      } catch (e) { /* offline: leave the empty thumbnail */ }
    });
  }
  const isoDay = d => d.toISOString().slice(0, 10);
  function css() {
    if ($('#ruCss2')) return;
    const s = document.createElement('style'); s.id = 'ruCss2';
    s.textContent = `.ru-kv{display:grid;grid-template-columns:auto 1fr;gap:3px 12px;font-size:13px}.ru-kv span{color:var(--muted)}.ru-kv b{font-weight:600;word-break:break-word}
.ru-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:10px 18px}.ru-grid h4,.ru-h4{margin:10px 0 6px;font-size:13px;letter-spacing:.04em}
.ru-bat td:first-child{border-left:4px solid #b4432f}.ru-u{cursor:pointer;color:#1c2430;text-decoration:underline;font-weight:600}
.se-g{border:1px solid var(--line);border-radius:8px;padding:10px 12px;margin:0 0 10px;background:#fbfaf8}.se-g legend{font-weight:700;font-size:13px;padding:0 6px}
.se-chips{display:flex;flex-wrap:wrap;gap:4px 12px;margin:4px 0 8px}.se-chips label{display:flex;align-items:center;gap:4px;margin:0;font-weight:500;color:#1c2430;font-size:12px}.se-chips input{width:auto;margin:0}
.se-row{display:grid;grid-template-columns:200px 1fr;gap:8px;align-items:start;border-top:1px solid var(--line);padding:6px 0}.se-row b{font-size:12px}
@media(max-width:820px){.se-row{grid-template-columns:1fr}}.ru-steps .st{border-top:1px solid var(--line);padding:6px 0}.ru-steps .st p{margin:3px 0}
.ru-noph{display:inline-flex;align-items:center;justify-content:center;width:96px;height:72px;margin:0 6px 6px 0;padding:4px;border:1px dashed var(--line);border-radius:6px;background:#f6f4f0;color:var(--muted);font-size:11px;line-height:1.3;text-align:center;vertical-align:top}
.ru-rules{background:#f6f4f0;border:1px solid var(--line);border-radius:8px;padding:8px 12px;margin:8px 0;font-size:12.5px;line-height:1.6}.ru-rules li{margin:0}
.ru-box{border:1px solid var(--line);border-radius:8px;padding:10px 12px;margin:10px 0;background:#fbfaf8}`;
    document.head.appendChild(s);
  }
  const workerNote = title => `<div class="card"><h2>${esc(title)}</h2><p>工人账号请在 PDA 上做退货逐件：PDA › 退货签收 / 逐件。这个页面只给管理员（和客户门户里的客户）用。</p><a href="/pda">打开 PDA →</a></div>`;

  /* ── 退货逐件 ── */
  RU.units = async () => {
    css();
    if (role() === 'worker') { main().innerHTML = workerNote('退货逐件'); return; }
    await meta();
    const qs = new URLSearchParams({limit: '2000'});
    if (filt.q) qs.set('q', filt.q);
    if (filt.return_id) qs.set('return_id', filt.return_id);
    if (filt.task_id) qs.set('task_id', filt.task_id);
    const all = await get('/api/v2/return-units?' + qs);
    const n = f => all.filter(f).length;
    const c = {reg: n(u => ['received', 'inspecting'].includes(u.status)), insp: n(u => u.status === 'inspected'), graded: n(u => u.status === 'graded'),
      appr: n(u => u.disposition_status === 'awaiting_approval'), rel: n(u => u.status === 'dispositioned' && ['proposed', 'approved'].includes(u.disposition_status)),
      done: n(u => u.status === 'released'), bat: n(u => u.status === 'battery_quarantine'), repair: n(u => u.status === 'awaiting_repair')};
    const rows = all.filter(u => inTab(u, filt.tab));
    const go = v => { filt.tab = v; RU.units(); };
    const cols = [[u => `<a class="ru-u" data-ru="${esc(u.id)}">${esc(u.unit_no)}</a>${u.status === 'battery_quarantine' ? ' ' + pill('锂电隔离', 'bad') : ''}`, '单件号'],
      [u => esc(u.parent_no || '') + `<div class="muted">${u.mode === 'A' ? '我方库存' : '仓库方库存'}</div>`, '退货单 / 任务'],
      ...(isClient() ? [] : [['client_code', '货主']]), ['sku', 'SKU'],
      [u => esc(u.serial_no || '') + (u.imei ? `<div class="muted">IMEI ${esc(u.imei)}</div>` : ''), '序列号 / IMEI'],
      [u => esc(u.use_state_label || ''), '使用状态'], [u => esc(u.grade_label || '') + (u.channel_label ? `<div class="muted">${esc(u.channel_label)}</div>` : ''), '等级 / 渠道'],
      [u => (u.disposition ? esc(u.disposition_label) + '<br>' + pill(u.disposition_status_label, DS_CLS[u.disposition_status]) : ''), '处置'],
      [u => pill(u.status_label, ST_CLS[u.status]), '状态'], [u => dt(u.created_at), '登记'],
      [u => `<button class="sm" data-ru="${esc(u.id)}">详情</button>` + (u.disposition_status === 'awaiting_approval' && (isAdmin() || isClient())
        ? ` <button class="sm primary" data-ap="${esc(u.id)}">审批</button>` : ''), '']];
    main().innerHTML = W.guide({title: '退货逐件的流程', page: isClient() ? '客户门户 · 退货逐件结果' : '退货逐件', note: '每件一条记录；数字 = 停在这一步的件', jamAt: 20, go,
      facts: {登记初检中: c.reg, 待测试分级: c.insp, 待定处置: c.graded, 等客户审批: c.appr, 待放行: c.rel, 已放行: c.done, 锂电隔离: c.bat, 待维修: c.repair},
      warnings: [c.bat ? `${c.bat} 件锂电隔离：流程已停，等持「锂电池处理」（BATTERY）资质的人判定` : '', c.appr ? `${c.appr} 件等客户审批（销毁 / 拆件等）` : ''].filter(Boolean),
      steps: [{label: '登记 / 初检', n: c.reg, state: c.reg ? 'cur' : 'done', v: 'open', help: '仓库在 PDA 上扫 RMA / 运单号，先拍包裹照片，再逐件扫序列号 / IMEI 登记；初检记使用状态、配件、锁、电池，拍标准照片组。电池损坏或鼓包的马上停，进锂电隔离。'},
        {label: '测试 / 分级', n: c.insp, state: c.insp ? 'cur' : 'done', v: 'open', help: '电子类按标准先做功能测试（只做脚本化测试 R05a，不做电子故障诊断），再按这件登记时的等级标准版本分级。渠道看使用状态，不看字母。'},
        {label: '定处置', n: c.graded, state: c.graded ? 'cur' : 'done', v: 'open', help: '按等级选处置。只有未开封的能回原 SKU 当新品上架；开封、用过、翻新的可卖件是「B 品」：按渠道冻结存放，正常出库不会拣到。C / D 永远不能重新上架；有锁或没查锁的不能卖、清货或捐；数据没判断或待擦除的不能卖、捐或交第三方。维修只换模块：选了进维修队列。'},
        {label: '客户审批', n: c.appr, state: c.appr ? 'cur' : 'done', v: 'approval', help: '销毁、拆件（默认还有回收、捐赠）要客户审批人批准：写审批人、原因、判定产品还是废物。管理员代录要填书面批准编号，定处置的账号不能自己批准（四眼原则）；服装、鞋类判定为产品又要销毁，要选 ESPR 例外依据。系统从不自动批准。'},
        {label: '放行', n: c.rel, state: c.rel ? 'cur' : 'done', v: 'open', help: '执行处置（放行前按同样的规则再查一次）：未开封的上架类进退货区并生成上架任务；B 品留在隔离位冻结；离开仓库的要交接单号；销毁 / 回收要拍销毁前照片。'},
        {label: '已放行', n: c.done, state: c.done ? 'done' : 'todo', v: 'released', help: '结果导出 CSV：不含买家信息、备注和我方员工工号。' + (isAdmin() ? '管理员每周用「周抽检轨迹 CSV」随机抽 20 件，核对每一步的时间、工号、照片和 SOP 修订。' : '')}]})
    + `<div class="card"><div class="bar"><h2 class="grow" style="margin:0">${isClient() ? '退货逐件结果' : '退货逐件'}</h2>
        <input id="ruQ" placeholder="序列号 / IMEI / 单件号 / SKU / RMA / 任务号" value="${esc(filt.q || '')}" style="min-width:260px"><button id="ruGo" class="sm">查询</button>
        ${filt.q || filt.return_id || filt.task_id ? '<button id="ruClr" class="sm">清除</button>' : ''}<button id="ruCsv" class="sm">导出 CSV</button>
        ${isAdmin() ? '<button id="ruTrail" class="sm">周抽检轨迹 CSV</button>' : ''}</div>
      <div class="bar">${TABS.map(([k, l]) => `<button class="sm ${filt.tab === k ? 'primary' : ''}" data-rt="${k}">${l} ${all.filter(u => inTab(u, k)).length}</button>`).join('')}</div>
      ${filt.label ? `<p class="muted">只看：${esc(filt.label)}</p>` : ''}
      ${isClient() ? '<p class="muted">导出的 CSV 有序列号 / IMEI（你自己的设备标识，用于索赔），没有买家信息、备注和仓库员工工号。</p>' : ''}
      <div id="ruTbl">${table(rows, cols, {empty: filt.tab === 'battery' ? '没有锂电隔离的件' : '没有记录'})}</div></div>`;
    W.guideBind(main(), go);
    $$('#ruTbl tr').forEach(tr => { if (tr.querySelector('.badge.bad') && tr.textContent.includes('锂电隔离')) tr.classList.add('ru-bat'); });
    $$('#main [data-rt]').forEach(b => b.onclick = () => go(b.dataset.rt));
    $$('#main [data-ru]').forEach(b => b.onclick = () => RU.detail(b.dataset.ru));
    $$('#main [data-ap]').forEach(b => b.onclick = () => RU.approve(all.find(u => u.id === b.dataset.ap), RU.units));
    const search = () => RU.search($('#ruQ').value.trim());
    $('#ruGo').onclick = search; $('#ruQ').onkeydown = e => { if (e.key === 'Enter') search(); };
    if ($('#ruClr')) $('#ruClr').onclick = () => { Object.assign(filt, {q: '', return_id: '', task_id: '', label: ''}); RU.units(); };
    $('#ruCsv').onclick = () => {
      const p = new URLSearchParams();
      if (filt.return_id) p.set('return_id', filt.return_id);
      if (filt.task_id) p.set('task_id', filt.task_id);
      if (TAB_STATUS[filt.tab]) p.set('status', TAB_STATUS[filt.tab]);
      run(() => W.download('/api/v2/return-units/export.csv?' + p, `return-units-${new Date().toISOString().slice(0, 10)}.csv`), '已导出');
    };
    if ($('#ruTrail')) $('#ruTrail').onclick = RU.trail;
  };
  /* 周抽检轨迹 (admin): one row per trail event — step, time, employee number, photo SHA-256, SOP revision — of N random units
     registered in the date range (R1 audit: 20 units a week). Free-text notes are not exported. */
  RU.trail = () => {
    const to = new Date(), from = new Date(Date.now() - 6 * 864e5);
    modal(`<h3 style="margin-top:0">周抽检轨迹 CSV</h3>
      <p class="muted">每件的每一步一行：步骤、时间、工号、照片（类型:SHA-256）、SOP 修订、内部说明。只给管理员；不含备注全文。${filt.label ? '只导出：' + esc(filt.label) + '。' : ''}</p>
      <div class="row"><label>登记日期从<input type="date" id="trFrom" value="${isoDay(from)}"></label><label>到<input type="date" id="trTo" value="${isoDay(to)}"></label></div>
      <div class="row"><label>货主代码（可空 = 全部）<input id="trCc"></label><label>随机抽几件（0 = 全部）<input type="number" id="trN" value="20" min="0" max="500"></label></div>
      <div class="bar" style="margin:10px 0 0"><button class="primary" id="trGo">下载</button></div>`);
    $('#trGo').onclick = () => {
      const p = new URLSearchParams();
      if ($('#trFrom').value) p.set('date_from', $('#trFrom').value);
      if ($('#trTo').value) p.set('date_to', $('#trTo').value);
      if ($('#trCc').value.trim()) p.set('client_code', $('#trCc').value.trim());
      if (filt.return_id) p.set('return_id', filt.return_id);
      if (filt.task_id) p.set('task_id', filt.task_id);
      p.set('sample', String(Math.max(0, Math.min(500, Number($('#trN').value || 0)))));
      run(() => W.download('/api/v2/return-units/trail.csv?' + p, `return-units-trail-${isoDay(new Date())}.csv`), '已导出');
    };
  };
  /* RMA / tracking no → that return; the owner's document / task ref → that task; else serial / IMEI / unit no / SKU */
  RU.search = async v => {
    Object.assign(filt, {q: '', return_id: '', task_id: '', label: ''});
    if (v) {
      const up = v.toUpperCase();
      const rets = await get('/api/v2/returns').catch(() => []);
      const r = rets.find(x => (x.rma_no || '').toUpperCase() === up || (x.tracking_no || '').toUpperCase() === up);
      const tasks = r ? [] : await get('/api/v1/tasks').catch(() => []);
      const t = tasks.find(x => (x.external_ref || '').toUpperCase() === up || (/^WO:/.test((x.external_ref || '').toUpperCase()) && (x.external_ref || '').toUpperCase().split(':')[2] === up));
      if (r) Object.assign(filt, {return_id: r.id, label: '退货单 ' + r.rma_no, tab: 'all'});
      else if (t) Object.assign(filt, {task_id: t.id, label: '作业任务 ' + t.external_ref, tab: 'all'});
      else Object.assign(filt, {q: v, tab: 'all'});
    }
    return RU.units();
  };
  /* from the returns list: only the units of that return */
  RU.openReturn = r => { Object.assign(filt, {q: '', task_id: '', return_id: r.id, label: '退货单 ' + r.rma_no, tab: 'all'}); show('runits'); };

  const kv = pairs => `<div class="ru-kv">${pairs.filter(p => p[1] !== '' && p[1] !== null && p[1] !== undefined).map(([k, v]) => `<span>${esc(k)}</span><b>${esc(v)}</b>`).join('') || '<span>—</span><b></b>'}</div>`;
  const yesNo = v => (v === null || v === undefined ? '' : v ? '是' : '否');
  RU.detail = async id => {
    css(); await meta();
    const u = await get('/api/v2/return-units/' + enc(id));
    const staff = !isClient();
    modal(`<h3 style="margin-top:0">${esc(u.unit_no)} ${pill(u.status_label, ST_CLS[u.status])}</h3>
      <p class="muted">${esc(u.parent_no || '')} · ${u.mode === 'A' ? '模式 A · 我方库存' : '模式 B · 仓库方库存（不动库存）'}${staff ? ' · 货主 ' + esc(u.client_code || '—') : ''} · 登记 ${dt(u.created_at)}</p>
      ${u.status === 'battery_quarantine' ? '<p class="badge bad" style="white-space:normal">锂电隔离：流程已停。只由持「锂电池处理」（BATTERY，ADR 1.3 培训）资质的人判定和包装。</p>' : ''}
      <div class="ru-grid">
        <section><h4>设备</h4>${kv([['SKU', u.sku], ['序列号', u.serial_no], ['IMEI', u.imei], ['品类', META.categories[u.category] || ''], ['退货原因', META.return_reasons[u.return_reason] || ''],
          ['申报货值', u.declared_value_minor ? eur(u.declared_value_minor) : ''], ['平台预处置码', u.platform_disposition_code]])}</section>
        <section><h4>初检</h4>${kv([['使用状态', u.use_state_label], ['配件齐全', yesNo(u.accessories_complete)], ['锁', u.lock_state_label],
          ['电池', (u.battery_state_label || '') + (u.battery_health_pct !== null && u.battery_health_pct !== undefined ? `，健康度 ${u.battery_health_pct} %` : '')],
          ['数据', (u.data_state_label || '') + (u.data_certificate_ref ? '，证书 ' + u.data_certificate_ref : '')], ['有缺陷', u.has_defect ? '是' : ''],
          ['保修期内维修', u.warranty_repair ? '是' + (u.return_to_consumer_date ? '，还给消费者 ' + u.return_to_consumer_date : '') : '']])}</section>
        <section><h4>功能测试（R05a）</h4>${kv([['结果', u.function_result_label], ['故障代码', u.fault_code], ['工具', u.test_tool]])}</section>
        <section><h4>等级</h4>${kv([['等级', u.grade_label], ['等级标准', u.grade_standard_version ? `第 ${u.grade_standard_version} 版` : ''], ['渠道', u.channel_label]])}</section>
        <section><h4>处置</h4>${kv([['处置', u.disposition_label], ['状态', u.disposition_status_label], ['原因', u.disposition_reason], ['客户审批人', u.approver_name],
          ['审批说明', u.approval_reason], ['判定', {product: '产品', waste: '废物'}[u.waste_decision] || ''], ['审批时间', u.approved_at ? dt(u.approved_at) : ''],
          ['书面批准编号', u.approval_ref], ['ESPR 例外依据', u.espr_exemption ? u.espr_exemption_label || u.espr_exemption : ''], ['交接单号', u.handover_ref],
          ['库存', {available: '可售（原 SKU）', hold: '冻结（隔离位）', damaged: '破损冻结', out: '已出库'}[u.stock_state] || ''],
          // B-stock lots are never released to new-goods stock (POST /inventory/release-hold answers 409, ext/inventory.b_stock_ref)
          ['库存批次', u.stock_lot_code ? u.stock_lot_code + (u.disposition === 'b_stock' && u.stock_state === 'hold' ? '（B 品批次：不能「解冻库存」成新品库存，B 品走单独渠道）' : '') : '']])}</section>
        <section><h4>SOP 修订</h4>${u.sop_revision ? kv([['SOP', `${u.sop_revision.code || ''} 第 ${u.sop_revision.no ?? ''} 版`], ['内容哈希', (u.sop_revision.sha256 || '').slice(0, 16) + '…']])
          + (staff ? '<button class="sm" id="ruSopBtn">看步骤</button><div id="ruSopBox" class="ru-steps"></div>' : '') : '<p class="muted">没有冻结 SOP 修订</p>'}</section>
      </div>
      ${staff && u.notes ? `<h4 class="ru-h4">备注（只在仓库内部）</h4><p>${esc(u.notes)}</p>` : ''}
      <h4 class="ru-h4">照片 / 视频（${(u.photos || []).length}）</h4><div>${W.photoStrip(u.photos) || '<span class="muted">没有</span>'}</div>
      ${staff ? (u.photos || []).some(p => LABEL_KINDS.includes(p.kind)) ? '<p class="muted">外箱照、面单照上有终端客户的姓名和地址：只给仓库内部看，客户账号默认看不到。</p>' : ''
        : '<p class="muted">外箱照、面单照上有终端客户的姓名和地址，客户账号默认看不到（服务端不发）。</p>'}
      <h4 class="ru-h4">轨迹（只追加，不能改）</h4>${table(u.events || [], [[e => dt(e.at), '时间'], [e => esc(e.step_label || STEP[e.step] || e.step), '步骤'], [e => esc(e.detail), '内容'],
        [e => (e.photos || []).map(p => `${esc(kindLabel(p.kind))} <span class="muted">${esc((p.sha256 || '').slice(0, 12))}</span>`).join('<br>'), '照片（SHA-256 前 12 位）'],
        // staff only (the server sends these to staff only): free-text notes / reasons, the internal note (qualification check,
        // unmapped test package …) and the employee number
        ...(staff ? [[e => esc(e.notes || ''), '备注 / 原因（内部）'], [e => esc(e.staff_note || ''), '内部说明'], ['actor_employee_no', '工号']] : [])])}
      <div class="bar" style="margin:12px 0 0">${u.disposition_status === 'awaiting_approval' && (isAdmin() || isClient()) ? '<button class="primary" id="ruAp">批准</button><button class="danger" id="ruRj">拒绝</button>' : ''}
        ${isAdmin() && !['released', 'cancelled'].includes(u.status) ? '<button class="danger" id="ruCx">取消这件（登记错了）</button>' : ''}</div>
      ${isAdmin() && !['released', 'cancelled'].includes(u.status) ? `<div id="ruCxBox" class="ru-box hide"><b>取消这件（登记错了）</b>
        <label>取消原因（例如：同一件扫了两次）<input id="cxReason" maxlength="500"></label>
        <label class="chk"><input type="checkbox" id="cxDone"> 这些工作已做，照收（不勾：这件已收的逐件费用冲销，退回预付余额）</label>
        <div class="bar" style="margin:8px 0 0"><button class="danger" id="cxGo">确认取消</button></div></div>` : ''}`);
    loadPhotos($('#dlgBody'));
    const after = () => (location.hash.slice(1).startsWith('ruapprove') ? RU.approvals() : RU.units());
    if ($('#ruAp')) $('#ruAp').onclick = () => RU.approve(u, after);
    if ($('#ruRj')) $('#ruRj').onclick = () => RU.reject(u, after);
    if ($('#ruCx')) $('#ruCx').onclick = () => { $('#ruCxBox').classList.remove('hide'); $('#cxReason').focus(); };
    if ($('#cxGo')) $('#cxGo').onclick = async () => {
      const reason = $('#cxReason').value.trim(); if (reason.length < 2) return W.toast('写取消原因', false);
      const r = await run(() => post(`/api/v2/return-units/${enc(u.id)}/cancel`, {reason, work_done: $('#cxDone').checked}),
        x => '已取消' + (x.fee_note ? '：' + x.fee_note : ''));
      if (r) { dlg.close(); after(); }
    };
    if ($('#ruSopBtn')) $('#ruSopBtn').onclick = async () => {
      let r;
      try { r = await get('/api/v2/hr-sync/sop-revisions/' + enc(u.sop_revision.id)); } catch (e) {
        try { r = await get(`/api/v2/return-units/${enc(u.id)}/sop`); } catch (e2) { $('#ruSopBox').innerHTML = `<p class="badge bad">${esc(e.message)}</p>`; return; }
      }
      const rev = r.revision;
      $('#ruSopBox').innerHTML = (r.note ? `<p class="muted">${esc(r.note)}</p>` : '') + (rev ? `<p><b>${esc(rev.sop_code)} 第 ${esc(rev.revision_no)} 版 · ${esc(rev.title)}</b></p>`
        + (rev.steps.length ? rev.steps.map((s, i) => `<div class="st"><b>${i + 1}. ${esc(s.title)}</b>${s.how ? `<p>${esc(s.how)}</p>` : ''}${(s.checks || []).length ? `<p class="muted">检查：${esc(s.checks.join('；'))}</p>` : ''}${(s.evidence || []).length ? `<p class="muted">凭证：${esc(s.evidence.join('、'))}</p>` : ''}</div>`).join('')
          : `<p>${esc(rev.summary || '')}</p>`) : '');
    };
  };

  /* ── approval (client's approver; an admin only records the client's written approval) ── */
  /* Approve: a client account approves its own units; an admin only records the client's written approval (approval_ref,
     required) and never approves a disposition the same account set (four eyes). The approver is the client's person, never
     one of our WMS accounts. Destroying apparel / footwear judged a product needs an ESPR exemption ground. */
  const ESPR_WARN = '判定为产品仍销毁：请确认符合 KrWG § 23（产品责任）；服装、鞋类：大型企业受 ESPR 销毁禁令约束（例外要写明依据），请先核对';
  RU.approve = (u, after) => {
    const admin = !isClient(), destroy = u.disposition === 'destroy';
    const espr = (META.espr_categories || ['apparel', 'footwear']).includes(u.category) && destroy;
    const self = admin && !!u.dispositioned_by_id && !!W.me && u.dispositioned_by_id === W.me.id;
    modal(`<h3 style="margin-top:0">批准处置：${esc(u.unit_no)}</h3>
      <p>${esc(u.sku || '')} · ${esc(u.grade_label || '')}${u.category ? ' · ' + esc(META.categories[u.category] || u.category) : ''} · 建议「${esc(u.disposition_label)}」${u.disposition_reason ? '：' + esc(u.disposition_reason) : ''}</p>
      <p class="muted">${isClient() ? '你是货主方的审批人：批准后仓库才会执行。' : '管理员只录入客户的书面批准：审批人写客户那边的人，不写我方员工；书面批准编号必填，书面批准留档。'}系统从不自动批准。</p>
      ${self ? '<p class="badge bad" style="white-space:normal">四眼原则：这件的处置是你这个账号定的，不能自己批准。请另一位管理员按客户的书面批准代录，或由客户账号批准。</p>' : ''}
      <label>审批人（客户方的人：姓名，最好加公司；不能写我方 WMS 账号的名字）<input id="apName" maxlength="160" value="${isClient() ? esc((W.me && W.me.display_name) || '') : ''}"></label>
      <label>${admin ? '书面批准编号（客户邮件 / 信函的编号，必填，至少 3 个字）' : '书面批准编号（可空：你们自己的单号）'}<input id="apRef" maxlength="160"></label>
      <label>原因（至少 5 个字）<textarea id="apReason" rows="2"></textarea></label>
      <label>判定：产品还是废物</label>
      <label class="chk"><input type="radio" name="apWaste" value="product"> 产品：还能用（转售、捐赠、拆件再用）</label>
      <label class="chk"><input type="radio" name="apWaste" value="waste"> 废物：不能再用，按废物处理（WEEE、电池回收、销毁）</label>
      ${espr ? `<div id="apEsprBox"><label>ESPR 例外依据（服装、鞋类判定为产品又要销毁时必选）<select id="apEspr"><option value="">请选</option>${Object.entries(META.espr_exemptions || {}).map(([k, l]) => `<option value="${esc(k)}">${esc(l)}</option>`).join('')}</select></label></div>` : ''}
      <p id="apWarn" class="badge warn hide" style="white-space:normal">${esc(ESPR_WARN)}</p>
      <ul class="ru-rules"><li>系统从不自动批准；拒绝后这件回到「已分级」重新定处置。</li>
        ${admin ? '<li>四眼原则：定这个处置的账号不能自己批准；管理员代录要填客户的书面批准编号。</li>' : ''}
        <li>审批人要写客户方批准的人，不能是仓库的 WMS 账号。</li>
        ${destroy ? '<li>判定为废物的不能捐赠、清货或退供应商；判定为产品又销毁：KrWG § 23；服装、鞋类：ESPR 销毁禁令（大型企业，2026-07-19 起），要写例外依据。</li>' : ''}</ul>
      <div class="bar" style="margin:10px 0 0"><button class="primary" id="apGo" ${self ? 'disabled' : ''}>批准</button></div>`);
    const sync = () => { const w = $('input[name=apWaste]:checked'); $('#apWarn').classList.toggle('hide', !(destroy && w && w.value === 'product')); };
    $$('input[name=apWaste]').forEach(x => x.onchange = sync);
    $('#apGo').onclick = async () => {
      const w = $('input[name=apWaste]:checked'), ref = $('#apRef').value.trim(), ex = $('#apEspr') ? $('#apEspr').value : '';
      if (self) return W.toast('四眼原则：定这个处置的账号不能自己批准', false);
      if ($('#apName').value.trim().length < 2) return W.toast('写审批人（客户方的人）', false);
      if (admin && ref.length < 3) return W.toast('管理员代录客户的批准要填书面批准编号（至少 3 个字）', false);
      if ($('#apReason').value.trim().length < 5) return W.toast('原因至少 5 个字', false);
      if (!w) return W.toast('先判定是产品还是废物', false);
      if (espr && w.value === 'product' && !ex) return W.toast('服装、鞋类：大型企业受 ESPR 销毁禁令约束（例外要写明依据），请先核对：选 ESPR 例外依据，否则请改为捐赠、清货或回收', false);
      const r = await run(() => post(`/api/v2/return-units/${enc(u.id)}/approve`, {approver_name: $('#apName').value.trim(), reason: $('#apReason').value.trim(),
        waste_decision: w.value, approval_ref: ref, espr_exemption: espr && w.value === 'product' ? ex : ''}),
        x => x.warning ? '已批准。' + x.warning : '已批准，仓库可以执行');
      if (r) { dlg.close(); (after || RU.approvals)(); }
    };
  };
  RU.reject = (u, after) => {
    modal(`<h3 style="margin-top:0">拒绝处置：${esc(u.unit_no)}</h3><p>建议「${esc(u.disposition_label)}」。拒绝后这件回到「已分级」，仓库重新定处置；库存不动。</p>
      <label>审批人（客户方的人）<input id="rjName" value="${isClient() ? esc((W.me && W.me.display_name) || '') : ''}"></label>
      <label>原因（必填）<textarea id="rjReason" rows="2"></textarea></label><div class="bar" style="margin:10px 0 0"><button class="danger" id="rjGo">拒绝</button></div>`);
    $('#rjGo').onclick = async () => {
      if ($('#rjReason').value.trim().length < 2) return W.toast('写拒绝原因', false);
      const r = await run(() => post(`/api/v2/return-units/${enc(u.id)}/reject`, {reason: $('#rjReason').value.trim(), approver_name: $('#rjName').value.trim()}), '已拒绝，仓库会重新定处置');
      if (r) { dlg.close(); (after || RU.approvals)(); }
    };
  };
  RU.approvals = async () => {
    css();
    if (role() === 'worker') { main().innerHTML = workerNote('销毁 / 拆件审批'); return; }
    await meta();
    const [waiting, approved, rejected] = await Promise.all([get('/api/v2/return-units?disposition_status=awaiting_approval&limit=500'),
      get('/api/v2/return-units?disposition_status=approved&limit=100'), get('/api/v2/return-units?disposition_status=rejected&limit=100')]);
    const decided = [...approved, ...rejected].sort((a, b) => String(b.approved_at || '').localeCompare(String(a.approved_at || ''))).slice(0, 100);
    main().innerHTML = W.guide({title: '销毁 / 拆件审批的流程', page: isClient() ? '客户门户 · 销毁 / 拆件审批' : '销毁 / 拆件审批', note: '系统从不自动批准',
      facts: {等审批: waiting.length, 已批准: approved.length, 已拒绝: rejected.length},
      steps: [{label: '仓库定处置', state: 'done', help: '仓库按等级标准定处置；销毁、拆件（默认还有回收、捐赠）停在这里等审批，库存放在隔离位。'},
        {label: '客户审批', n: waiting.length, state: waiting.length ? 'cur' : 'done', help: '批准要写：审批人（客户方的人，不能是仓库的 WMS 账号）、原因（至少 5 个字）、判定产品还是废物；服装、鞋类判定为产品又要销毁，要选 ESPR 例外依据。拒绝要写原因，这件回到「已分级」重新定处置。' + (isClient() ? '' : '管理员只能录入客户的书面批准，要填书面批准编号；定处置的账号不能自己批准（四眼原则）。')},
        {label: '仓库执行', state: approved.length ? 'cur' : 'todo', help: '批准后仓库放行：交给处理厂或回收体系，填交接单号；销毁 / 回收要拍销毁前照片。'}]})
    + `<div class="card"><h2>等审批（${waiting.length}）</h2>${table(waiting, [[u => `<a class="ru-u" data-ru="${esc(u.id)}">${esc(u.unit_no)}</a>`, '单件号'], ['parent_no', '退货单 / 任务'],
        ...(isClient() ? [] : [['client_code', '货主']]), ['sku', 'SKU'], [u => esc(u.grade_label || ''), '等级'], [u => esc(u.disposition_label), '建议处置'],
        [u => esc(u.disposition_reason || ''), '原因'], [u => dt(u.dispositioned_at), '定处置时间'],
        [u => `<button class="sm primary" data-ap="${esc(u.id)}">批准</button> <button class="sm danger" data-rj="${esc(u.id)}">拒绝</button>`, '']], {empty: '没有等审批的件'})}</div>
      <div class="card"><h2>最近的审批</h2>${table(decided, [[u => `<a class="ru-u" data-ru="${esc(u.id)}">${esc(u.unit_no)}</a>`, '单件号'], ['sku', 'SKU'],
        [u => esc(u.disposition_label), '处置'], [u => pill(u.disposition_status_label, DS_CLS[u.disposition_status]), '结果'], ['approver_name', '审批人'], ['approval_reason', '原因'],
        [u => ({product: '产品', waste: '废物'}[u.waste_decision] || ''), '判定'], ['approval_ref', '书面批准编号'],
        [u => esc(u.espr_exemption ? u.espr_exemption_label || u.espr_exemption : ''), 'ESPR 例外依据'], [u => dt(u.approved_at), '时间']], {empty: '还没有'})}</div>`;
    W.guideBind(main());
    const find = id => waiting.find(u => u.id === id);
    $$('#main [data-ru]').forEach(b => b.onclick = () => RU.detail(b.dataset.ru));
    $$('#main [data-ap]').forEach(b => b.onclick = () => RU.approve(find(b.dataset.ap), RU.approvals));
    $$('#main [data-rj]').forEach(b => b.onclick = () => RU.reject(find(b.dataset.rj), RU.approvals));
  };

  /* ── 等级标准 (admin) ── */
  const stdView = (s) => {
    const c = s.content, rp = c.required_photos || {};
    const photoLine = (k, list) => (list || []).length ? `<div><span class="muted">${esc(k)}：</span>${esc(list.map(kindLabel).join('、'))}</div>` : '';
    return `<p class="muted">${esc(s.scope_label)} · 第 ${esc(s.version)} 版${s.current ? '（当前）' : '（旧版本）'} · ${dt(s.created_at)}${s.change_note ? ' · ' + esc(s.change_note) : ''}</p>
      ${table(c.grades, [['code', '代码'], ['name', '名称'], ['appearance', '外观'], ['function', '功能'], ['packaging', '包装 / 配件'],
        [g => esc(META.dispositions[g.default_disposition] || g.default_disposition), '默认处置'], [g => esc(g.allowed_dispositions.map(d => META.dispositions[d] || d).join('、')), '允许的处置'],
        [g => (g.sellable ? '能' : '不能'), '能卖'], [g => (g.function_ok_required ? '是' : ''), '功能必须正常']])}
      <h4 class="ru-h4">渠道（看使用状态）</h4>${kv(Object.entries(c.channels).map(([k, v]) => [META.use_states[k] || k, `${CHANNELS[v.channel] || v.channel} · ${v.label}`
        + ` · 可卖的去：${META.dispositions[sellableOf(k, v)] || (k === 'sealed' ? '按等级的默认处置' : sellableOf(k, v))}`]))}
      <h4 class="ru-h4">数据和锁</h4>${kv([['有存储的品类（初检必须判断数据）', (c.storage_categories || []).map(x => META.categories[x] || x).join('、') || '—'],
        ['要查锁的品类（没查不能卖、清货或捐）', (c.lockable_categories || []).map(x => META.categories[x] || x).join('、') || '—'],
        ['未开封的不查锁', c.lock_check_skip_sealed === false ? '否' : '是'], ['没选品类的件', '按有存储、要查锁的设备处理；初检必须选品类']])}
      <h4 class="ru-h4">面单照（client_label_photos）</h4><p>${c.client_label_photos ? '这个客户的账号可以看外箱照 / 面单照（有终端客户姓名和地址；按客户书面约定）' : '客户账号看不到外箱照 / 面单照（默认，数据最少原则）'}</p>
      <h4 class="ru-h4">必拍照片</h4>${Object.keys(PHOTO_STEP_LABELS).map(k => photoLine(PHOTO_STEP_LABELS[k], rp[k])).join('')}
        ${Object.entries(rp.process || {}).map(([a, l]) => photoLine(META.process_actions[a] || a, l)).join('')}${Object.entries(rp.release || {}).map(([d, l]) => photoLine('放行：' + (META.dispositions[d] || d), l)).join('')}
      <h4 class="ru-h4">要客户审批</h4><p>${esc((c.approval_required || []).map(d => META.dispositions[d] || d).join('、'))}</p>
      <h4 class="ru-h4">功能测试（R05a）</h4><p>${c.test_rule.skip_sealed ? '未开封的不测；' : ''}品类：${esc((c.test_rule.categories || []).map(x => META.categories[x] || x).join('、') || '—')}；
        退货原因：${esc((c.test_rule.reasons || []).map(x => META.return_reasons[x] || x).join('、') || '—')}${c.test_rule.value_threshold_minor ? `；货值 ≥ ${eur(c.test_rule.value_threshold_minor)}` : ''}</p>
      <h4 class="ru-h4">开箱视频</h4><p>${c.video_value_threshold_minor ? `已开封、货值 ≥ ${eur(c.video_value_threshold_minor)} 要录开箱全过程视频` : '不要求'}</p>`;
  };
  RU.standards = async () => {
    css();
    if (!isAdmin()) { main().innerHTML = '<div class="card"><h2>等级标准</h2><p>只有管理员能看和改等级标准。工人在 PDA 上看到的是每件适用的那一版。</p></div>'; return; }
    await meta();
    const rows = await get('/api/v2/grade-standards?include_history=true');
    const current = rows.filter(r => r.current);
    main().innerHTML = W.guide({title: '等级标准的流程', page: '等级标准', note: '我们的建议值；客户可以按客户 / 工作包另存',
      steps: [{label: '默认标准', state: 'done', help: '每个仓库自动有一份默认标准（专项方案 3.1）：A 完好可售、B 处理后可卖、C 要翻新或维修、D 不可修 / 报废 / 拆件。名称不能写「全新」；只有未开封的能对应新品渠道。'},
        {label: '按客户 / 工作包另存', state: current.length > 1 ? 'done' : 'cur', help: '客户给了自己的标准：点「新建（按客户 / 工作包）」，填货主代码和 / 或工作包号。最具体的那份生效：客户 + 工作包 > 客户 > 工作包 > 默认。'},
        {label: '改版本', state: 'todo', help: '「修改」不会覆盖：保存后生成新版本，旧版本保留，可以在「历史」里看。要写改动说明。'},
        {label: '新登记的件用新版本', state: 'todo', help: '每件在登记时记下当时适用的版本；已登记的件仍按原来的版本处理。'}]})
    + `<div class="card"><div class="bar"><h2 class="grow" style="margin:0">等级标准</h2><button class="primary" id="seNew">新建（按客户 / 工作包）</button></div>
      <p class="muted">销毁和拆件永远要客户审批；C / D 永远不能重新上架；锂电池损坏或鼓包永远先停。这几条改不掉。</p>
      ${table(current, [[s => esc(s.scope_label), '适用范围'], ['name', '名称'], [s => `第 ${s.version} 版`, '版本'], ['change_note', '改动说明'], [s => dt(s.created_at), '时间'],
        [s => `<button class="sm" data-sv="${esc(s.id)}">查看</button> <button class="sm primary" data-se="${esc(s.id)}">修改</button> <button class="sm" data-sh="${esc(s.id)}">历史 ${rows.filter(r => r.client_code === s.client_code && r.work_package_code === s.work_package_code).length}</button>`, '']])}</div>`;
    W.guideBind(main());
    const byId = id => rows.find(r => r.id === id);
    $$('#main [data-sv]').forEach(b => b.onclick = () => { const s = byId(b.dataset.sv); modal(`<h3 style="margin-top:0">${esc(s.name)}</h3>${stdView(s)}`); });
    $$('#main [data-se]').forEach(b => b.onclick = () => RU.editStandard(byId(b.dataset.se)));
    $$('#main [data-sh]').forEach(b => b.onclick = () => {
      const s = byId(b.dataset.sh), hist = rows.filter(r => r.client_code === s.client_code && r.work_package_code === s.work_package_code).sort((a, c) => c.version - a.version);
      modal(`<h3 style="margin-top:0">历史版本 · ${esc(s.scope_label)}</h3>${table(hist, [[r => `第 ${r.version} 版${r.current ? '（当前）' : ''}`, '版本'], ['name', '名称'], ['change_note', '改动说明'],
        [r => dt(r.created_at), '生效'], [r => dt(r.superseded_at), '被替换'], [r => `<button class="sm" data-hv="${esc(r.id)}">查看</button>`, '']])}<div id="seHist"></div>`);
      $$('#dlgBody [data-hv]').forEach(x => x.onclick = () => { $('#seHist').innerHTML = stdView(byId(x.dataset.hv)); });
    });
    $('#seNew').onclick = () => RU.editStandard(null, current.find(r => !r.client_code && !r.work_package_code) || current[0]);
  };
  const chips = (name, map, checked, locked) => `<div class="se-chips">${Object.entries(map).map(([k, l]) =>
    `<label><input type="checkbox" data-c="${esc(name)}" value="${esc(k)}" ${checked.includes(k) || (locked || []).includes(k) ? 'checked' : ''} ${(locked || []).includes(k) ? 'disabled' : ''}>${esc(l)}</label>`).join('')}</div>`;
  const picked = (root, name) => $$(`[data-c="${name}"]`, root).filter(x => x.checked).map(x => x.value);
  /* std = the version to edit (a new version is saved), or null + base = a new scope starting from base's content */
  RU.editStandard = (std, base) => {
    const src = JSON.parse(JSON.stringify((std || base).content)), isNew = !std;
    const kinds = Object.assign({}, META.photo_kinds, META.video_kinds), rp = src.required_photos || {};
    const gradeBox = (g, i) => `<fieldset class="se-g" data-gi="${i}"><legend>等级 ${esc(g.code || '新')}</legend>
      <div class="row"><label>代码（大写字母开头）<input data-g="code" value="${esc(g.code)}" maxlength="4"></label><label>名称（不能写「全新 / 新品 / 99新 / 九成新 / Neu / New / brandneu / Neuzustand」等）<input data-g="name" value="${esc(g.name)}" maxlength="40"></label>
        <label>默认处置<select data-g="default_disposition">${Object.entries(META.dispositions).map(([k, l]) => `<option value="${k}" ${k === g.default_disposition ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select></label></div>
      <div class="row"><label>外观<input data-g="appearance" value="${esc(g.appearance || '')}"></label><label>功能<input data-g="function" value="${esc(g.function || '')}"></label><label>包装 / 配件<input data-g="packaging" value="${esc(g.packaging || '')}"></label></div>
      <label class="chk"><input type="checkbox" data-g="sellable" ${g.sellable ? 'checked' : ''}> 能卖（C / D 永远不能）</label>
      <label class="chk"><input type="checkbox" data-g="function_ok_required" ${g.function_ok_required ? 'checked' : ''}> 功能测试必须正常（不通过不能评这一级）</label>
      <label>允许的处置</label>${chips('allowed_' + i, META.dispositions, g.allowed_dispositions || [])}
      <button type="button" class="sm danger" data-gdel="${i}">删除这个等级</button></fieldset>`;
    const photoRow = (key, label, list) => `<div class="se-row"><b>${esc(label)}</b>${chips('ph_' + key, kinds, list || [])}</div>`;
    main().innerHTML = W.guide({title: isNew ? '新建等级标准' : '修改等级标准', page: '等级标准', steps: [
        {label: '改内容', state: 'cur', help: '改等级、渠道、必拍照片、审批、测试规则。服务端会检查：名称不能写「全新」；不能卖的等级不能选上架类处置；只有未开封的能对应新品渠道；销毁、拆件永远要审批。'},
        {label: '写改动说明', state: 'todo', help: '写清楚改了什么、谁要求的（例如：客户 X 2026-11-05 邮件）。'},
        {label: '保存为新版本', state: 'todo', help: '旧版本保留；已登记的件仍按它们登记时的版本处理。'}]})
    + `<div class="card" id="seF"><div class="bar"><h2 class="grow" style="margin:0">${isNew ? '新建等级标准' : `修改：${esc(std.scope_label)}（现在第 ${std.version} 版）`}</h2><button id="seBack">返回列表</button></div>
      ${isNew ? '<div class="row"><label>货主代码（可空 = 所有货主）<input id="seCc"></label><label>工作包号（可空 = 所有工作包）<input id="seWp"></label></div><p class="muted">两项至少填一项；内容先按默认标准填好，改需要改的。</p>' : ''}
      <div class="row"><label>名称<input id="seName" value="${esc(isNew ? '' : std.name)}"></label><label>改动说明（必填）<input id="seNote"></label></div>
      <h3>等级</h3><div id="seGrades">${src.grades.map(gradeBox).join('')}</div><button type="button" class="sm" id="seAddG">+ 加一个等级</button>
      <h3>渠道（看使用状态，不看字母）</h3>${Object.entries(META.use_states).map(([k, l]) => { const ch = src.channels[k] || {channel: '', label: ''}; return `<div class="se-row"><b>${esc(l)}</b><div class="row">
        <label>渠道<select data-ch="${k}">${Object.entries(Object.assign({}, CHANNELS, ch.channel && !CHANNELS[ch.channel] ? {[ch.channel]: ch.channel} : {})).map(([c, cl]) => `<option value="${c}" ${c === ch.channel ? 'selected' : ''} ${c === 'new' && k !== 'sealed' ? 'disabled' : ''}>${esc(cl)}</option>`).join('')}</select></label>
        <label>说明<input data-chl="${k}" value="${esc(ch.label)}"></label>
        <label>可卖的等级去哪<select data-chs="${k}">${(k === 'sealed' ? SEALED_SELLABLE : OPENED_SELLABLE).map(d => `<option value="${d}" ${d === sellableOf(k, ch) ? 'selected' : ''}>${esc(d ? META.dispositions[d] : '按等级的默认处置')}</option>`).join('')}</select></label></div></div>`; }).join('')}
      <p class="muted">只有未开封的能回原 SKU 当新品上架（UWG）；开封、用过、翻新的可卖件默认走「B 品」，按渠道冻结存放，正常出库不会拣到。</p>
      <h3>数据和锁</h3><label>有存储的品类（初检必须判断数据：没有存储 / 待擦除；没清的不能卖、捐或交第三方；有 IMEI 的总算）</label>${chips('storage', META.categories, src.storage_categories || [])}
        <label>要查锁的品类（激活锁 / FRP / MDM / 黑名单；没查的不能卖、清货或捐；有 IMEI 的总算）</label>${chips('lockable', META.categories, src.lockable_categories || [])}
        <label class="chk"><input type="checkbox" id="seLockSealed" ${src.lock_check_skip_sealed === false ? '' : 'checked'}> 未开封的不查锁</label>
        <p class="muted">没选品类的件按有存储、要查锁的设备处理；工人初检时必须选品类。</p>
      <h3>面单照给客户看吗</h3>
        <label class="chk"><input type="checkbox" id="seLabelPh" ${src.client_label_photos ? 'checked' : ''} ${isNew || (std && std.client_code) ? '' : 'disabled'}> 这个客户的账号可以看外箱照 / 面单照（client_label_photos）</label>
        <p class="muted">外箱照和面单照上有终端客户的姓名和地址：默认客户账号看不到（数据最少原则）。只有和这个客户书面约定后，在这个客户自己的等级标准里打开；默认标准和只按工作包的标准不能打开。</p>
      <h3>必拍照片（服务端检查）</h3>${Object.entries(PHOTO_STEP_LABELS).map(([k, l]) => photoRow(k, l, rp[k])).join('')}
        ${Object.entries(META.process_actions).map(([a, l]) => photoRow('process.' + a, '工序：' + l, (rp.process || {})[a])).join('')}
        <details><summary>放行时（按处置）</summary>${Object.entries(META.dispositions).map(([d, l]) => photoRow('release.' + d, '放行：' + l, (rp.release || {})[d])).join('')}</details>
      <h3>要客户审批的处置</h3>${chips('approval', META.dispositions, src.approval_required || [], META.always_approval)}
      <h3>功能测试（R05a）什么时候做</h3><label class="chk"><input type="checkbox" id="seSkipSealed" ${src.test_rule.skip_sealed ? 'checked' : ''}> 未开封的不测</label>
        <label>这些品类要测</label>${chips('cats', META.categories, src.test_rule.categories || [])}
        <label>这些退货原因要测</label>${chips('reasons', META.return_reasons, src.test_rule.reasons || [])}
        <div class="row"><label>货值达到多少欧元要测（0 = 不看货值）<input id="seTestVal" type="number" min="0" step="0.01" value="${(Number(src.test_rule.value_threshold_minor || 0) / 100).toFixed(2)}"></label>
        <label>已开封、货值达到多少欧元要录开箱视频（0 = 不要求）<input id="seVidVal" type="number" min="0" step="0.01" value="${(Number(src.video_value_threshold_minor || 0) / 100).toFixed(2)}"></label></div>
      <div class="bar" style="margin-top:14px"><button class="primary" id="seSave">${isNew ? '保存（第 1 版）' : `保存为第 ${std.version + 1} 版`}</button></div></div>`;
    W.guideBind(main());
    const root = $('#seF');
    let grades = src.grades;
    const readGrades = () => $$('#seGrades .se-g', root).map(fs => {
      const i = fs.dataset.gi, g = {};
      $$('[data-g]', fs).forEach(x => { g[x.dataset.g] = x.type === 'checkbox' ? x.checked : x.value.trim(); });
      g.code = (g.code || '').toUpperCase(); g.allowed_dispositions = picked(fs, 'allowed_' + i);
      return g;
    });
    const redrawGrades = () => { $('#seGrades').innerHTML = grades.map(gradeBox).join(''); bindGrades(); };
    const bindGrades = () => $$('[data-gdel]', root).forEach(b => b.onclick = () => { grades = readGrades(); grades.splice(Number(b.dataset.gdel), 1); redrawGrades(); });
    bindGrades();
    $('#seAddG').onclick = () => { grades = readGrades(); grades.push({code: '', name: '', appearance: '', function: '', packaging: '', default_disposition: 'quarantine', allowed_dispositions: ['quarantine'], sellable: false, function_ok_required: false}); redrawGrades(); };
    $('#seBack').onclick = () => RU.standards();
    $('#seSave').onclick = async () => {
      const content = {grades: readGrades(), channels: {}, required_photos: {process: {}, release: {}}, approval_required: picked(root, 'approval'),
        test_rule: {categories: picked(root, 'cats'), reasons: picked(root, 'reasons'), skip_sealed: $('#seSkipSealed').checked,
          value_threshold_minor: Math.round(Number($('#seTestVal').value || 0) * 100)}, video_value_threshold_minor: Math.round(Number($('#seVidVal').value || 0) * 100)};
      Object.keys(META.use_states).forEach(k => { content.channels[k] = {channel: $(`[data-ch="${k}"]`, root).value, label: $(`[data-chl="${k}"]`, root).value.trim(),
        sellable_disposition: $(`[data-chs="${k}"]`, root).value}; });
      Object.assign(content, {storage_categories: picked(root, 'storage'), lockable_categories: picked(root, 'lockable'), lock_check_skip_sealed: $('#seLockSealed').checked,
        client_label_photos: $('#seLabelPh').checked});
      Object.keys(PHOTO_STEP_LABELS).forEach(k => { content.required_photos[k] = picked(root, 'ph_' + k); });
      Object.keys(META.process_actions).forEach(a => { content.required_photos.process[a] = picked(root, 'ph_process.' + a); });
      Object.keys(META.dispositions).forEach(d => { const l = picked(root, 'ph_release.' + d); if (l.length) content.required_photos.release[d] = l; });
      const name = $('#seName').value.trim(), note = $('#seNote').value.trim();
      if (name.length < 2) return W.toast('写标准名称', false);
      if (note.length < 2) return W.toast('写改动说明', false);
      const r = isNew
        ? await run(() => post('/api/v2/grade-standards', {client_code: $('#seCc').value.trim(), work_package_code: $('#seWp').value.trim(), name, content, change_note: note}), x => `已保存：${x.scope_label} 第 ${x.version} 版`)
        : await run(() => put(`/api/v2/grade-standards/${enc(std.id)}`, {name, content, change_note: note}), x => `已保存为第 ${x.version} 版，旧版本保留`);
      if (r) RU.standards();
    };
  };

  RU.loadPhotos = loadPhotos;  // thumbnails with a placeholder on 403 (label photos for client accounts)
  window.RU = RU;
})();
