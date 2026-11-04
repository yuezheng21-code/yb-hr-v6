/* PDA 退货工位：退货逐件处理（docs/逆向处理与售后维修专项方案.md W5 / W4 / W2；docs/逆向处理默认标准.md 第二–五节）。
   扫 RMA / 退件运单号 / 作业任务号 → 包裹照片 → 逐件扫序列号 / IMEI 登记 → 每一件按步骤做：
   初检（使用状态、配件、锁、电池）→ 必拍照片（手机摄像头；服务端按等级标准检查）→ 功能测试（只做 R05a，标准要求时）
   → 分级（这件的等级标准里的名称，A 是「A 完好可售」）→ 处置（销毁 / 拆件等显示「需客户审批」）→ 完成。
   电池损坏或鼓包：红色停止页，后面的步骤全部停，只有持「锂电池处理」（BATTERY）资质的人能判定。
   SOP：这件冻结的 SOP 修订的步骤（HR 快照里的 sop_revisions，契约 C2）放在可折叠面板里；修订里有检查项的，逐项打勾才能完成。
   模式 A = 我方库存（退货单），模式 B = 仓库方库存（作业任务，不动库存）。
   API: /api/v2/return-units*（ext/return_units.py）、/api/v2/grade-standards*（ext/grading.py）、
   /api/v2/hr-sync/sop-revisions/{id}（ext/hrsync.py）、/api/v2/photos、/api/v2/videos。
   用 pda.html 的 screen()、onEnter()、fail()、home。不要在 #root 里用 data-f 属性（pda.html 用它开流程）。 */
(function () {
  const {$, $$, esc, get, post, run, beep, toast} = W;
  const enc = encodeURIComponent;
  const P = {};
  const IMEI = /^\d{14,17}$/;
  const OPEN = ['received', 'inspecting', 'inspected', 'graded', 'dispositioned', 'battery_quarantine'];
  const PROCESSABLE = ['restock', 'repack_relabel', 'refurbish', 'b_stock', 'liquidation', 'donation', 'rtv', 'return_to_client'];
  const BATTERY_DISPOSITIONS = ['recycle', 'return_to_client', 'rtv', 'destroy', 'quarantine'];
  const META_PARENT = {expected: '待到货', received: '已收货', inspected: '处理中', completed: '已完成', unclaimed: '无主待认领',
    released: '已放行', accepted: '已接', in_progress: '进行中', cancelled: '已取消', exception: '异常'};
  const ST_CLS = {received: '', inspecting: 'warn', inspected: 'info', graded: 'info', dispositioned: 'info', awaiting_repair: 'warn',
    released: 'ok', battery_quarantine: 'bad', cancelled: 'mute'};
  const BATTERY_RULE = ['马上停下当前作业：不开机、不充电、不拆、不挤压、不刺破。',
    '戴防护手套，把设备放进防火袋、沙箱或电池安全柜，送到锂电隔离位（库位代码以 BATT 开头），远离可燃物。',
    '已经冒烟或起火：报警、疏散，用现场的灭火器材；不要搬正在冒烟的电池。',
    '这一件的其他步骤全部暂停。之后只由持「锂电池处理」（BATTERY，ADR 1.3 培训）资质的人判定和包装。'];
  let META = null;
  const STD = {};
  const TICKS = {};      // unit id → Set of SOP check keys ticked on this device (this session)
  let ctx = null;        // the open return / task: {kind: 'return' | 'task', id}
  let last = {sku: '', category: '', return_reason: ''};

  const meta = async () => META || (META = await get('/api/v2/grade-standards/meta'));
  const standard = async id => (id ? STD[id] || (STD[id] = await get('/api/v2/grade-standards/' + enc(id))) : get('/api/v2/grade-standards/resolve'));
  const opts = (map, value, empty) => (empty !== undefined ? `<option value="">${esc(empty)}</option>` : '') +
    Object.entries(map || {}).map(([k, l]) => `<option value="${esc(k)}" ${k === value ? 'selected' : ''}>${esc(l)}</option>`).join('');
  const pill = (label, cls) => `<span class="badge ${esc(cls || '')}">${esc(label)}</span>`;
  const minutesSince = t0 => Math.min(600, Math.round((Date.now() - t0) / 6000) / 10);
  function setBack(fn) { const b = $('#back'); if (b) b.onclick = () => { b.onclick = () => home(); (fn || home)(); }; }

  /* Lock and data: never preset (a new unit's lock is 'unknown' = 未查). These mirror ext/grading.has_storage and
     lock_check_needed of the unit's standard so the PDA asks before the server refuses; the server checks again. An empty
     category counts as a storage and lockable device (fail-safe); the category is required at inspection. */
  const realLock = s => (s && s !== 'unknown' ? s : '');
  const lockChoices = () => Object.fromEntries(Object.entries(META.lock_states).filter(([k]) => k !== 'unknown'));
  const imeiOf = (u, serial) => u.imei || (IMEI.test(String(serial || '').replace(/\s/g, '')) ? String(serial).replace(/\s/g, '') : '');
  const hasStorage = (std, category, imei) => !!imei || !category || (std.content.storage_categories || []).includes(category);
  const lockNeeded = (std, category, imei, use) => !(use === 'sealed' && std.content.lock_check_skip_sealed !== false)
    && (!!imei || !category || (std.content.lockable_categories || []).includes(category));
  // inspect: no_storage / pending_wipe, and sealed_no_data only for a sealed unit; a storage device gets no '' choice
  // stored = the unit's data state: wiped / media_destroyed (recorded with a certificate in the test step) is kept ('' = 不改)
  const KEEP_DATA = ['wiped', 'media_destroyed'];
  function dataOptions(use, storage, value, stored) {
    const keys = ['no_storage', 'pending_wipe', ...(use === 'sealed' ? ['sealed_no_data'] : [])];
    const v = keys.includes(value) ? value : '';
    const empty = KEEP_DATA.includes(stored) ? `<option value="" ${v ? '' : 'selected'}>不改（现在：${esc(META.data_states[stored])}）</option>`
      : storage ? `<option value="" disabled ${v ? '' : 'selected'}>请选（有存储的设备必选）</option>` : `<option value="" ${v ? '' : 'selected'}>不适用（没有存储功能）</option>`;
    return empty + keys.map(k => `<option value="${k}" ${k === v ? 'selected' : ''}>${esc(META.data_states[k] || k)}</option>`).join('');
  }

  /* A unit step: the server's reason stays on screen (#ruErr) after the toast; a warning of a successful step is shown once on
     the unit page (FLASH); 「刚被另一个操作改过」 (the same unit changed at the same time, e.g. submitted twice) reloads the
     unit instead of retrying blindly. */
  // fail() selects the field's text (inputs only): for a <select> focus it and flash its row instead
  function failAt(el, msg) {
    fail(null, msg);
    if (!el) return;
    el.focus();
    const row = el.parentElement; row.classList.add('flash-bad'); setTimeout(() => row.classList.remove('flash-bad'), 600);
  }
  let FLASH = null;
  const RACE = /刚被另一个操作改过/;
  const errBox = '<div id="ruErr" class="ru-err hide"></div>';
  async function stepRun(u, fn, okMsg) {
    try {
      const r = await fn();
      toast(typeof okMsg === 'function' ? okMsg(r) : okMsg, true); beep(true);
      if (r && r.warning) FLASH = {id: u.id, text: r.warning};
      return r;
    } catch (e) {
      const msg = e.message || String(e), race = RACE.test(msg);
      toast(race ? msg + '：已重新读取这一件，请核对后再提交' : msg, false); beep(false);
      const box = $('#ruErr');
      if (box) { box.textContent = '⚠ ' + msg; box.classList.remove('hide'); box.scrollIntoView({block: 'nearest'}); }
      if (race) setTimeout(() => unitView(u.id), 900);
      return undefined;
    }
  }

  function css() {
    if ($('#ruCss')) return;
    const s = document.createElement('style'); s.id = 'ruCss';
    s.textContent = `.ru-seg{display:flex;flex-wrap:wrap;gap:6px}.ru-seg button{flex:1 1 40%;padding:12px 6px;font-size:15px}
.ru-seg button.on{background:#1c2430;border-color:#1c2430;color:#fff}.ru-seg button.stop{color:#b4432f;border-color:#e6b3a5}.ru-seg button.stop.on{background:#b4432f;border-color:#b4432f;color:#fff}
.ru-stop{background:#b4432f;color:#fff;border-radius:10px;padding:16px;margin-bottom:12px}.ru-stop h2{color:#fff;font-size:22px;margin:0 0 6px}
.ru-stop ol{margin:8px 0 0;padding-left:20px;line-height:1.7;font-size:15px}.ru-stop .muted{color:#f6dcd5}
.ru-head{background:#fff;border:1px solid var(--line);border-radius:8px;padding:12px;margin-bottom:10px}.ru-head b{font-size:18px}
.ru-ph{margin-top:6px}.ru-pr{display:grid;grid-template-columns:44px 1fr auto;gap:10px;align-items:center;padding:8px 0;border-bottom:1px solid var(--line)}
.ru-th{width:44px;height:44px;border-radius:6px;background:#eee center/cover;border:1px solid var(--line)}.ru-pr.ok .ru-th{border:2px solid #3f7d5a}
.ru-pl b{display:block;font-size:14px}.ru-pl em{font-style:normal;font-size:12px;color:var(--muted)}.ru-pr.ok em{color:#3f7d5a;font-weight:600}.ru-pr.busy em{color:#b7791f}.ru-pr.bad em{color:#b4432f}
.ru-cam{display:inline-block;border:1px solid #1c2430;border-radius:6px;padding:10px 12px;font-size:14px;font-weight:600;color:#1c2430;background:#fff;cursor:pointer;margin:0}
.ru-sum{margin-top:8px;font-size:13px;font-weight:600}.ru-sum.bad{color:#b4432f}.ru-sum.ok{color:#3f7d5a}
.ru-sop{background:#fff;border:1px solid var(--line);border-radius:8px;padding:10px 12px;margin-bottom:12px}.ru-sop summary{font-weight:700;cursor:pointer;font-size:14px}
.ru-sop .st{border-top:1px solid var(--line);padding:8px 0}.ru-sop .st p{margin:4px 0;font-size:14px;line-height:1.6}.ru-sop label.chk{font-size:14px;color:#1c2430;font-weight:500;margin:4px 0}
.ru-g{display:block;width:100%;text-align:left;margin-bottom:8px;padding:12px}.ru-g small{display:block;font-weight:500;color:var(--muted);margin-top:2px}.ru-g.on{border:2px solid #1c2430;background:#f3f1ec}
.ru-d{display:flex;justify-content:space-between;align-items:center;width:100%;text-align:left;margin-bottom:6px;padding:12px}.ru-d.on{border:2px solid #1c2430;background:#f3f1ec}.ru-d.def{border-style:dashed}
.list .it.bat{border:2px solid #b4432f;background:#fdf0ed}.ru-red{width:100%;margin-top:8px;background:#fff;color:#b4432f;border:2px solid #b4432f}
.ru-kv{display:grid;grid-template-columns:auto 1fr;gap:2px 10px;font-size:13px}.ru-kv span{color:var(--muted)}
.ru-err{border:2px solid #b4432f;background:#fdf0ed;color:#7a2a1c;border-radius:8px;padding:10px 12px;margin:8px 0;font-size:14px;line-height:1.5;font-weight:600}
.ru-warn{border:2px solid #b7791f;background:#fdf6e7;color:#6b4a0f;border-radius:8px;padding:10px 12px;margin:0 0 10px;font-size:14px;line-height:1.5}
.ru-info{border:1px solid #9fb3c8;background:#f1f5f9;border-radius:8px;padding:10px 12px;margin:0 0 10px;font-size:14px;line-height:1.55}
.ru-d[disabled]{opacity:.55;border-style:dotted}.ru-d .ru-dl{flex:1}.ru-d small{display:block;font-size:12px;color:#b4432f;font-weight:500;margin-top:2px}
.ru-need{font-size:12px;color:#b4432f;font-weight:600;margin-top:4px}`;
    document.head.appendChild(s);
  }

  /* ── photos: a checklist of the kinds the standard requires; each row has its own camera input ── */
  function fileToJpeg(file) {
    return new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => {
        const scale = Math.min(1, 1600 / Math.max(img.width, img.height));
        const c = document.createElement('canvas'); c.width = Math.max(1, Math.round(img.width * scale)); c.height = Math.max(1, Math.round(img.height * scale));
        c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
        URL.revokeObjectURL(img.src);
        resolve(c.toDataURL('image/jpeg', 0.72));
      };
      img.onerror = () => reject(new Error('无法读取这张图片，请重拍'));
      img.src = URL.createObjectURL(file);
    });
  }
  const kindLabel = k => (META && (META.photo_kinds[k] || META.video_kinds[k])) || k;
  const isVideo = k => !!(META && META.video_kinds && META.video_kinds[k]);
  /* boxId: element id; have: Set of kinds already on the record. Returns {html(), bind(), setKinds(kinds), ids(), missing()}. */
  function photoBox(boxId, kinds, have, onChange, optional) {
    const picked = {}, state = {};
    let list = [...new Set(kinds)];
    const missing = () => list.filter(k => !have.has(k) && !picked[k]);
    const row = k => {
      const done = have.has(k) || picked[k], v = isVideo(k), st = state[k] || {};
      return `<div class="ru-pr ${st.cls || (done ? 'ok' : '')}" data-k="${esc(k)}"><span class="ru-th" ${st.thumb ? `style="background-image:url(${st.thumb})"` : ''}>${v && done ? '▶' : ''}</span>
        <span class="ru-pl"><b>${esc(kindLabel(k))}</b><em>${esc(st.text || (picked[k] ? '✓ 已拍，提交时一起保存' : have.has(k) ? '✓ 已保存' : v ? '待录（从开箱到看清货物）' : '待拍'))}</em></span>
        <label class="ru-cam">${done ? (v ? '重录' : '重拍') : (v ? '录像' : '拍照')}<input type="file" accept="${v ? 'video/*' : 'image/*'}" capture="environment" data-kind="${esc(k)}" hidden></label></div>`;
    };
    const html = () => `<div class="ru-ph" id="${boxId}">${list.length ? list.map(row).join('') : '<div class="muted">按等级标准，这一步不用拍照</div>'}${list.length ? summary() : ''}</div>`;
    const summary = () => { const m = missing(); return optional && m.length ? '<div class="ru-sum muted">可选：能安全拍就拍</div>'
      : `<div class="ru-sum ${m.length ? 'bad' : 'ok'}">${m.length ? `还差 ${m.length} 项：${esc(m.map(kindLabel).join('、'))}` : '照片齐了 ✓'}</div>`; };
    const redraw = () => { const el = document.getElementById(boxId); if (el) { el.outerHTML = html(); bind(); } if (onChange) onChange(); };
    function bind() {
      $$(`#${boxId} input[type=file]`).forEach(inp => inp.onchange = async () => {
        const k = inp.dataset.kind, file = inp.files[0]; if (!file) return;
        const v = isVideo(k);
        state[k] = {cls: 'busy', text: '上传中…', thumb: v ? '' : URL.createObjectURL(file)}; delete picked[k]; redraw();
        try {
          if (v) picked[k] = await W.uploadVideo(k, file, p => { state[k].text = `上传中 ${Math.round(p * 100)}%`; const em = $(`#${boxId} [data-k="${k}"] em`); if (em) em.textContent = state[k].text; });
          else picked[k] = (await post('/api/v2/photos', {kind: k, data_url: await fileToJpeg(file)})).id;
          state[k] = {cls: 'ok', text: '✓ 已拍，提交时一起保存', thumb: state[k].thumb}; beep(true);
        } catch (e) { state[k] = {cls: 'bad', text: '上传失败：' + e.message, thumb: state[k].thumb}; beep(false); }
        redraw();
      });
    }
    return {html, bind, ids: () => Object.values(picked), missing,
      setKinds: ks => { list = [...new Set(ks)]; redraw(); }, reset: () => { Object.keys(picked).forEach(k => delete picked[k]); }};
  }
  const haveKinds = u => new Set((u.photos || []).map(p => p.kind));

  /* ── SOP of the unit (contract C2): steps of the frozen revision, checks as tick boxes ── */
  async function sopFor(u) {
    const fr = u.sop_revision;
    if (!fr || fr.id === undefined || fr.id === null || fr.id === '') return {revision: null, note: '这件没有冻结 SOP 修订（工单或任务上没有）：按纸面 SOP 或组长的指示做'};
    try {
      const r = await get('/api/v2/hr-sync/sop-revisions/' + enc(fr.id));
      const notes = [r.note];
      if (fr.sha256 && r.revision.sha256 && fr.sha256 !== r.revision.sha256) notes.push('内容哈希和工单上冻结的不一致：先问组长');
      return {revision: r.revision, note: notes.filter(Boolean).join('；')};
    } catch (e) {
      try { const r = await get(`/api/v2/return-units/${enc(u.id)}/sop`); return {revision: r.revision, note: r.note || e.message}; } catch (e2) { return {revision: null, note: e.message}; }
    }
  }
  const checksOf = sop => (sop && sop.revision ? sop.revision.steps.flatMap((s, i) => (s.checks || []).map((c, j) => ({key: `${s.key || i}#${j}`, text: c}))) : []);
  const ticks = u => TICKS[u.id] || (TICKS[u.id] = new Set());
  const sopMissing = (u, sop) => checksOf(sop).filter(c => !ticks(u).has(c.key)).length;
  function sopPanel(u, sop) {
    const fr = u.sop_revision, rev = sop && sop.revision, all = checksOf(sop).length;
    if (!rev) return `<details class="ru-sop"><summary>SOP 步骤${fr ? ` · ${esc(fr.code || '')} 第 ${esc(fr.no ?? '')} 版` : ''} · 没有步骤</summary><p class="muted">${esc(sop && sop.note || '')}</p></details>`;
    return `<details class="ru-sop" id="ruSop"><summary>SOP 步骤 · ${esc(rev.sop_code)} 第 ${esc(rev.revision_no)} 版${rev.title ? ' · ' + esc(rev.title) : ''}${all ? ` · <span id="ruSopN">已勾 ${all - sopMissing(u, sop)}/${all}</span>` : ''}</summary>
      ${sop.note ? `<p class="muted">${esc(sop.note)}</p>` : ''}${rev.summary && !rev.steps.length ? `<p>${esc(rev.summary)}</p>` : ''}
      ${rev.steps.map((s, i) => `<div class="st"><b>${i + 1}. ${esc(s.title)}</b>${s.how ? `<p>${esc(s.how)}</p>` : ''}
        ${(s.checks || []).map((c, j) => { const k = `${s.key || i}#${j}`; return `<label class="chk"><input type="checkbox" data-ck="${esc(k)}" ${ticks(u).has(k) ? 'checked' : ''}> ${esc(c)}</label>`; }).join('')}
        ${(s.evidence || []).length ? `<div class="muted">凭证：${esc(s.evidence.join('、'))}</div>` : ''}</div>`).join('')}</details>`;
  }
  function bindSop(u, sop, onChange) {
    $$('#ruSop [data-ck]').forEach(cb => cb.onchange = () => {
      if (cb.checked) ticks(u).add(cb.dataset.ck); else ticks(u).delete(cb.dataset.ck);
      const n = $('#ruSopN'), all = checksOf(sop).length; if (n) n.textContent = `已勾 ${all - sopMissing(u, sop)}/${all}`;
      if (onChange) onChange();
    });
  }
  const sopNote = (u, sop) => { const all = checksOf(sop).length; return all && sop.revision ? `SOP ${sop.revision.sop_code} 第 ${sop.revision.revision_no} 版：${all} 项检查已在 PDA 上逐项确认` : ''; };

  /* ── entry: scan a return / task / unit ── */
  P.start = async function () {
    css(); ctx = null;
    await meta();
    const [bat, appr] = await Promise.all([get('/api/v2/return-units?status=battery_quarantine&limit=50').catch(() => []),
      get('/api/v2/return-units?disposition_status=awaiting_approval&limit=200').catch(() => [])]);
    screen('退货逐件', W.guide({title: '退货逐件的流程', page: 'PDA · 退货逐件', note: '每件一条记录',
      warnings: bat.length ? [`${bat.length} 件在锂电隔离`] : [],
      steps: [{label: '扫单号', state: 'cur', help: '扫退件运单号或 RMA（我方库存），或仓库方的作业任务号 / 单号（仓库方库存）。没有预报的包裹登记为无主件，放无主件区等货主认领。'},
        {label: '包裹照片', state: 'todo', help: '拆包裹之前拍外箱照（含面单）和封口 / 胶带照。没有这两张，系统不让逐件登记。'},
        {label: '逐件登记', state: 'todo', help: '扫商品，再一件一件扫序列号或 IMEI；没有序列号的按数量登记。同一台设备不能登记两次。'},
        {label: '逐件处理', state: 'todo', help: '每件：初检 → 拍照 → 功能测试（标准要求时）→ 分级 → 处置。电池损坏或鼓包马上停。'},
        {label: '完成', state: 'todo', help: '所有件都处理完（待维修、等审批的也算交出），退货单才能完成。'}]})
      + `<div class="step cur"><div class="hint">扫退件运单号 / RMA / 作业任务号<small>也可以扫单件号、序列号或 IMEI，直接打开那一件</small></div><input id="ruCode" autocomplete="off"></div>
      ${bat.length ? `<h3 style="color:#b4432f">锂电隔离中（${bat.length}）</h3><div class="list">${bat.map(unitRow).join('')}</div>` : ''}
      ${appr.length ? `<p class="muted">等客户审批的件：${appr.length}（审批由客户或管理员在后台做）</p>` : ''}`);
    W.guideBind($('#root'));
    setBack(home);
    bindUnitRows();
    onEnter('#ruCode', (v, el) => open(v, el));
  };
  async function open(v, el) {
    if (!v) return;
    if (/^RU-/i.test(v)) return findUnit(v, el);
    const t = await findTask(v);
    if (t) return station({kind: 'task', id: t.id});
    let s = null;
    try { s = await get('/api/v2/scan/' + enc(v)); } catch (e) { s = null; }
    if (s && s.type === 'return') {
      if (s.status === 'expected') {
        const r = await run(() => post('/api/v2/returns/receive', {code: v}), x => '已签收 ' + x.return.rma_no + '，已记包裹收货');
        if (!r) return fail(el);
        return station({kind: 'return', id: r.return.id});
      }
      if (s.status === 'unclaimed') return fail(el, '这是无主包裹：要先由货主认领，才能逐件登记');
      return station({kind: 'return', id: s.id});
    }
    const units = await get('/api/v2/return-units?q=' + enc(v) + '&limit=5').catch(() => []);
    if (units.length) return unitView(units[0].id);
    if (s && s.type === 'sku') return fail(el, '这是商品条码：先扫退件运单号或 RMA');
    if (s && s.type !== 'return') return fail(el, '这不是退货单号');
    if (!confirm(`系统里没有 ${v}。\n登记为无主包裹（放无主件区，等货主认领）？`)) return fail(el);
    const r = await run(() => post('/api/v2/returns/receive', {code: v}), x => '⚠ 无主包裹已登记 ' + x.return.rma_no + '，放到无主件区');
    if (!r) return fail(el);
    el.value = ''; el.focus();
  }
  async function findTask(v) {
    const up = v.trim().toUpperCase();
    const rows = await get('/api/v1/tasks').catch(() => []);
    return rows.find(t => t.id === v || (t.external_ref || '').toUpperCase() === up || ((t.external_ref || '').toUpperCase().split(':')[2] === up && /^WO:/.test((t.external_ref || '').toUpperCase())));
  }
  async function findUnit(v, el) {
    const units = await get('/api/v2/return-units?q=' + enc(v) + '&limit=5').catch(() => []);
    if (!units.length) return fail(el, '没有找到这一件');
    unitView(units[0].id);
  }
  const unitRow = u => `<div class="it${u.status === 'battery_quarantine' ? ' bat' : ''}" data-unit="${esc(u.id)}"><b>${esc(u.unit_no)}</b> ${pill(u.status_label, ST_CLS[u.status])}
    ${u.disposition_status === 'awaiting_approval' ? pill('等客户审批', 'warn') : ''}
    <div class="muted">${esc(u.sku || '')}${u.serial_no ? ' · SN ' + esc(u.serial_no) : ''}${u.imei ? ' · IMEI ' + esc(u.imei) : ''}${u.grade_label ? ' · ' + esc(u.grade_label) : ''}${u.disposition ? ' · ' + esc(u.disposition_label) : ''}</div></div>`;
  function bindUnitRows() { $$('#root [data-unit]').forEach(x => x.onclick = () => unitView(x.dataset.unit)); }

  /* ── station: one return (mode A) or task (mode B) ── */
  async function parentOf(p) {
    if (p.kind === 'return') { const r = await get('/api/v2/returns/' + enc(p.id)); return {no: r.rma_no, client: r.client_code, status: r.status, raw: r}; }
    const t = (await get('/api/v1/tasks')).find(x => x.id === p.id);
    if (!t) throw new Error('作业任务不存在或已派给别人');
    return {no: t.external_ref, client: t.client_code, status: t.status, raw: t};
  }
  /* A return released from a work order of a work package is per unit only (return_dict.per_unit_only, the same check as the
     server's quick-QC refusal): the quick QC (SKU + quantity) is not offered here. */
  const perUnitOnly = ret => !!(ret && ret.per_unit_only);
  async function station(p) {
    css(); ctx = p;
    const key = p.kind === 'return' ? 'return_id' : 'task_id';
    let parent, req, units, sum;
    try {
      [parent, req, units, sum] = await Promise.all([parentOf(p), get(`/api/v2/return-units/parcel-requirements?${key}=${enc(p.id)}`),
        get(`/api/v2/return-units?${key}=${enc(p.id)}&limit=500`), get(`/api/v2/return-units/summary?${key}=${enc(p.id)}`).catch(() => null)]);
    } catch (e) { toast(e.message, false); beep(false); return P.start(); }
    await meta();
    const modeA = p.kind === 'return';
    const canRegister = modeA ? ['received', 'inspected'].includes(parent.status) : ['released', 'accepted', 'in_progress'].includes(parent.status);
    const missing = canRegister ? req.missing.length : 0;
    const lines = modeA ? (parent.raw.lines || []).filter(l => l.sku) : [];
    if (modeA && !last.sku && lines.length === 1) last.sku = lines[0].sku;
    const live = units.filter(u => u.status !== 'cancelled'), open = live.filter(u => OPEN.includes(u.status)).length;
    const pkg = modeA && perUnitOnly(parent.raw) ? (parent.raw.work_package_code || '—') : '';
    screen((modeA ? '退货 ' : '任务 ') + parent.no, `<div class="ru-head"><b>${esc(parent.no)}</b> ${pill(modeA ? '模式 A · 我方库存' : '模式 B · 仓库方库存', modeA ? 'info' : 'warn')}
      <div class="muted">货主 ${esc(parent.client || '—')} · 已登记 ${live.length} 件 · 未处理完 ${open} 件${modeA && lines.length ? ' · 预报 ' + esc(lines.map(l => l.sku + '×' + l.expected_qty).join('，')) : ''}</div>
      ${modeA ? '' : '<div class="muted">仓库方的货：这里只记结果，不动库存，WMS 不收费。</div>'}</div>`
      + W.guide({title: '这一单的流程', page: 'PDA · 退货逐件', steps: [
        {label: '包裹照片', n: missing || null, state: missing ? 'cur' : 'done', help: '外箱照（含面单）、封口 / 胶带照，在拆包裹前拍。'},
        {label: '逐件登记', n: live.length || null, state: missing ? 'todo' : live.length ? 'done' : 'cur', help: '扫商品，再一件一件扫序列号 / IMEI；没有序列号的按数量登记。'},
        {label: '逐件处理', n: open || null, state: !live.length ? 'todo' : open ? 'cur' : 'done', help: '点下面的件，按步骤做。'},
        {label: '完成', state: sum && sum.can_complete ? 'cur' : 'todo', help: modeA ? '全部处理完后点「退货单完成」。' : '全部处理完后在「ERP 作业指令」里完成任务。'}]})
      + (missing ? `<div class="step cur"><div class="hint">① 包裹照片<small>拆包裹之前拍；服务端检查</small></div><div id="ruParcelBox"></div><button class="primary big" id="ruParcelGo">保存包裹照片</button></div>` : '')
      + (!canRegister ? `<div class="step"><div class="hint">这张单是「${esc(META_PARENT[parent.status] || parent.status)}」<small>不能再登记新的件；已登记的件照常处理</small></div></div>` : `<div class="step${missing ? '' : ' cur'}" ${missing ? 'style="opacity:.55"' : ''}><div class="hint">② 逐件登记<small>${missing ? '先拍包裹照片' : '先扫商品，再扫每一件的序列号 / IMEI'}</small></div>
        ${modeA ? `<label>扫商品（SKU / 条码）<input id="ruSku" value="${esc(last.sku)}" placeholder="扫商品条码" autocomplete="off"></label>` : `<label>商品（仓库方的 SKU，可空）<input id="ruSku" value="${esc(last.sku)}" placeholder="扫商品条码" autocomplete="off"></label>`}
        <div class="row"><label>品类<select id="ruCat">${opts(META.categories, last.category, '请选（初检必选：决定数据、锁和测试）')}</select></label>
        <label>退货原因<select id="ruReason">${opts(META.return_reasons, last.return_reason, '不知道')}</select></label></div>
        <label>扫序列号 / IMEI（扫一个登记一件）<input id="ruSerial" placeholder="扫序列号 / IMEI" autocomplete="off" ${missing ? 'disabled' : ''}></label>
        <div class="bar" style="margin:6px 0 0"><input id="ruQty" type="number" inputmode="numeric" min="1" max="500" placeholder="没有序列号：件数" style="flex:1" ${missing ? 'disabled' : ''}><button id="ruQtyGo" ${missing ? 'disabled' : ''}>按数量登记</button></div></div>`)
      + `<h3>本单的件（${live.length}）</h3><div class="list">${live.map(unitRow).join('') || '<div class="empty">还没有登记</div>'}</div>
      ${modeA && ['received', 'inspected'].includes(parent.status) ? `<button class="${sum && sum.can_complete ? 'primary ' : ''}big" id="ruDone">退货单完成</button>
        ${pkg ? `<p class="muted">这张退货单属于工作包 ${esc(pkg)}：只能逐件处理（快速质检会跳过分级资质、必拍照片和功能测试）。</p>`
          : '<button class="big" id="ruLegacy">按 SKU 快速质检（不逐件，旧流程；不能销毁）</button>'}` : ''}
      ${!modeA && sum && sum.can_complete ? '<p class="muted">这一单的件都处理完了：去「ERP 作业指令」完成任务。</p>' : ''}`);
    W.guideBind($('#root'));
    setBack(P.start);
    bindUnitRows();
    if (missing) {
      const pb = photoBox('ruParcelBox', req.required.map(r => r.kind), new Set(req.required.filter(r => r.done).map(r => r.kind)));
      $('#ruParcelBox').outerHTML = pb.html(); pb.bind();
      $('#ruParcelGo').onclick = async () => {
        if (!pb.ids().length) return fail(null, '先拍照');
        const r = await run(() => post('/api/v2/return-units/parcel-photos', {[key]: p.id, photo_ids: pb.ids()}), x => x.missing.length ? '已保存，还缺：' + x.missing.map(kindLabel).join('、') : '包裹照片齐了');
        if (r) station(p);
      };
    }
    if ($('#ruDone')) $('#ruDone').onclick = async () => {
      if (sum && !sum.can_complete && sum.open) return fail(null, `还有 ${sum.open} 件没处理完：${sum.open_units.slice(0, 5).map(u => u.unit_no + '（' + u.status_label + '）').join('，')}`);
      if (!confirm('确认这张退货单处理完了？')) return;
      if (await run(() => post(`/api/v2/returns/${enc(p.id)}/complete`), x => x.billing_note ? '退货单已完成。' + x.billing_note : '退货单已完成')) P.start();
    };
    if ($('#ruLegacy')) $('#ruLegacy').onclick = () => inspect(parent.raw);
    if (!canRegister) return;
    const remember = () => { last = {sku: ($('#ruSku').value || '').trim(), category: $('#ruCat').value, return_reason: $('#ruReason').value}; };
    const register = async (body, el) => {
      remember();
      if (modeA && !last.sku) return fail($('#ruSku'), '先扫商品（SKU / 条码）');
      const r = await run(() => post('/api/v2/return-units', {[key]: p.id, sku: last.sku, category: last.category, return_reason: last.return_reason, ...body}),
        x => `已登记 ${x.count} 件：${x.units.map(u => u.unit_no).join('，')}`);
      if (!r) return fail(el);
      station(p);
    };
    onEnter('#ruSku', async (v, el) => {
      if (!modeA || !v) { remember(); return $('#ruSerial').focus(); }
      const s = await get('/api/v2/scan/' + enc(v)).catch(() => null);
      if (!s || s.type !== 'sku') return fail(el, '不是商品条码');
      el.value = s.sku; remember(); $('#ruSerial').focus();
    });
    onEnter('#ruSerial', (v, el) => {
      if (!v) return;
      const clean = v.replace(/\s/g, '');
      register({serials: [IMEI.test(clean) ? {imei: clean} : {serial_no: v}]}, el);
    });
    $('#ruQtyGo').onclick = () => { const n = Number($('#ruQty').value || 0); if (n < 1) return fail($('#ruQty'), '填件数'); register({quantity: n}, $('#ruQty')); };
    if (!missing) $('#ruSerial').focus();
  }

  /* ── one unit ── */
  const FLOW = [['received', '登记'], ['inspect', '初检'], ['test', '功能测试'], ['grade', '分级'], ['disposition', '处置'], ['done', '完成']];
  function stageOf(u, req) {
    if (u.status === 'received' || u.status === 'inspecting') return 'inspect';
    if (u.status === 'inspected') return req.test_required && u.function_result === 'untested' ? 'test' : 'grade';
    if (u.status === 'graded') return 'disposition';
    return 'done';
  }
  function unitGuide(u, req, stage) {
    const at = FLOW.findIndex(([k]) => k === stage), bat = u.status === 'battery_quarantine';
    const help = {received: '扫序列号 / IMEI 登记，每件一条记录。', inspect: '开箱，记使用状态、配件、锁、数据（有没有存储）、电池；拍这一步要求的照片。锁和数据不预填，查过才选。电池损坏或鼓包：马上停。',
      test: '只做脚本化功能测试（R05a）：通过 / NTF / 不通过 + 模块级故障代码。不拆机、不做电子故障诊断、不做元件级维修。擦除后在这里录证书号。',
      grade: `按这件适用的等级标准（第 ${u.grade_standard_version} 版）选等级。功能测试不通过的不能给 A / B；拿不准给低一级。`,
      disposition: '按等级选处置。只有未开封的能回原 SKU 当新品上架；开封、用过、翻新的可卖件走「B 品」（按渠道冻结存放）。有锁、没查锁、数据没清的不能卖、捐或交第三方。销毁、拆件（和标准里列的回收、捐赠）要客户审批，系统不会自动批准。维修只换模块。',
      done: 'SOP 检查项逐项打勾后完成；换标、重新包装、放行按处置做。'};
    return W.guide({title: '这一件的步骤', page: 'PDA · 退货逐件', note: bat ? '锂电隔离：流程已停' : '',
      steps: FLOW.map(([k, label], i) => ({label: k === 'test' && !req.test_required && u.function_result === 'untested' ? label + '（不用测）' : label,
        state: bat && i === Math.max(at, 1) ? 'bad' : i < at || (stage === 'done' && !OPEN.includes(u.status)) ? 'done' : i === at ? 'cur' : 'todo',
        help: bat && i === Math.max(at, 1) ? '电池损坏或鼓包，流程停在这一步：设备放锂电隔离位，其他步骤全部暂停。只由持「锂电池处理」（BATTERY）资质的人判定：电池没问题就回到这一步继续；已按危险品包装就定去向（销毁、回收按标准要客户审批）。' : help[k]}))});
  }
  async function unitView(id, opt) {
    css(); await meta();
    let u, req;
    try { [u, req] = await Promise.all([get('/api/v2/return-units/' + enc(id)), get(`/api/v2/return-units/${enc(id)}/requirements`)]); }
    catch (e) { toast(e.message, false); beep(false); return ctx ? station(ctx) : P.start(); }
    if (!ctx) ctx = u.return_id ? {kind: 'return', id: u.return_id} : u.task_id ? {kind: 'task', id: u.task_id} : null;
    const [std, sop] = await Promise.all([standard(u.grade_standard_id), sopFor(u)]);
    const stage = (opt && opt.stage) || stageOf(u, req);
    const head = `<div class="ru-head"><b>${esc(u.unit_no)}</b> ${pill(u.status_label, ST_CLS[u.status])}
      <div class="muted">${esc(u.parent_no || '')} · ${esc(u.sku || '—')}${u.serial_no ? ' · SN ' + esc(u.serial_no) : ''}${u.imei ? ' · IMEI ' + esc(u.imei) : ''}</div>
      <div class="muted">等级标准：${esc(std.name)}（第 ${esc(u.grade_standard_version)} 版）${u.grade_label ? ' · 等级 ' + esc(u.grade_label) : ''}${u.channel_label ? ' · ' + esc(u.channel_label) : ''}</div></div>`;
    setBack(() => (ctx ? station(ctx) : P.start()));
    const back = `<button class="big" id="ruBack">返回本单</button>`;
    const redBtn = OPEN.includes(u.status) && u.status !== 'battery_quarantine' ? '<button class="ru-red big" id="ruBat">⚠ 发现电池鼓包 / 损坏：马上停</button>' : '';
    if (u.status === 'battery_quarantine') return batteryView(u, req, std, sop, head);
    const body = stage === 'inspect' ? inspectForm(u, std) : stage === 'test' ? testForm(u, opt && opt.why ? Object.assign({}, req, {test_reason: opt.why}) : req, std) : stage === 'grade' ? gradeForm(u, req, std)
      : stage === 'disposition' ? dispositionForm(u, req, sop, std) : doneView(u, req, sop);
    const flash = FLASH && FLASH.id === u.id ? `<div class="ru-warn" id="ruFlash">⚠ ${esc(FLASH.text)}</div>` : '';
    FLASH = null;
    screen('单件 ' + u.unit_no, head + flash + unitGuide(u, req, stage) + sopPanel(u, sop) + body.html + redBtn + back);
    W.guideBind($('#root'));
    bindSop(u, sop, body.onSop);
    body.bind();
    $('#ruBack').onclick = () => (ctx ? station(ctx) : P.start());
    if ($('#ruBat')) $('#ruBat').onclick = () => stopNow(u, 'swollen');
  }
  // segmented choice: data-seg = field, data-val = value
  const seg = (name, map, value, stop) => `<div class="ru-seg" data-segbox="${esc(name)}">${Object.entries(map).map(([k, l]) =>
    `<button type="button" data-seg="${esc(name)}" data-val="${esc(k)}" class="${k === String(value) ? 'on' : ''} ${(stop || []).includes(k) ? 'stop' : ''}">${esc(l)}</button>`).join('')}</div>`;
  function bindSeg(F, onChange) {
    $$('#root [data-seg]').forEach(b => b.onclick = () => {
      const name = b.dataset.seg, v = b.dataset.val;
      F[name] = v === 'true' ? true : v === 'false' ? false : v;
      $$(`#root [data-seg="${name}"]`).forEach(x => x.classList.toggle('on', x === b));
      if (onChange) onChange(name, F[name]);
    });
  }
  // the inspection set the server will ask for (ext/return_units._inspect_set)
  function inspectKinds(std, F, value) {
    const rp = std.content.required_photos || {}, k = [...(rp.inspect || [])];
    if (F.serial) k.push(...(rp.inspect_if_serial || []));
    if (F.has_defect) k.push(...(rp.inspect_if_defect || []));
    const th = Number(std.content.video_value_threshold_minor || 0);
    if (th && F.use_state && F.use_state !== 'sealed' && Number(value || 0) >= th) k.push('unbox_video');
    return k;
  }

  function inspectForm(u, std) {
    const F = {use_state: u.use_state || '', accessories_complete: u.accessories_complete, lock_state: realLock(u.lock_state),
      battery_state: ['ok', 'none'].includes(u.battery_state) ? u.battery_state : '', has_defect: !!u.has_defect, serial: u.serial_no || u.imei || ''};
    const pb = photoBox('ruInspPh', inspectKinds(std, F, u.declared_value_minor), haveKinds(u));
    const ch = s => (std.content.channels[s] || {}).label || '';
    const category = () => ($('#ruCat2') && $('#ruCat2').value) || u.category || '';
    const storage = () => hasStorage(std, category(), imeiOf(u, F.serial));
    const needLock = () => lockNeeded(std, category(), imeiOf(u, F.serial), F.use_state);
    const lockHint = () => (needLock() ? '必选：查激活锁 / FRP / MDM / 黑名单，没有锁选「无锁」。没查的不能卖、清货或捐' : '这个品类按标准不用查锁；查了可以记');
    const dataHint = () => (storage() ? '必选：有存储的设备，先判断有没有存储。有个人数据可能的选「待擦除」' + (F.use_state === 'sealed' ? '；未开封、没开过机的选「未开封」' : '')
      : '这个品类按标准没有存储，可以不选');
    const html = u.status === 'received' ? `<div class="step cur"><div class="hint">开始初检<small>点了开始才计初检时间；做之前先看上面的 SOP 步骤</small></div><button class="primary big" id="ruStart">开始初检</button></div>` : `
      <div class="step"><div class="hint">扫序列号 / IMEI<small>没有的留空；和登记时一样的不用再扫</small></div><input id="ruSer" value="${esc(F.serial)}" autocomplete="off"></div>
      <div class="step"><div class="hint">使用状态<small>决定销售渠道：只有未开封的能当新品卖</small></div>${seg('use_state', META.use_states, F.use_state)}<div class="muted" id="ruCh">${esc(F.use_state ? '渠道：' + ch(F.use_state) : '')}</div></div>
      <div class="step"><div class="hint">配件齐全？</div>${seg('accessories_complete', {true: '齐全', false: '不全'}, F.accessories_complete)}</div>
      <div class="step"><div class="hint">电池</div>${seg('battery_state', META.battery_states, F.battery_state, ['damaged', 'swollen'])}
        <label style="margin-top:8px">电池健康度 %（看得到才填）<input id="ruHealth" type="number" inputmode="numeric" min="0" max="100" value="${esc(u.battery_health_pct ?? '')}"></label></div>
      <div class="step"><div class="hint">锁 / 数据<small>不预填：查过才选</small></div><div class="row"><label>锁状态<select id="ruLock"><option value="">请选（查过才选）</option>${opts(lockChoices(), F.lock_state)}</select><div class="ru-need" id="ruLockNeed"></div></label>
        <label>数据<select id="ruData"></select><div class="ru-need" id="ruDataNeed"></div></label></div>
        <p class="muted" style="margin:0">不打开、不浏览设备里的内容，只看有没有存储。有个人数据可能的选「待擦除」。</p></div>
      <div class="step"><div class="hint">缺陷 / 保修</div><label class="chk"><input type="checkbox" id="ruDefect" ${F.has_defect ? 'checked' : ''}> 有可见缺陷（要拍缺陷照）</label>
        <label class="chk"><input type="checkbox" id="ruWarr" ${u.warranty_repair ? 'checked' : ''}> 保修期内维修件</label>
        <label id="ruRetDateL" class="${u.warranty_repair ? '' : 'hide'}">还给消费者的日期<input id="ruRetDate" type="date" value="${esc(u.return_to_consumer_date || '')}"></label>
        <div class="row"><label>品类（必选）<select id="ruCat2"><option value="" disabled ${u.category ? '' : 'selected'}>请选（必选：决定数据、锁和测试）</option>${opts(META.categories, u.category)}</select></label><label>退货原因<select id="ruReason2">${opts(META.return_reasons, u.return_reason, '不知道')}</select></label></div>
        <label>平台预处置码（可空）<input id="ruPdc" value="${esc(u.platform_disposition_code || '')}"></label></div>
      <div class="step"><div class="hint">照片<small>服务端按等级标准检查，缺哪张会写出来</small></div>${pb.html()}</div>
      <label>备注（不写买家姓名、地址）<input id="ruNotes"></label>
      ${errBox}<button class="primary big" id="ruGo">提交初检</button>`;
    return {html, bind() {
      if ($('#ruStart')) { $('#ruStart').onclick = async () => { if (await stepRun(u, () => post(`/api/v2/return-units/${enc(u.id)}/start`, {}), '开始初检')) unitView(u.id); }; return; }
      pb.bind();
      // the data choices follow the use state (sealed_no_data only for sealed) and the category / IMEI (storage device: must choose)
      const needs = () => {
        const cur = $('#ruData').value;
        $('#ruData').innerHTML = dataOptions(F.use_state, storage(), cur || (u.data_state || ''), u.data_state);
        $('#ruDataNeed').textContent = dataHint(); $('#ruLockNeed').textContent = lockHint();
      };
      needs();
      const refresh = () => { pb.setKinds(inspectKinds(std, F, u.declared_value_minor)); needs(); };
      bindSeg(F, (name, v) => {
        if (name === 'battery_state' && ['damaged', 'swollen'].includes(v)) return stopNow(u, v);
        if (name === 'use_state') $('#ruCh').textContent = '渠道：' + ch(v);
        refresh();
      });
      $('#ruDefect').onchange = () => { F.has_defect = $('#ruDefect').checked; refresh(); };
      $('#ruSer').oninput = () => { const had = !!F.serial; F.serial = $('#ruSer').value.trim(); if (had !== !!F.serial) refresh(); else needs(); };
      $('#ruCat2').onchange = needs;
      onEnter('#ruSer', () => {});
      $('#ruWarr').onchange = () => { $('#ruRetDateL').classList.toggle('hide', !$('#ruWarr').checked); };
      $('#ruGo').onclick = async () => {
        if (!F.use_state) return fail(null, '选使用状态');
        if (F.accessories_complete === null || F.accessories_complete === undefined) return fail(null, '选配件齐全还是不全');
        if (!F.battery_state) return fail(null, '选电池状态（没有电池选「没有电池」）');
        const cat = $('#ruCat2').value;
        if (!cat) return failAt($('#ruCat2'), '先选品类：品类决定要不要判断数据、查锁和做功能测试');
        const lock = $('#ruLock').value, data = $('#ruData').value;
        if (needLock() && !lock) return failAt($('#ruLock'), '先查锁（激活锁 / FRP / MDM / 黑名单）：选查到的锁状态，没有锁选「无锁」');
        if (storage() && !data && !KEEP_DATA.includes(u.data_state)) return failAt($('#ruData'), '先判断有没有存储：选「没有存储」或「待擦除」');
        if (data === 'sealed_no_data' && F.use_state !== 'sealed') return failAt($('#ruData'), '「未开封，没有个人数据」只能用于未开封的件：请选「没有存储」或「待擦除」');
        if (pb.missing().length) return fail(null, '还差照片：' + pb.missing().map(kindLabel).join('、'));
        const body = {use_state: F.use_state, accessories_complete: F.accessories_complete, battery_state: F.battery_state,
          battery_health_pct: $('#ruHealth').value === '' ? null : Number($('#ruHealth').value), data_state: data, has_defect: F.has_defect,
          warranty_repair: $('#ruWarr').checked, return_to_consumer_date: $('#ruWarr').checked && $('#ruRetDate').value ? $('#ruRetDate').value : null,
          platform_disposition_code: $('#ruPdc').value.trim(), photo_ids: pb.ids(), notes: $('#ruNotes').value.trim()};
        if (lock) body.lock_state = lock;  // left out = the unit keeps its lock state (a new unit: 未查); never assumed 「无锁」
        body.category = cat;
        if ($('#ruReason2').value) body.return_reason = $('#ruReason2').value;
        const ser = $('#ruSer').value.replace(/\s/g, '') ? $('#ruSer').value.trim() : '';
        if (ser && ser !== (u.serial_no || u.imei || '')) { if (IMEI.test(ser.replace(/\s/g, ''))) body.imei = ser.replace(/\s/g, ''); else body.serial_no = ser; }
        const r = await stepRun(u, () => post(`/api/v2/return-units/${enc(u.id)}/inspect`, body), x => x.stopped ? '已停止：锂电隔离' : '初检已记' + (x.test_required ? '；要做功能测试：' + x.test_reason : '；' + (x.test_reason || '')));
        if (r) unitView(u.id);
      };
    }};
  }

  function testForm(u, req, std) {
    const F = {function_result: '', battery_state: ''};
    const t0 = Date.now();
    const pb = photoBox('ruTestPh', req.photos.test.map(p => p.kind), haveKinds(u));
    const lockOpen = !realLock(u.lock_state) && lockNeeded(std, u.category, u.imei, u.use_state);
    const dataKeys = Object.keys(META.data_states).filter(k => k !== 'sealed_no_data' || u.use_state === 'sealed');
    const html = `<div class="step"><div class="hint">功能测试（R05a）<small>${esc(req.test_reason || '')}</small></div>
      <p class="muted" style="margin:0 0 8px">只跑测试软件 / 测试脚本，看结果。不拆机，不做电子故障诊断（R05b），不做元件级维修。测不出原因的记模块级故障代码。</p>
      ${seg('function_result', {pass: '通过', ntf: 'NTF 未发现故障', fail: '不通过'}, '')}
      <label id="ruFaultL" class="hide" style="margin-top:8px">故障代码（模块级，例如 SCREEN、BATTERY、PORT、CAMERA）<input id="ruFault"></label></div>
      <div class="step"><div class="hint">锁 / 序列号</div><div class="row"><label>锁状态<select id="ruLock"><option value="">不改（现在：${esc(u.lock_state_label || '未查')}）</option>${opts(lockChoices(), '')}</select>
        ${lockOpen ? '<div class="ru-need">还没查锁：开机后在这里记（没查的不能卖、清货或捐）</div>' : ''}</label>
        <label>设备里读出的序列号 / IMEI<select id="ruMatch"><option value="">没核对</option><option value="true">和外壳 / 包装一致</option><option value="false">不一致（报异常）</option></select></label></div></div>
      <div class="step"><div class="hint">电池</div>${seg('battery_state', META.battery_states, '', ['damaged', 'swollen'])}
        <label style="margin-top:8px">电池健康度 %<input id="ruHealth" type="number" inputmode="numeric" min="0" max="100" value="${esc(u.battery_health_pct ?? '')}"></label></div>
      <div class="step"><div class="hint">数据</div><div class="row"><label>数据状态<select id="ruData"><option value="">不改（现在：${esc(u.data_state_label || '未判断')}）</option>${dataKeys.map(k => `<option value="${k}">${esc(META.data_states[k])}</option>`).join('')}</select>
        ${req.data_problem ? `<div class="ru-need">${esc(req.data_problem)}</div>` : ''}</label>
        <label>擦除证书号（已擦除 / 存储已销毁必填）<input id="ruCert"></label></div></div>
      <label>测试工具 / 软件和版本<input id="ruTool"></label>
      <div class="step"><div class="hint">照片</div>${pb.html()}</div>
      <label>备注<input id="ruNotes"></label>
      ${errBox}<button class="primary big" id="ruGo">提交测试结果</button>`;
    return {html, bind() {
      pb.bind();
      bindSeg(F, (name, v) => {
        if (name === 'battery_state' && ['damaged', 'swollen'].includes(v)) return stopNow(u, v);
        if (name === 'function_result') $('#ruFaultL').classList.toggle('hide', v !== 'fail');
      });
      $('#ruGo').onclick = async () => {
        if (!F.function_result) return fail(null, '选测试结果');
        if (F.function_result === 'fail' && !$('#ruFault').value.trim()) return fail($('#ruFault'), '不通过要写故障代码');
        if (['wiped', 'media_destroyed'].includes($('#ruData').value) && !$('#ruCert').value.trim()) return fail($('#ruCert'), '已擦除 / 存储已销毁要填证书号（逐台证书）');
        if (pb.missing().length) return fail(null, '还差照片：' + pb.missing().map(kindLabel).join('、'));
        const body = {function_result: F.function_result, fault_code: $('#ruFault').value.trim(),
          battery_health_pct: $('#ruHealth').value === '' ? null : Number($('#ruHealth').value), test_tool: $('#ruTool').value.trim(),
          photo_ids: pb.ids(), minutes: minutesSince(t0), notes: $('#ruNotes').value.trim()};
        if ($('#ruLock').value) body.lock_state = $('#ruLock').value;  // '' = keep the recorded lock state
        if (F.battery_state) body.battery_state = F.battery_state;
        if ($('#ruData').value) { body.data_state = $('#ruData').value; body.data_certificate_ref = $('#ruCert').value.trim(); }
        if ($('#ruMatch').value) body.serial_match = $('#ruMatch').value === 'true';
        const r = await stepRun(u, () => post(`/api/v2/return-units/${enc(u.id)}/test`, body), x => x.stopped ? '已停止：锂电隔离' : '测试结果已记' + (x.regrade_needed ? '，要重新分级' : '') + (x.warning ? '（有提示，见页面上方）' : ''));
        if (r) unitView(u.id);
      };
    }};
  }

  function gradeForm(u, req, std) {
    const F = {grade: ''};
    const t0 = Date.now();
    const pb = photoBox('ruGradePh', req.photos.grade.map(p => p.kind), haveKinds(u));
    const fails = u.function_result === 'fail';
    const testLink = !req.test_required && ['inspected', 'graded'].includes(u.status) ? '<button class="big" id="ruOptTest">另外做一次功能测试（标准不要求）</button>' : '';
    const html = `<div class="step"><div class="hint">分级<small>${esc(META.use_states[u.use_state] || '')} · 功能 ${esc(u.function_result_label || '')} · ${esc(u.lock_state_label || '')}</small></div>
      ${std.content.grades.map(g => { const off = fails && g.function_ok_required; return `<button type="button" class="ru-g" data-grade="${esc(g.code)}" ${off ? 'disabled' : ''}><b>${esc(g.name)}</b>
        <small>外观：${esc(g.appearance || '—')} · 功能：${esc(g.function || '—')} · 包装：${esc(g.packaging || '—')}${off ? ' · 测试不通过，不能评这一级' : ''}</small></button>`; }).join('')}
      <p class="muted" style="margin:4px 0 0">渠道看使用状态，不看字母：${esc((std.content.channels[u.use_state] || {}).label || '先初检')}</p>
      ${u.use_state && u.use_state !== 'sealed' ? `<p class="muted" style="margin:4px 0 0">「${esc(META.use_states[u.use_state] || u.use_state)}」的件评了 A / B 也不回原 SKU 当新品：处置时可卖的走「B 品」（按渠道冻结存放）。</p>` : ''}</div>
      ${req.photos.grade.length ? `<div class="step"><div class="hint">照片</div>${pb.html()}</div>` : ''}
      <label>备注<input id="ruNotes"></label>
      ${errBox}<button class="primary big" id="ruGo">提交等级</button>${testLink}`;
    return {html, bind() {
      if (req.photos.grade.length) pb.bind();
      $$('#root [data-grade]').forEach(b => b.onclick = () => { F.grade = b.dataset.grade; $$('#root [data-grade]').forEach(x => x.classList.toggle('on', x === b)); });
      $('#ruGo').onclick = async () => {
        if (!F.grade) return fail(null, '选一个等级');
        if (pb.missing().length) return fail(null, '还差照片：' + pb.missing().map(kindLabel).join('、'));
        const r = await stepRun(u, () => post(`/api/v2/return-units/${enc(u.id)}/grade`, {grade: F.grade, photo_ids: pb.ids(), minutes: minutesSince(t0), notes: $('#ruNotes').value.trim()}),
          x => '等级已记：' + x.grade_label + (x.default_disposition ? '；默认处置：' + (META.dispositions[x.default_disposition] || x.default_disposition) : ''));
        if (r) unitView(u.id);
      };
      if ($('#ruOptTest')) $('#ruOptTest').onclick = () => unitView(u.id, {stage: 'test', why: '标准不要求，另外多测一次'});
    }};
  }

  /* restock vs b_stock (UWG): only a sealed unit whose standard maps sealed to the 'new' channel goes back into the original
     SKU's sellable stock; a sellable opened / used / refurbished unit is B-stock, held apart under its channel */
  function channelNote(u, std) {
    const ch = std.content.channels[u.use_state] || {};
    if (u.use_state === 'sealed') {
      return ch.channel === 'new' ? '未开封：可卖的等级可以「重新上架（原 SKU 可售）」，包装要处理的选「换标重包后上架」。'
        : `按等级标准未开封的走「${ch.label || ch.channel}」渠道，不是新品渠道：可卖的选「B 品」。`;
    }
    return `「${META.use_states[u.use_state] || '未初检'}」的不能回原 SKU 当新品上架（UWG：开封、用过、翻新的不是新货）。可卖的选「B 品（开封品 / 二手渠道）」：`
      + `按渠道「${ch.label || ch.channel || 'B 品'}」单独冻结存放，不进原 SKU 的可售库存，正常出库不会拣到。`;
  }
  function dispositionForm(u, req, sop, std) {
    const F = {disposition: ''};
    const rejected = u.disposition_status === 'rejected', changing = u.status === 'dispositioned';
    // SOP checks: the tick boxes of the SOP panel; when the panel has none but the server's revision has checks, they are
    // ticked here. The disposition says sop_checks_confirmed only when every box is ticked (server: 409 otherwise).
    const panel = checksOf(sop), own = panel.length ? [] : (req.sop_checks || []), ownTicks = new Set();
    const missing = () => (panel.length ? sopMissing(u, sop) : own.filter((_, i) => !ownTicks.has(i)).length);
    const confirmed = () => (panel.length + own.length) > 0 && missing() === 0;
    const lockOpen = req.lock_check_required && !realLock(u.lock_state);
    const fixable = (lockOpen || req.data_problem) && ['inspected', 'graded'].includes(u.status);
    const html = `${rejected ? `<div class="step" style="border-color:#b7791f"><div class="hint">客户拒绝了「${esc(u.disposition_label)}」<small>${esc(u.approval_reason || '')}：请重新定处置</small></div></div>` : ''}
      ${changing ? `<div class="ru-warn">改处置：现在是「${esc(u.disposition_label)}」（${esc(u.disposition_status_label || '')}）。新处置不带旧的审批。</div>` : ''}
      <div class="ru-info" id="ruChNote">${esc(channelNote(u, std))}</div>
      ${lockOpen || req.data_problem ? `<div class="ru-warn">${lockOpen ? '还没查锁（激活锁 / FRP / MDM / 黑名单）：不能卖、清货或捐。' : ''}${esc(req.data_problem || '')}
        ${fixable ? '<button class="big" id="ruFix">去功能测试补记锁 / 数据（之后要重新分级）</button>' : ''}</div>` : ''}
      <div class="step"><div class="hint">处置<small>${esc(u.grade_label)}；虚线框 = 这件的默认处置（按使用状态）</small></div>
      ${req.allowed_dispositions.map(d => `<button type="button" class="ru-d ${d.code === req.default_disposition ? 'def' : ''}" data-disp="${esc(d.code)}" ${d.blocked ? 'disabled' : ''}>
        <div class="ru-dl">${esc(d.label)}${d.blocked ? `<small>不能选：${esc(d.blocked)}</small>` : ''}</div>${d.approval ? pill('需客户审批', 'warn') : ''}</button>`).join('')}
      <label style="margin-top:8px">原因（销毁至少 5 个字；要审批的写清楚为什么）<input id="ruReason"></label></div>
      <div id="ruSopGate"></div>
      <label>备注<input id="ruNotes"></label>
      ${errBox}<button class="primary big" id="ruGo">定处置，完成这一件</button>`;
    const gate = () => {
      const n = missing(), el = $('#ruSopGate'), go = $('#ruGo'); if (!el || !go) return;
      el.innerHTML = (own.length ? `<div class="step"><div class="hint" style="font-size:16px">SOP 检查项（已勾 ${own.length - n}/${own.length}）<small>这件的 SOP 修订要求逐项检查后打勾</small></div>
          ${own.map((c, i) => `<label class="chk"><input type="checkbox" data-own="${i}" ${ownTicks.has(i) ? 'checked' : ''}> ${esc(c)}</label>`).join('')}</div>` : '')
        + (n ? `<div class="step" style="border-color:#b4432f"><div class="hint" style="font-size:16px">SOP 还有 ${n} 项检查没打勾<small>${panel.length ? '打开上面的「SOP 步骤」，做完逐项打勾，才能完成' : '在上面逐项打勾，才能完成'}</small></div></div>` : '');
      $$('#ruSopGate [data-own]').forEach(cb => cb.onchange = () => { if (cb.checked) ownTicks.add(Number(cb.dataset.own)); else ownTicks.delete(Number(cb.dataset.own)); gate(); });
      go.disabled = n > 0;
    };
    return {html, onSop: gate, bind() {
      gate();
      $$('#root [data-disp]').forEach(b => b.onclick = () => { if (b.disabled) return; F.disposition = b.dataset.disp; $$('#root [data-disp]').forEach(x => x.classList.toggle('on', x === b)); });
      if ($('#ruFix')) $('#ruFix').onclick = () => unitView(u.id, {stage: 'test', why: '补记锁 / 数据（擦除的录证书号）；之后重新分级'});
      $('#ruGo').onclick = async () => {
        if (missing()) return fail(null, 'SOP 检查项还没全部打勾');
        if (!F.disposition) return fail(null, '选一个处置');
        const reason = $('#ruReason').value.trim();
        if (F.disposition === 'destroy' && reason.length < 5) return fail($('#ruReason'), '销毁必须写原因（至少 5 个字）');
        const notes = [$('#ruNotes').value.trim(), sopNote(u, sop)].filter(Boolean).join('；');
        const r = await stepRun(u, () => post(`/api/v2/return-units/${enc(u.id)}/disposition`, {disposition: F.disposition, reason, notes, sop_checks_confirmed: confirmed()}),
          x => x.approval_required ? '已定处置，等客户审批' : x.status === 'awaiting_repair' ? '进维修队列（只换模块）'
            : x.disposition === 'b_stock' ? '已定处置：B 品，按渠道冻结存放（不进可售库存）' : '已定处置');
        if (r) unitView(u.id);
      };
    }};
  }

  function doneView(u, req, sop) {
    const d = u.disposition, ok = u.status === 'dispositioned' && ['proposed', 'approved'].includes(u.disposition_status);
    // the server checks the disposition again at release (UWG new goods, lock, data, ESPR): a decision that is refused now
    // may be changed (an approved one loses its approval)
    const cur = ok ? (req.allowed_dispositions || []).find(x => x.code === d) : null, blocked = cur ? cur.blocked : '';
    const procs = ok && !blocked && PROCESSABLE.includes(d) ? Object.entries(META.process_actions) : [];
    const leaving = (META.leaving_dispositions || []).includes(d), relPh = (req.photos.release || {})[d] || [];
    const relBox = ok && !blocked && d !== 'refurbish' && relPh.length ? photoBox('ruRelPh', relPh.map(p => p.kind), haveKinds(u)) : null;
    const relHint = leaving ? '要填交接单号（送货单、运单号、处理厂证书号等）'
      : ['restock', 'repack_relabel'].includes(d) ? (u.mode === 'A' ? '我方库存：进退货区，原 SKU 可售，系统生成上架任务' : '仓库方的货：只记结果，不动库存')
      : d === 'b_stock' ? 'B 品：按渠道单独冻结存放（不进原 SKU 的可售库存，不生成上架任务，正常出库不会拣到）'
      : '留在隔离位，等客户下一步指示';
    let html = `<div class="step" style="border-color:#3f7d5a"><div class="hint">这一件：${esc(u.status_label)}<small>${esc(u.grade_label || '')}${u.channel_label ? ' · ' + esc(u.channel_label) : ''}</small></div>
      <div class="ru-kv"><span>处置</span><b>${esc(u.disposition_label || '—')}</b><span>处置状态</span><b>${esc(u.disposition_status_label || '—')}</b>
      ${u.stock_state ? `<span>库存</span><b>${esc({available: '可售（原 SKU）', hold: '冻结（隔离位）', damaged: '破损冻结', out: '已出库'}[u.stock_state] || u.stock_state)}</b>` : ''}
      ${u.approver_name ? `<span>客户审批人</span><b>${esc(u.approver_name)}</b>` : ''}${u.approval_ref ? `<span>书面批准编号</span><b>${esc(u.approval_ref)}</b>` : ''}
      ${u.espr_exemption ? `<span>ESPR 例外依据</span><b>${esc(u.espr_exemption_label || u.espr_exemption)}</b>` : ''}${u.handover_ref ? `<span>交接单号</span><b>${esc(u.handover_ref)}</b>` : ''}</div>
      ${u.disposition_status === 'awaiting_approval' ? '<p class="muted">等客户审批：批准前不能放行。先做下一件，批准后再回来放行。</p>' : ''}
      ${u.status === 'awaiting_repair' ? '<p class="muted">进维修队列：只换模块，不做元件级维修和电子故障诊断。维修单下一阶段上线。</p>' : ''}
      ${req.battery_qualification_required && OPEN.includes(u.status) ? '<p class="ru-need">锂电件：工序、补证据和放行只由持「锂电池处理」（BATTERY）资质的人做。</p>' : ''}</div>`;
    if (blocked) html += `<div class="ru-warn">「${esc(u.disposition_label)}」现在不能执行：${esc(blocked)}<button class="primary big" id="ruRedo">重新定处置${u.disposition_status === 'approved' ? '（原审批作废）' : ''}</button></div>`;
    if (procs.length) html += `<div class="step"><div class="hint">工序<small>每样做一次；${d === 'repack_relabel' ? '换标重包：先做换标或重新包装才能放行' : d === 'refurbish' ? '翻新：清洁后重新分级' : '按处置需要做'}</small></div>
      ${procs.map(([k, l]) => `<button type="button" class="big" data-proc="${esc(k)}" ${u.processes && u.processes[k] ? 'disabled' : ''}>${esc(l)}${u.processes && u.processes[k] ? ' ✓' : ''}</button>`).join('')}<div id="ruProcBox"></div></div>`;
    if (ok && !blocked && d === 'refurbish') html += '<button class="primary big" id="ruRegrade">清洁完了，重新分级</button>';
    else if (ok && !blocked) html += `<div class="step"><div class="hint">放行<small>${esc(relHint)}</small></div>
      ${leaving ? '<label>交接单号<input id="ruHand"></label>' : ''}${['restock', 'repack_relabel'].includes(d) && u.mode === 'A' ? '<label>扫退货区库位（可空，系统选）<input id="ruLoc" placeholder="扫库位"></label>' : ''}
      ${relBox ? relBox.html() : ''}${errBox}<button class="primary big" id="ruRel">放行</button></div>`;
    if (ok && !blocked && u.disposition_status === 'proposed') html += '<button class="big" id="ruRedo">改处置</button>';
    html += '<button class="big" id="ruNext">下一件</button>';
    return {html, bind() {
      if (relBox) relBox.bind();
      if ($('#ruRedo')) $('#ruRedo').onclick = () => unitView(u.id, {stage: 'disposition'});
      $$('#root [data-proc]').forEach(b => b.onclick = () => {
        const a = b.dataset.proc, kinds = ((req.photos.process || {})[a] || []).map(p => p.kind), t0 = Date.now();
        const box = photoBox('ruProcPh', kinds, haveKinds(u));
        $('#ruProcBox').innerHTML = `<div class="step cur"><div class="hint">${esc(META.process_actions[a])}</div>${box.html()}<label>备注<input id="ruPN"></label><button class="primary big" id="ruPGo">${esc(META.process_actions[a])}完成</button></div>`;
        box.bind();
        $('#ruPGo').onclick = async () => {
          if (box.missing().length) return fail(null, '还差照片：' + box.missing().map(kindLabel).join('、'));
          if (await stepRun(u, () => post(`/api/v2/return-units/${enc(u.id)}/process`, {action: a, photo_ids: box.ids(), minutes: minutesSince(t0), notes: $('#ruPN').value.trim()}), META.process_actions[a] + '已记')) unitView(u.id);
        };
      });
      if ($('#ruRegrade')) $('#ruRegrade').onclick = () => unitView(u.id, {stage: 'grade'});
      if ($('#ruRel')) { const t0 = Date.now(); $('#ruRel').onclick = async () => {
        const hand = $('#ruHand') ? $('#ruHand').value.trim() : '';
        if (leaving && hand.length < 3) return fail($('#ruHand'), '填交接单号');
        if (relBox && relBox.missing().length) return fail(null, '还差照片：' + relBox.missing().map(kindLabel).join('、'));
        const r = await stepRun(u, () => post(`/api/v2/return-units/${enc(u.id)}/release`, {handover_ref: hand, location_code: $('#ruLoc') ? $('#ruLoc').value.trim() : '',
          photo_ids: relBox ? relBox.ids() : [], minutes: minutesSince(t0), notes: ''}),
          x => x.stock_state === 'available' ? '已放行：可售库存 + 上架任务' : x.disposition === 'b_stock' ? '已放行：B 品冻结存放（不进可售库存）' : '已放行');
        if (r) unitView(u.id);
        else if ($('#ruErr') && /请重新定处置/.test($('#ruErr').textContent)) unitView(u.id);  // re-read: the refused decision gets 「重新定处置」
      }; }
      $('#ruNext').onclick = () => (ctx ? station(ctx) : P.start());
    }};
  }

  /* ── battery: the red STOP page ── */
  function stopNow(u, state) {
    const pb = photoBox('ruStopPh', ['battery'], new Set(), null, true);
    screen('停止 ' + u.unit_no, `<div class="ru-stop"><h2>⚠ 停止作业：${esc(META.battery_states[state] || state)}</h2><ol>${BATTERY_RULE.map(x => `<li>${esc(x)}</li>`).join('')}</ol></div>
      <div class="step"><div class="hint">电池状况照<small>能安全拍就拍；不安全就不拍，先隔离</small></div>${pb.html()}</div>
      <button class="danger big" id="ruStopGo" style="background:#b4432f;color:#fff;border-color:#b4432f">确认：已停下，报锂电隔离</button>
      <button class="big" id="ruStopBack">选错了，返回</button>`);
    pb.bind();
    setBack(() => unitView(u.id));
    $('#ruStopBack').onclick = () => unitView(u.id);
    $('#ruStopGo').onclick = async () => {
      const r = await stepRun(u, () => post(`/api/v2/return-units/${enc(u.id)}/battery-alert`, {battery_state: state, photo_ids: pb.ids(), notes: '在 PDA 上报告'}), '已报锂电隔离：这一件停止作业');
      if (r) unitView(u.id);
    };
  }
  function batteryView(u, req, std, sop, head) {
    const t0 = Date.now();
    const F = {result: '', battery_state: '', disposition: ''};
    const pb = photoBox('ruBattPh', (req.photos.battery || []).map(p => p.kind), haveKinds(u));
    // where a packed unit goes: the server's list with the reason a choice is refused now (e.g. recycle / rtv of a storage device
    // whose data is not cleared)
    const dests = (req.allowed_dispositions || []).length ? req.allowed_dispositions
      : BATTERY_DISPOSITIONS.map(d => ({code: d, label: META.dispositions[d], approval: false, blocked: ''}));
    /* A unit stopped before its category / data judgement (e.g. STOP before the inspection) cannot be inspected or switched on
       in quarantine: the BATTERY holder records them here (server: ext/return_units._battery_data, the same data rules).
       recycle / rtv hand the device to a third party: cleared device contents only, recomputed as category / data change. */
    const CLEARED = ['no_storage', 'wiped', 'media_destroyed', 'sealed_no_data'], NEEDS_DATA = ['recycle', 'rtv'];
    const catNow = () => ($('#ruBCat') && $('#ruBCat').value) || u.category || '';
    const dataNow = () => ($('#ruBData') && $('#ruBData').value) || u.data_state || '';
    const dataOk = () => !hasStorage(std, catNow(), u.imei) || (CLEARED.includes(dataNow()) && (dataNow() !== 'sealed_no_data' || u.use_state === 'sealed'));
    const askCat = !u.category, askData = askCat || !dataOk();
    const dataKeys = Object.keys(META.data_states).filter(k => k !== 'sealed_no_data' || u.use_state === 'sealed');
    const blockedNow = d => (NEEDS_DATA.includes(d.code) ? (dataOk() ? '' : d.blocked || '先在上面选品类和数据状态') : d.blocked);
    const destOptions = () => '<option value="">请选</option>' + dests.map(d => { const b = blockedNow(d);
      return `<option value="${esc(d.code)}" ${b ? 'disabled' : ''}>${esc(d.label)}${d.approval ? '（要客户审批）' : ''}${b ? '（现在不能选）' : ''}</option>`; }).join('');
    const destNeeds = () => dests.filter(blockedNow).map(d => `<div class="ru-need">${esc(d.label)}：${esc(blockedNow(d))}</div>`).join('');
    const dataBox = askData ? `<div class="step"><div class="hint" style="font-size:15px">品类和数据<small>隔离件不开机、不擦除；有存储的设备没判断数据不能回收、退供应商</small></div>
      ${askCat ? `<label>品类（这件还没记）<select id="ruBCat"><option value="">请选</option>${opts(META.categories, '')}</select></label>` : ''}
      <label>数据状态<select id="ruBData"><option value="">${esc(u.data_state ? '不改（现在：' + (u.data_state_label || u.data_state) + '）' : '请选（有存储的设备必选）')}</option>${dataKeys.map(k => `<option value="${k}">${esc(META.data_states[k])}</option>`).join('')}</select></label>
      <label id="ruBCertRow" class="hide">证书号（已擦除 / 存储已销毁必填）<input id="ruBCert"></label></div>` : '';
    screen('锂电隔离 ' + u.unit_no, `<div class="ru-stop"><h2>⚠ 锂电隔离：流程已停</h2><div class="muted">${esc(u.battery_state_label)}${u.battery_at ? '' : ' · 等持 BATTERY 资质的人判定'}</div>
      <ol>${BATTERY_RULE.map(x => `<li>${esc(x)}</li>`).join('')}</ol></div>${head}${unitGuide(u, req, stageOf(Object.assign({}, u, {status: u.status_before_quarantine || 'received'}), req))}
      <details class="ru-sop"><summary>锂电判定（只限持「锂电池处理」BATTERY 资质的人）</summary>
        <p class="muted">系统按 HR 下发的资质核对工号；没有这项资质会被拒绝，并记入资质门禁拒绝。</p>
        ${seg('result', {cleared: '电池没问题（回到原来的步骤）', packed: '已按危险品包装'}, '')}
        <div id="ruBCleared" class="hide"><div class="hint" style="font-size:15px;margin-top:8px">电池状态</div>${seg('battery_state', {ok: META.battery_states.ok, none: META.battery_states.none}, '')}</div>
        <div id="ruBPacked" class="hide">${dataBox}<label style="margin-top:8px">去向<select id="ruBDisp">${destOptions()}</select></label>
          <div id="ruBNeed">${destNeeds()}</div>
          <label>原因（销毁至少 5 个字）<input id="ruBReason"></label></div>
        ${pb.html()}<label>备注<input id="ruBNotes"></label>${errBox}<button class="primary big" id="ruBGo">提交锂电判定</button></details>
      <button class="big" id="ruBEv">补拍电池照（持 BATTERY 资质的人）</button><button class="big" id="ruBack">返回本单</button>`);
    W.guideBind($('#root'));
    pb.bind();
    setBack(() => (ctx ? station(ctx) : P.start()));
    bindSeg(F, name => { if (name === 'result') { $('#ruBCleared').classList.toggle('hide', F.result !== 'cleared'); $('#ruBPacked').classList.toggle('hide', F.result !== 'packed'); } });
    const redest = () => {
      const keep = $('#ruBDisp').value;
      $('#ruBDisp').innerHTML = destOptions(); $('#ruBNeed').innerHTML = destNeeds();
      const still = dests.find(d => d.code === keep && !blockedNow(d)); $('#ruBDisp').value = still ? keep : '';
      if ($('#ruBCertRow')) $('#ruBCertRow').classList.toggle('hide', !['wiped', 'media_destroyed'].includes($('#ruBData').value));
    };
    if ($('#ruBCat')) $('#ruBCat').onchange = redest;
    if ($('#ruBData')) $('#ruBData').onchange = redest;
    $('#ruBack').onclick = () => (ctx ? station(ctx) : P.start());
    $('#ruBEv').onclick = async () => {
      const r = await W.photoSheet('电池状况照', [['battery', kindLabel('battery')]]); if (!r) return;
      if (await stepRun(u, () => post(`/api/v2/return-units/${enc(u.id)}/evidence`, {photo_ids: r.ids, notes: '锂电隔离：补拍电池照'}), '已保存')) unitView(u.id);
    };
    $('#ruBGo').onclick = async () => {
      if (!F.result) return fail(null, '选判定结果');
      if (F.result === 'cleared' && !F.battery_state) return fail(null, '选电池状态');
      if (F.result === 'packed' && !$('#ruBDisp').value) return fail(null, '选去向');
      const data = F.result === 'packed' && $('#ruBData') ? $('#ruBData').value : '', cert = $('#ruBCert') ? $('#ruBCert').value.trim() : '';
      if (['wiped', 'media_destroyed'].includes(data) && !cert) return fail($('#ruBCert'), '已擦除 / 存储已销毁要填证书号');
      if (pb.missing().length) return fail(null, '还差照片：' + pb.missing().map(kindLabel).join('、'));
      const body = {result: F.result, battery_state: F.result === 'cleared' ? F.battery_state : null, disposition: F.result === 'packed' ? $('#ruBDisp').value : '',
        reason: $('#ruBReason').value.trim(), photo_ids: pb.ids(), minutes: minutesSince(t0), notes: $('#ruBNotes').value.trim()};
      if (F.result === 'packed' && $('#ruBCat') && $('#ruBCat').value) body.category = $('#ruBCat').value;
      if (data) { body.data_state = data; body.data_certificate_ref = cert; }
      const r = await stepRun(u, () => post(`/api/v2/return-units/${enc(u.id)}/battery`, body), x => x.status === 'battery_quarantine' ? '锂电判定已记'
        : F.result === 'cleared' ? '锂电判定已记：回到「' + x.status_label + '」' : '锂电判定已记：' + x.disposition_label + (x.disposition_status === 'awaiting_approval' ? '，等客户审批' : '')
          + (x.warning ? '（有提示，见页面上方）' : ''));
      if (r) unitView(u.id);
    };
  }

  P.station = station;
  P.unit = unitView;
  window.PDARU = P;
})();
