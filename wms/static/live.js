/* 实时作业看板 (WMS): every document being worked on in this warehouse — progress bar against the time bar,
   operators scanning on it in the last 10 minutes (a count, never names), overdue / at risk / stalled. */
(function () {
  const {$, $$, esc, get, put, run} = W;
  const LANES = [['unload', '整柜卸柜', 'container'], ['receive', '收货', 'package-plus'], ['transload', '快拆卸柜', 'forklift'],
    ['putaway', '上架', 'arrow-up-to-line'], ['pick', '波次拣货', 'shopping-cart'], ['outbound', '出库（按截单）', 'truck'],
    ['vas', '增值服务', 'tag'], ['returns', '退件质检', 'undo-2']];
  const RISK = {overdue: ['已超时', 'bad'], risk: ['有风险', 'warn'], stalled: ['停滞', 'warn'], ok: ['进行中', 'ok'], waiting: ['待开始', '']};
  const ORDER = ['overdue', 'risk', 'stalled', 'ok', 'waiting'];
  const pct = v => `${Math.round(Math.min(1, v || 0) * 100)}%`;
  const hhmm = iso => (iso ? new Date(iso).toLocaleTimeString('de-DE', {hour: '2-digit', minute: '2-digit'}) : '');
  let timer = null, last = null;

  function bars(c) {
    const qty = c.planned_qty ? `${c.done_qty}/${c.planned_qty} ${esc(c.unit)}` : `${c.done_qty || ''} ${esc(c.unit)}`;
    return `<div class="lv-bars"><div class="lv-bar"><span>进度</span><i><b style="width:${pct(c.progress)}"></b></i><em>${qty}</em></div>
      ${c.time_used != null ? `<div class="lv-bar time ${c.time_used > 1 ? 'bad' : c.risk === 'risk' ? 'warn' : ''}"><span>时间</span><i><b style="width:${pct(c.time_used)}"></b></i><em>${pct(c.time_used)}</em></div>` : ''}</div>`;
  }
  function cardHtml(c) {
    const stages = c.stages ? `<div class="lv-stages">${Object.entries(c.stages).map(([k, n]) => `<span class="${['暂停', '缺货'].includes(k) ? 'bad' : k === '已发' ? 'ok' : ''}">${esc(k)} ${n}</span>`).join('')}</div>` : '';
    return `<div class="lv-card r-${c.risk}" data-type="${esc(c.doc_type || '')}" data-id="${esc(c.doc_id || '')}">
      <div class="lv-h"><b>${esc(c.title)}</b><span class="badge ${RISK[c.risk][1]}">${RISK[c.risk][0]}</span></div>
      ${c.client ? `<div class="muted">${esc(c.client)}</div>` : ''}${bars(c)}${stages}
      <div class="lv-f"><span>${W.icon('users', 13)} ${c.operators} 人在扫</span><span>${c.due_at ? '截止 ' + hhmm(c.due_at) : ''}${c.projected_finish && c.risk !== 'waiting' ? ' · 预计 ' + hhmm(c.projected_finish) : ''}${c.risk === 'stalled' && c.last_scan_at ? ' · 最后扫码 ' + hhmm(c.last_scan_at) : ''}</span></div></div>`;
  }

  async function board() {
    clearTimeout(timer);
    const d = await get('/api/v2/live-work');
    last = d;
    const k = d.kpi;
    const lanes = LANES.map(([key, label, icon]) => [key, label, icon, d.cards.filter(c => c.lane === key).sort((a, b) => ORDER.indexOf(a.risk) - ORDER.indexOf(b.risk))]).filter(l => l[3].length);
    const isAdmin = W.me && W.me.role === 'admin';
    $('#main').innerHTML = `<div class="lv" id="lvBox"><div class="bar"><div class="grow"><h2 style="margin:0">实时作业看板</h2>
      <div class="muted">每 15 秒刷新 · ${hhmm(d.generated_at)} · 只显示单据进度和在扫人数，不显示个人。时间条跑在进度条前面 = 会超时。</div></div>
      ${isAdmin ? '<button id="lvSla">时效设置</button>' : ''}<button id="lvFull">${W.icon('layout-grid', 14)} 大屏</button></div>
      <div class="lv-kpis"><div><span>10 分钟内在扫</span><b>${k.active_operators}</b></div><div><span>近 1 小时扫码</span><b>${k.scans_last_hour}</b></div>
        <div><span>进行中</span><b>${k.in_progress}</b></div><div class="${k.overdue ? 'bad' : ''}"><span>已超时</span><b>${k.overdue}</b></div>
        <div class="${k.risk ? 'warn' : ''}"><span>有风险 / 停滞</span><b>${k.risk}</b></div></div>
      <section class="vz-card" style="margin-bottom:14px"><h3>心电图 · 近 3 小时扫码次数</h3><div class="vz-note">每 10 分钟一个点，按环节分开；线变平 = 这个环节停了，红色标出。</div>
        ${W.pulse((d.pulse || []).filter(p => p.points.some(v => v)).map(p => ({label: p.label, points: p.points})), [-180, -120, -60, 0].map(m => hhmm(new Date(new Date(d.generated_at).getTime() + m * 60000).toISOString())), '次')}
        ${(d.pulse || []).some(p => p.points.some(v => v)) ? '' : '<div class="vz-empty">近 3 小时没有扫码</div>'}</section>
      ${lanes.length ? `<div class="lv-lanes">${lanes.map(([key, label, icon, cards]) => `<section class="lv-lane"><div class="lv-lane-h">${W.icon(icon, 15)} ${esc(label)}<span>${cards.length}</span></div>${cards.map(cardHtml).join('')}</section>`).join('')}</div>`
        : '<div class="empty">现在没有进行中的作业</div>'}</div>`;
    $('#lvFull').onclick = () => (document.fullscreenElement ? document.exitFullscreen() : $('#lvBox').requestFullscreen && $('#lvBox').requestFullscreen());
    if ($('#lvSla')) $('#lvSla').onclick = slaDialog;
    $$('#main .lv-card[data-id]').forEach(el => el.onclick = () => {
      if (el.dataset.type === 'inbound' && window.asnDetail) asnDetail(el.dataset.id);
      if (el.dataset.type === 'transload' && window.TL) TL.detail(el.dataset.id);
    });
    timer = setTimeout(() => { if (location.hash.slice(1) === 'live' && !(typeof dlg !== 'undefined' && dlg.open)) board().catch(() => {}); }, 15000);
  }

  function slaDialog() {
    const d = last;
    modal(`<h3>时效设置（分钟）</h3><p class="muted">从开始作业算起（到货登记、收柜、生成上架任务、生成波次）。出库按订单的截单时间，不在这里设置。</p>
      <div class="row">${Object.entries(d.sla_labels).map(([k, l]) => `<label>${esc(l)}<input type="number" min="5" max="10080" name="${k}" value="${d.sla[k]}"></label>`).join('')}</div>
      <div class="bar" style="justify-content:flex-end"><button id="slaReset">恢复默认</button><button class="primary" id="slaSave">保存</button></div>`);
    $('#slaSave').onclick = async () => {
      const body = {};
      $$('#dlgBody input[name]').forEach(i => { body[i.name] = Number(i.value); });
      if (await run(() => put('/api/v2/ui-layout/sla', {layout: body}), '时效已保存')) { dlg.close(); board(); }
    };
    $('#slaReset').onclick = async () => { if (await run(() => put('/api/v2/ui-layout/sla', {layout: null}), '已恢复默认')) { dlg.close(); board(); } };
  }
  window.LIVE = {board};
})();
