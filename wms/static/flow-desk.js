/* A route selects a set of existing actions. Permissions come from the host menu.
   Only the orders step carries filters; no dispatch, print or allocation defaults are changed. */
(() => {
  const {esc} = W;
  const types = {b2c:'一件代发', b2b:'B2B 大货', fba:'FBA 备货', wfs:'WFS 备货',
    temu:'Temu 送仓', transfer:'仓间调拨', self_pickup:'客户自提'};
  const labels = {
    sales_channel:{manual:'手工录入'}, label_mode:{api:'API 取单', upload:'上传面单', generated:'系统生成'},
    fulfillment_mode:{warehouse:'本仓履约', marketplace_fulfilled:'平台履约', warehouse_to_marketplace:'送平台仓',
      vendor_direct:'供应商直送', partner_warehouse:'合作仓履约'},
    operation_type:{parcel_outbound:'包裹出库', b2b_transfer:'大货转运', cross_dock_transfer:'越库中转',
      vendor_purchase_order:'采购订单', fba_inbound_prep:'FBA 备货', external_fulfillment_order:'外部履约单'}
  };
  const dimensions = {order_type:'业务类型', sales_channel:'销售来源', program:'平台业务',
    platform_service:'服务代码', carrier_channel:'承运渠道', fulfillment_mode:'履约模式',
    operation_type:'作业模式', label_mode:'渠道出单方式'};
  const routes = [
    ['甲方工单','workorders womap hrsync tasks exc history'],
    ['到仓入库','products bookings yard inbound unplanned putaway stock'],
    ['库存维护','stock replenish invops counts flow reports'],
    ['一件代发','orders waves pack manifest fees','b2c'],
    ['B2B 大货','orders waves pack exports trips manifest fees','b2b'],
    ['平台送仓','market orders waves pack exports trips manifest fees','fba wfs temu b2b'],
    ['快拆中转','tl tlplans tlloads tlstats'],
    ['仓间调拨','orders waves pack manifest stock','transfer'],
    ['客户自提','orders waves pack manifest','self_pickup'],
    ['退货换标','returns runits ruapprove vas repairs stock'],
    ['增值服务','vas repairs billing fees'],
    ['渠道与结算','market carriers prices billing fees feevoid']
  ];
  let routeName, preset, serial = 0;
  function mount(anchor, label, show, oms=false) {
    const canUse = routes.filter(([name]) => name !== '甲方工单' || label('workorders')).map(([name, keys, kinds]) => ({
      name, steps:keys.split(' ').filter(k => label(k)), kinds
    })).filter(r => r.steps.length && (!oms || !['甲方工单','库存维护'].includes(r.name)));
    if (!canUse.length) return;
    const desk = document.createElement('section');
    desk.className = 'card fd-desk';
    desk.setAttribute('aria-label','按业务找流程');
    if (anchor) anchor.after(desk);
    else document.querySelector('#main').prepend(desk);
    const buttons = document.createElement('div');
    buttons.className = 'bar';
    const strip = document.createElement('div');
    strip.className = 'fd-strip';
    desk.append(buttons, strip);
    const pick = route => {
      routeName = route.name;
      Array.from(buttons.children).forEach((btn, i) => {
        btn.classList.toggle('primary', canUse[i] === route);
        btn.setAttribute('aria-pressed', String(canUse[i] === route));
      });
      const kinds = route.kinds?.split(' ') || [];
      strip.innerHTML = (kinds.length > 1 ? `<label>订单类型 <select aria-label="送仓订单类型">
        ${kinds.map(k => `<option value="${k}">${types[k]}</option>`).join('')}</select></label>` : '') +
        route.steps.map((k, i) => `<button type="button" data-step="${k}"><b>${String(i+1).padStart(2,'0')}</b> ${esc(label(k))}</button>`).join('') +
        (kinds.length ? '<small class="muted">业务条件仅带入订单列表，可继续按渠道和模式筛选。</small>' : '');
      strip.querySelectorAll('button').forEach(btn => btn.onclick = () => {
        if (btn.dataset.step === 'orders') preset = strip.querySelector('select')?.value ?? kinds[0] ?? '';
        show(btn.dataset.step);
      });
    };
    canUse.forEach(route => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'sm';
      btn.textContent = route.name;
      btn.onclick = () => pick(route);
      buttons.append(btn);
    });
    pick(canUse.find(r => r.name === routeName) || canUse[0]);
  }

  function read(statusId, queryId, initial) {
    const n = ++serial;
    const st = document.getElementById(statusId)?.value ?? (preset === undefined ? initial : '');
    const q = document.getElementById(queryId)?.value ?? '';
    const params = new URLSearchParams({status:st,q});
    if (preset) params.set('order_type',preset);
    preset = undefined;
    document.querySelectorAll('#fd-filters select').forEach(el => {
      if (el.selectedOptions[0]?.dataset.missing) params.set('unassigned_carrier','true');
      else if (el.value) params.set(el.name, el.value);
    });
    return {st,q,statusId,queryId,params,current:() => serial === n};
  }

  function filters(desk, data, total, reload) {
    const form = document.createElement('div');
    form.className = 'fd-filters';
    form.id = 'fd-filters';
    const status = document.getElementById(desk.statusId);
    const fields = Object.keys(dimensions).filter(k => k !== 'program' || data?.programs || desk.params.has(k));
    let choices = data?.rows || [];
    for (const key of fields) {
      const value = desk.params.get(key) || '';
      const missing = key === 'carrier_channel' && desk.params.has('unassigned_carrier');
      const options = new Set(choices.map(row => row[key]).filter(Boolean));
      if (key === 'order_type') Object.keys(types).forEach(v => options.add(v));
      if (value) options.add(value);
      const select = document.createElement('select');
      select.name = key;
      if (key === 'order_type') select.id = 'oTy';
      select.add(new Option('全部', ''));
      if (key === 'carrier_channel') {
        const blank = new Option('未指定渠道','',false,missing);
        blank.dataset.missing = '1';
        select.add(blank);
      }
      const names = key === 'program' ? data?.programs : key === 'order_type' ? types : labels[key];
      [...options].sort().forEach(v => {
        const name = names && Object.prototype.hasOwnProperty.call(names,v) && names[v];
        select.add(new Option(name ? name + ' · ' + v : v, v, false, v === value));
      });
      const label = document.createElement('label');
      label.append(dimensions[key],select);
      form.append(label);
      if (value || missing) choices = choices.filter(row => row[key] === value);
      select.onchange = () => {
        // Later selections belong to the previous combination.
        const selects = [...form.querySelectorAll('select')];
        selects.slice(selects.indexOf(select)+1).forEach(s => s.selectedIndex = 0);
        reload();
      };
    }
    const reset = document.createElement('button');
    reset.textContent = '清空全部筛选';
    reset.onclick = () => {
      status.value = '';
      document.getElementById(desk.queryId).value = '';
      form.querySelectorAll('select').forEach(s => s.selectedIndex = 0);
      reload();
    };
    const tally = document.createElement('small');
    tally.className = 'muted';
    tally.textContent = (data ? '' : '渠道选项加载失败，请重新查询。') +
      (total >= 1000 ? '仅显示前 1,000 单' : '当前 ' + total + ' 单') + ' · 仅筛选本页订单';
    form.append(reset,tally);
    status.closest('.bar').after(form);
  }
  function describe(row) {
    return esc(types[row.order_type] || row.order_type) + `<div class="muted">${esc(
      [row.market?.name || row.platform_service, row.channel].filter(Boolean).join(' · ')
    )}</div>`;
  }
  // The unclaimed parcel pool remains a separate lookup and is never filtered by customer data.
  function documents(kind) {
    const n = ++serial;
    const inbound = kind === 'inbound';
    const old = document.getElementById('fd-' + kind);
    const query = new URLSearchParams(old ? new FormData(old) : undefined);
    const fields = inbound ? [
      ['inbound_type','到货类型',{container:'整柜',pallet:'托盘',ltl:'零担',parcel:'包裹',mixed_carton:'混箱',
        fba_return:'FBA 退仓',removal:'移除单',transfer:'调拨',walk_in:'现场交货'}],
      ['carrier','承运商全称'],
      ['status','入库状态',{draft:'草稿',submitted:'已预报',arrived:'已到仓',receiving:'收货中',received:'已收货',closed:'已关闭',cancelled:'已取消'}]
    ] : [
      ['source','退货来源',{advice:'退货预报',unknown:'无主件来源'}],
      ['status','退件状态',{expected:'预报中',received:'已签收',inspected:'已质检',completed:'已完成',unclaimed:'待认领'}]
    ];
    function mount(host, reload, count) {
      const form = document.createElement('form');
      form.className = 'card fd-filters';
      form.id = 'fd-' + kind;
      for (const [key,label,options] of fields) {
        const node = document.createElement('label');
        const el = document.createElement(options ? 'select' : 'input');
        el.name = key;
        if (options) {
          el.add(new Option('全部',''));
          Object.entries(options).forEach(([v,l]) => el.add(new Option(l,v)));
        } else el.placeholder = '与入库单一致';
        el.value = query.get(key) || '';
        node.append(label,el);
        form.append(node);
      }
      const go = document.createElement('button'), clear = document.createElement('button');
      go.className = 'primary';
      go.textContent = inbound ? '查询入库单' : '查询退货单';
      clear.textContent = '清空筛选';
      clear.type = 'button';
      clear.onclick = () => { form.reset(); reload(); };
      form.onsubmit = e => { e.preventDefault(); reload(); };
      const tally = document.createElement('small');
      tally.className = 'muted';
      tally.textContent = '显示 ' + count + ' 单' + (count === (inbound ? 500 : 1000) ? '（已达上限）' : '');
      form.append(go,clear,tally);
      host.prepend(form);
    }
    return {query,mount,current:() => n === serial};
  }

  const style = document.createElement('style');
  style.textContent = `.bar:has(+ .fd-filters) h2{white-space:nowrap}.fd-desk .bar,.fd-strip{display:flex;flex-wrap:wrap;gap:7px;align-items:center}
  .fd-strip{border-top:1px solid var(--line);padding-top:12px}
  .fd-strip b{font-size:11px;color:#1467a8;margin-right:3px}
  .fd-filters{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(150px,100%),1fr));align-items:end;gap:10px;margin:12px 0}
  .fd-filters label{display:grid;gap:4px;font-size:12px;min-width:0}
  .fd-filters select,.fd-filters input{min-width:0;width:100%;text-overflow:ellipsis}
  .fd-filters small{align-self:center;line-height:1.55}`;
  document.head.append(style);
  W.flowDesk = {mount,documents,read,filters,describe,leave:() => {serial++;}};
})();
