/* Visual pages: 库位架构图 (racks by zone / aisle / bay / level, colored by fill) and the
   月台实时监控图 (dock floor plan; drag a waiting truck or a parked container onto a free dock). */
(function () {
  const {$, $$, esc, get, post, run, table} = W;
  const ZONES = {receiving: ['收货区', '📥'], storage: ['存储区', '🏗️'], pick: ['拣货区', '🛒'], packing: ['打包区', '📦'],
    shipping: ['发货区', '🚚'], returns: ['退货区', '↩️'], quarantine: ['隔离区', '🚧'], dock: ['月台', '🚛']};
  const ZONE_ORDER = ['receiving', 'storage', 'pick', 'packing', 'shipping', 'returns', 'quarantine', 'dock'];

  // A-01-02-03 → aisle "A-01", bay "02", level "03"; shorter codes degrade gracefully.
  function parse(code) {
    const t = code.split(/[-_.\s]+/).filter(Boolean);
    if (t.length >= 4) return {aisle: t.slice(0, -2).join('-'), bay: t[t.length - 2], level: t[t.length - 1]};
    if (t.length === 3) return {aisle: t.slice(0, 2).join('-'), bay: t[2], level: '1'};
    return {aisle: t[0] || code, bay: t[1] || code, level: '1'};
  }
  function fill(l) {
    if (l.frozen || !l.active) return {cls: 'frozen', pct: 0};
    if (!l.qty) return {cls: 'empty', pct: 0};
    if (!l.capacity) return {cls: 'used', pct: 100};
    const pct = Math.min(100, Math.round(l.qty / l.capacity * 100));
    return {cls: pct >= 90 ? 'full' : pct >= 60 ? 'busy' : 'used', pct};
  }

  async function locations() {
    const rows = await get('/api/v2/location-map');
    const q = ($('#lmQ') || {}).value || '';
    const zones = {};
    for (const l of rows) (zones[l.zone_type] ||= []).push(l);
    const total = rows.length, used = rows.filter(l => l.qty).length, frozen = rows.filter(l => l.frozen || !l.active).length;
    const hit = l => q && l.code.toUpperCase().includes(q.toUpperCase());
    const cell = l => {
      const f = fill(l), p = parse(l.code);
      return `<button class="bin ${f.cls}${hit(l) ? ' hit' : ''}" data-code="${esc(l.code)}" title="${esc(l.code)} · ${l.qty} 件${l.capacity ? ' / 容量 ' + l.capacity : ''} · ${l.skus} 个 SKU${l.held ? ' · 冻结 ' + l.held : ''}">
        <span class="bin-fill" style="height:${f.pct}%"></span><span class="bin-t">${esc(l.code.split(/[-_.\s]+/).length >= 3 ? 'L' + p.level : l.code)}</span>${l.qty ? `<span class="bin-q">${l.qty}</span>` : ''}</button>`;
    };
    const rack = (aisle, bins) => {
      const bays = {};
      for (const l of bins) (bays[parse(l.code).bay] ||= []).push(l);
      return `<div class="rack"><div class="rack-name">${esc(aisle)}</div><div class="rack-body">${Object.entries(bays).sort(([a], [b]) => a.localeCompare(b, undefined, {numeric: true})).map(([bay, ls]) =>
        `<div class="bay"><div class="bay-stack">${ls.sort((a, b) => parse(b.code).level.localeCompare(parse(a.code).level, undefined, {numeric: true})).map(cell).join('')}</div><div class="bay-no">${esc(bay)}</div></div>`).join('')}</div></div>`;
    };
    $('#main').innerHTML = `<div class="bar"><div class="grow"><h2 style="margin:0">库位架构图</h2><div class="muted">共 ${total} 个库位 · 有货 ${used} · 停用/冻结 ${frozen}。颜色 = 占用程度，点格子看里面的货。</div></div>
      <input id="lmQ" placeholder="找库位 / 扫库位码" value="${esc(q)}" style="max-width:220px"><button id="lmGo">定位</button>
      <span class="legend"><i class="bin empty"></i>空 <i class="bin used"></i>有货 <i class="bin busy"></i>60%+ <i class="bin full"></i>90%+ <i class="bin frozen"></i>停用/冻结</span></div>
      <div class="zones">${ZONE_ORDER.concat(Object.keys(zones).filter(z => !ZONE_ORDER.includes(z))).filter(z => zones[z]).map(z => {
        const aisles = {};
        for (const l of zones[z]) (aisles[parse(l.code).aisle] ||= []).push(l);
        const [name, icon] = ZONES[z] || [z, '📍'];
        return `<section class="zone zone-${z}"><div class="zone-h">${icon} ${esc(name)} <span class="muted">${zones[z].length} 个库位</span></div>
          <div class="zone-body">${Object.entries(aisles).sort(([a], [b]) => a.localeCompare(b, undefined, {numeric: true})).map(([a, ls]) => rack(a, ls)).join('')}</div></section>`;
      }).join('') || '<div class="empty">还没有库位，到「库位管理」新增</div>'}</div>`;
    $('#lmGo').onclick = locations;
    $('#lmQ').onkeydown = e => e.key === 'Enter' && locations();
    $$('#main .bin[data-code]').forEach(b => b.onclick = () => binDetail(b.dataset.code));
    const first = $('#main .bin.hit');
    if (first) first.scrollIntoView({block: 'center'});
  }
  async function binDetail(code) {
    const r = await run(() => get('/api/v2/scan/' + encodeURIComponent(code)));
    if (!r) return;
    modal(`<h3>库位 ${esc(code)} ${r.frozen ? '<span class="badge bad">冻结</span>' : ''}</h3>${table(r.stock || [], [['sku', 'SKU'], ['lot_code', '批次'], ['quantity', '数量'], ['reserved', '已占用'], ['status', '状态'], ['expiry_date', '效期']], {empty: '空库位'})}`);
  }

  /* ── dock floor plan ── */
  const STATE = {free: ['空闲', 'free'], blocked: ['停用', 'blocked']};
  function yardPlan(d) {
    const truck = (v, extra = '') => `<div class="veh ${v.kind === 'pickup' ? 'pickup' : ''} ${extra}" draggable="true" data-vid="${v.id}" title="拖到空闲月台即分配">
      <span class="veh-ico">${v.status === 'dropped' || v.status === 'parked' ? '📦' : v.kind === 'pickup' ? '🚜' : '🚛'}</span>
      <b>${esc(v.vehicle_no || v.container_no || v.description || v.visit_no)}</b><small>${esc(v.client_code || '')} · ${v.minutes} 分</small></div>`;
    const dock = k => {
      const v = k.visits[0], st = !v ? (STATE[k.status] || ['占用', 'busy']) : v.status === 'done' ? ['完成待签出', 'done'] : v.status === 'dropped' ? [v.empty_container ? '甩空柜' : '甩重柜', 'dropped'] : ['作业中', 'busy'];
      const pct = v && v.progress && v.progress.total ? Math.min(100, Math.round(v.progress.done / v.progress.total * 100)) : null;
      return `<div class="dock ${st[1]}" data-dock="${esc(k.dock)}" data-free="${k.status === 'free' ? 1 : ''}">
        <div class="dock-door">${esc(k.dock)}</div>
        <div class="dock-bay">${v ? `<div class="docked" data-open="${v.id}"><span class="veh-ico">${v.status === 'dropped' ? '📦' : v.kind === 'pickup' ? '🚜' : '🚛'}</span><b>${esc(v.vehicle_no || v.container_no || v.description)}</b>
          ${pct !== null ? `<div class="pbar"><i style="width:${pct}%"></i></div><small>${pct}% · ${v.progress.done}/${v.progress.total} ${esc(v.progress.unit)}</small>` : `<small>${v.minutes} 分钟</small>`}</div>`
          : k.status === 'free' ? '<div class="dock-hint">拖车辆到这里</div>' : ''}</div>
        <div class="dock-state">${st[0]}</div></div>`;
    };
    return `<div class="card yardmap"><div class="bar" style="margin-bottom:8px"><h3 class="grow" style="margin:0">月台实时监控图</h3>
      <span class="legend"><i class="lg free"></i>空闲 <i class="lg busy"></i>作业中 <i class="lg done"></i>完成待签出 <i class="lg dropped"></i>甩柜占用 <i class="lg blocked"></i>停用</span></div>
      <div class="ym-building">🏭 仓库</div>
      <div class="ym-docks">${d.docks.map(dock).join('') || '<div class="empty">没有月台（库位类型选「月台 dock」）</div>'}</div>
      <div class="ym-apron">
        <div class="ym-area"><div class="ym-h">🅿️ 等待区（${d.waiting.length}）<small>拖到空闲月台 = 安排作业</small></div><div class="ym-lane">${d.waiting.map(v => truck(v)).join('') || '<span class="muted">没有车辆等待</span>'}</div></div>
        <div class="ym-area"><div class="ym-h">📦 堆场（${d.dropped.filter(v => v.status === 'parked').length}）<small>拖回月台 = 重新上月台</small></div><div class="ym-lane">${d.dropped.filter(v => v.status === 'parked').map(v => truck(v, 'parked')).join('') || '<span class="muted">堆场空</span>'}</div></div>
        <div class="ym-area"><div class="ym-h">🛣️ 今日待到（${d.expected.length}）<small>点一下 = 到仓报到</small></div><div class="ym-lane">${d.expected.map(b => `<div class="veh expected${b.late ? ' late' : ''}" data-book="${esc(b.booking_no)}"><span class="veh-ico">🕒</span><b>${esc(b.container_no || b.vehicle_no || b.booking_no)}</b><small>${esc(b.slot_local || '')}${b.late ? ' · 已过时段' : ''}</small></div>`).join('') || '<span class="muted">今日预约都已到仓</span>'}</div></div>
      </div></div>`;
  }
  function wireYard(d, card, reload) {
    const all = [...d.waiting, ...d.dropped, ...d.docks.flatMap(k => k.visits)];
    let dragged = null;
    $$('.yardmap .veh[data-vid]').forEach(el => {
      el.ondragstart = e => { dragged = el.dataset.vid; e.dataTransfer.setData('text/plain', dragged); el.classList.add('dragging'); };
      el.ondragend = () => el.classList.remove('dragging');
    });
    $$('.yardmap .dock').forEach(el => {
      el.ondragover = e => { if (el.dataset.free) { e.preventDefault(); el.classList.add('over'); } };
      el.ondragleave = () => el.classList.remove('over');
      el.ondrop = async e => {
        e.preventDefault(); el.classList.remove('over');
        const vid = dragged || e.dataTransfer.getData('text/plain');
        if (vid && el.dataset.free && await run(() => post(`/api/v2/yard/visits/${vid}/assign`, {dock_code: el.dataset.dock}), `已安排到 ${el.dataset.dock}，司机页面已更新`)) reload();
      };
    });
    $$('.yardmap [data-open]').forEach(el => el.onclick = () => {
      const v = all.find(x => x.id === el.dataset.open);
      if (v) modal(`<h3>月台 ${esc(v.dock || '')}</h3>${card(v)}`);
    });
    $$('.yardmap [data-book]').forEach(el => el.onclick = () => {
      const b = d.expected.find(x => x.booking_no === el.dataset.book);
      YD.checkIn({booking_no: b.booking_no, container_no: b.container_no, vehicle_no: b.vehicle_no});
    });
  }
  window.MAPS = {locations, yardPlan, wireYard};
})();
