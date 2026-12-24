/* 应用中心: one module list drives the sidebar and the tile home page.
   Admin sees everything and can drag tiles between groups; the layout is shared by the warehouse. */
(function () {
  const {$, $$, esc, get, put, run} = W;
  // [view, label, icon, adminOnly]
  const MODULES = [
    ['作业总览', [['home', '应用中心', 'layout-grid'], ['live', '实时作业看板', 'chart-line'], ['dash', '数据看板', 'chart-column'], ['exc', '异常中心', 'triangle-alert'], ['history', '作业记录', 'history']]],
    ['接单与工单', [['workorders', '工单中枢', 'clipboard-list'], ['tasks', 'ERP 作业指令', 'send'], ['womap', '工单映射 / 外部系统', 'plug', 1], ['hrsync', 'HR 下发 / 资质门禁', 'users']]],
    ['预约与收货', [['bookings', '入仓预约', 'calendar-clock'], ['yard', '月台实时监控', 'truck'], ['inbound', '入库单 / 收货', 'package-plus'], ['unplanned', '无预报来货', 'circle-help'], ['putaway', '上架任务', 'arrow-up-to-line']]],
    ['在库与补货', [['stock', '库存查询', 'search'], ['locmap', '库位架构图', 'warehouse'], ['invops', '移库 / 冻结 / 销毁', 'arrow-left-right'], ['replenish', '拣货位补货', 'refresh-cw'], ['counts', '盘点', 'clipboard-check'], ['flow', '盘点差异审核', 'scale'], ['reports', '库龄 / 效期 / 流水', 'hourglass']]],
    ['快拆与中转', [['tl', '快拆柜', 'container'], ['tlplans', '出库计划', 'route'], ['tlloads', '装车记录', 'forklift'], ['tlstats', '统计对比', 'chart-line']]],
    ['订单与出库', [['orders', '订单 / 审单', 'clipboard-list'], ['waves', '波次拣货', 'shopping-cart'], ['pack', '打包复核', 'package-check']]],
    ['发运交接', [['manifest', '出库交接', 'handshake']]],
    ['退货与质检', [['returns', '退货 / 无主件', 'undo-2'], ['runits', '退货逐件', 'scan-barcode', 1], ['gradestd', '等级标准', 'scale', 1], ['ruapprove', '销毁 / 拆件审批', 'clipboard-check', 1]]],
    ['增值作业', [['vas', '增值服务', 'tag']]],
    ['渠道与结算', [['prices', '报价 / 物流渠道', 'badge-euro', 1], ['clients', '客户 / 余额', 'users', 1], ['billing', '费用 / 账单', 'receipt', 1], ['feevoid', '待作废的卖家费用', 'receipt', 1]]],
    ['仓库与基础资料', [['locations', '库位管理', 'layers'], ['skus', '商品资料', 'box'], ['labels', '标签 / 打印机', 'printer']]],
    ['系统与对接', [['integrations', '物流商 / 平台 / 开放 API', 'plug', 1], ['bulk', '批量导入导出', 'file-spreadsheet', 1], ['settings', '账号 / ERP / 演示数据', 'settings', 1]]],
  ];
  const BY_VIEW = Object.fromEntries(MODULES.flatMap(([, items]) => items.map(([v, label, icon, adminOnly]) => [v, {v, label, icon, adminOnly: !!adminOnly}])));
  let admin = false, show = null, saved = null, draft = null, dragging = null;

  const defaults = () => MODULES.map(([group, items]) => ({group, items: items.map(i => i[0])}));
  function normalize(layout) {
    if (!Array.isArray(layout) || !layout.length) return defaults();
    const groups = layout.map(g => ({group: g.group, items: (g.items || []).filter(v => BY_VIEW[v])}));
    const placed = new Set(groups.flatMap(g => g.items));
    for (const g of defaults()) for (const v of g.items) {
      if (placed.has(v)) continue;
      let target = groups.find(x => x.group === g.group);
      if (!target) groups.push(target = {group: g.group, items: []});
      target.items.push(v);
    }
    return groups;
  }
  // 0.10: fees / statements and carrier / shop / seller API pages only where own stock is on (/api/v1/me own_stock:
  // mode stock + WMS_ALLOW_STOCK); everywhere else the WMS never bills and never faces sellers, so they are hidden
  const OWN_STOCK_ONLY = new Set(['billing', 'integrations']);
  const ownStock = () => !W.me || W.me.own_stock !== false;
  // …except the void action: outside own stock an admin still voids the seller fees left from before the switch (with a
  // reason, C§3.6); 「待作废的卖家费用」 shows only while there are any (/api/v1/me open_fees)
  const OWN_STOCK_OFF_ONLY = {feevoid: () => !ownStock() && Number((W.me && W.me.open_fees) || 0) > 0};
  const shown = v => (admin || !BY_VIEW[v].adminOnly) && (ownStock() || !OWN_STOCK_ONLY.has(v)) && (!OWN_STOCK_OFF_ONLY[v] || OWN_STOCK_OFF_ONLY[v]());
  const visible = layout => normalize(layout).map(g => ({group: g.group, items: g.items.filter(shown)})).filter(g => g.items.length);

  // Collapsible groups, remembered per browser; the group with the open page always stays open.
  const collapsedKey = 'wms_nav_collapsed';
  const getCollapsed = () => { try { return JSON.parse(localStorage.getItem(collapsedKey) || '{}'); } catch (e) { return {}; } };
  function renderSide() {
    const cur = location.hash.slice(1).split('?')[0], collapsed = getCollapsed();
    $('#side').innerHTML = visible(saved).map((g, gi) => {
      const open = g.items.includes(cur) || !collapsed[g.group] || window.innerWidth <= 820;
      return `<div class="sgrp${open ? ' open' : ''}"><button class="cap" data-g="${esc(g.group)}"><i></i>${esc(g.group)}<span>${g.items.length}</span><b>▾</b></button>` +
        (open ? g.items.map(v => `<a data-v="${v}" class="${v === cur ? 'on' : ''}"><span class="ico">${W.icon(BY_VIEW[v].icon, 16)}</span>${esc(BY_VIEW[v].label)}</a>`).join('') : '') + '</div>';
    }).join('');
    $$('#side a').forEach(a => a.onclick = () => show(a.dataset.v));
    $$('#side .cap').forEach(b => b.onclick = () => {
      const c = getCollapsed(); c[b.dataset.g] = !c[b.dataset.g];
      try { localStorage.setItem(collapsedKey, JSON.stringify(c)); } catch (e) { /* storage unavailable */ }
      renderSide();
    });
  }

  // Live numbers on tiles: what is waiting where.
  function badges(d) {
    const o = d.orders || {}, i = d.inbound || {}, sum = x => Object.values(x || {}).reduce((a, b) => a + b, 0);
    return {exc: sum(d.exceptions_open), orders: (o.pending || 0) + (o.on_hold || 0), waves: (o.ready_to_wave || 0) + (o.picking || 0),
      pack: d.to_pack || 0, manifest: d.to_handover || 0, putaway: d.putaway_open || 0,
      inbound: (i.submitted || 0) + (i.arrived || 0) + (i.receiving || 0), returns: (d.returns || {}).received || 0,
      vas: (d.vas || {}).requested || 0};
  }

  async function home() {
    const d = await get('/api/v2/dashboard').catch(() => ({}));
    const counts = badges(d), editing = draft !== null;
    const groups = editing ? draft : visible(saved);
    const tile = (v) => {
      const m = BY_VIEW[v], n = counts[v];
      return `<button class="tile25" data-v="${v}" draggable="${editing}">
        <span class="t-face">${W.icon(m.icon, 26)}${n ? `<span class="t-badge${v === 'exc' ? ' bad' : ''}">${n}</span>` : ''}</span>
        <span class="t-label">${esc(m.label)}</span></button>`;
    };
    $('#main').innerHTML = `<div class="bar"><div class="grow"><h2 style="margin:0">应用中心</h2>
      <div class="muted">${editing ? '把图标拖到别的分组或位置，保存后全仓库的菜单同步更新。' : admin ? '管理员可见全部功能，数字 = 正在等待处理的数量。' : '点图标进入，数字 = 正在等待处理的数量。'}</div></div>
      ${admin ? (editing ? `<button id="lgAdd">+ 新分组</button><button id="lgReset">恢复默认</button><button id="lgCancel">取消</button><button class="primary" id="lgSave">保存布局</button>`
        : `<button class="primary" id="lgEdit">编辑布局</button>`) : ''}</div>
      ${groups.map((g, gi) => `<section class="tgroup${editing ? ' editing' : ''}" data-g="${gi}" data-name="${esc(g.group)}">
        <div class="tg-head">${editing ? `<input class="tg-name" data-g="${gi}" value="${esc(g.group)}" maxlength="20"><button class="sm" data-up="${gi}">↑</button><button class="sm" data-down="${gi}">↓</button>${g.items.length ? '' : `<button class="sm" data-del="${gi}">删除空分组</button>`}`
          : `<b>${esc(g.group)}</b>`}<span class="muted">${g.items.length} 项</span></div>
        <div class="tgrid">${g.items.map(v => tile(v)).join('')}${editing && !g.items.length ? '<div class="empty">把图标拖到这里</div>' : ''}</div></section>`).join('')}`;
    if (!editing) {
      const allowed = new Set(groups.flatMap(g => g.items));
      W.flowDesk.mount($('#main .bar'), v => allowed.has(v) && BY_VIEW[v].label, show);
    }
    $$('#main .tile25').forEach(b => {
      b.onclick = () => { if (draft === null) show(b.dataset.v); };
      b.ondragstart = () => { dragging = b.dataset.v; b.classList.add('dragging'); };
      b.ondragend = () => { dragging = null; };
      b.ondragover = e => e.preventDefault();
      b.ondrop = e => { e.preventDefault(); e.stopPropagation(); drop(+b.closest('.tgroup').dataset.g, b.dataset.v); };
    });
    $$('#main .tgroup').forEach(s => { s.ondragover = e => draft && e.preventDefault(); s.ondrop = e => { e.preventDefault(); drop(+s.dataset.g, null); }; });
    if (!admin) return;
    if (!editing) { $('#lgEdit').onclick = () => { draft = normalize(saved); home(); }; return; }
    $$('#main .tg-name').forEach(x => x.oninput = () => { draft[+x.dataset.g].group = x.value; });
    $$('#main [data-up]').forEach(x => x.onclick = () => swap(+x.dataset.up, -1));
    $$('#main [data-down]').forEach(x => x.onclick = () => swap(+x.dataset.down, 1));
    $$('#main [data-del]').forEach(x => x.onclick = () => { draft.splice(+x.dataset.del, 1); home(); });
    $('#lgAdd').onclick = () => { draft.push({group: '新分组', items: []}); home(); };
    $('#lgCancel').onclick = () => { draft = null; home(); };
    $('#lgReset').onclick = () => confirm('恢复默认的分组和顺序？') && save(null);
    $('#lgSave').onclick = () => draft.some(g => !g.group.trim()) ? W.toast('分组名称不能为空', false) : save(draft.map(g => ({group: g.group.trim(), items: g.items})));
  }
  function drop(gi, beforeV) {
    if (!draft || !dragging || dragging === beforeV) return;
    draft.forEach(g => { g.items = g.items.filter(v => v !== dragging); });
    const items = draft[gi].items, at = beforeV ? items.indexOf(beforeV) : -1;
    items.splice(at < 0 ? items.length : at, 0, dragging);
    dragging = null;
    home();
  }
  function swap(i, step) {
    const j = i + step;
    if (j < 0 || j >= draft.length) return;
    [draft[i], draft[j]] = [draft[j], draft[i]];
    home();
  }
  async function save(layout) {
    const r = await run(() => put('/api/v2/ui-layout/console', {layout}), layout ? '布局已保存，全仓库菜单同步更新' : '已恢复默认布局');
    if (!r) return;
    saved = r.layout; draft = null;
    renderSide(); home();
  }

  async function init(isAdmin, showFn) {
    admin = isAdmin; show = showFn;
    saved = (await get('/api/v2/ui-layout/console').catch(() => ({}))).layout || null;
    renderSide();
  }
  const groupOf = v => (visible(saved).find(g => g.items.includes(v)) || {}).group;
  window.LAUNCH = {init, home, renderSide, groupOf, modules: BY_VIEW};
})();
