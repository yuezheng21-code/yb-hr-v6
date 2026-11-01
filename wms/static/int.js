/* Integrations: carrier accounts (物流商), open API keys + webhooks (ERP 对接), platform shops (店铺授权).
   Shared by the console (all clients) and the client portal (own data). Uses global main/modal/act. */
(function () {
  const {$, $$, esc, get, post, put, run, table, badge, form, dt} = W;
  const INT = {};
  const staff = () => W.me && W.me.role !== 'client';
  const tab = (id, label) => `<a data-int="${id}" style="cursor:pointer;padding:8px 12px;border-radius:9px;font-weight:650">${label}</a>`;

  INT.page = async (which) => {
    which = which || INT.last || 'carriers';
    INT.last = which;
    const GUIDES = {
      carriers: {title: '接物流商（实时面单）的流程', page: '物流商账号', steps: [{label: '选接口', state: 'cur', help: '聚合平台（Sendcloud / EasyPost / Shippo / ShipStation）一个账号覆盖上百家物流商；大客户直连 DHL / UPS / GLS；其它用「通用 REST」按文档填。'}, {label: '填账号', state: 'todo', help: '「新增物流商账号」：代码、接口、测试 / 生产环境、密钥（加密保存）、运费加价。'}, {label: '测试连接', state: 'todo', help: '点「测试连接」，看最近测试结果；不通先用测试环境。'}, {label: '渠道设为实时面单', state: 'todo', v: 'prices', help: '「报价 › 物流渠道」把渠道的面单方式改为「实时面单」并选账号和服务代码。'}, {label: '打包时自动取面单', state: 'todo', v: 'pack', help: '打包称重后系统下单取面单并打印；购买记录和错误在下面的列表。'}]},
      api: {title: '接客户 ERP（开放 API）的流程', page: '开放 API / Webhook', steps: [{label: '发 API Key', state: 'cur', help: '「新建密钥」给客户（按客户代码）；密钥只显示一次。'}, {label: '客户推单', state: 'todo', help: '客户按文档 POST 订单 / ASN，带幂等键；重复推送不会重复建单。'}, {label: '配 Webhook', state: 'todo', help: '「新建 Webhook」填客户回调地址和事件（发货、收货、异常）；带签名。'}, {label: '看事件日志', state: 'todo', help: '每次推送和回调都在事件记录里，失败的会重试。'}]},
      shops: {title: '接平台店铺的流程', page: '平台店铺授权', steps: [{label: '选平台', state: 'cur', help: '选平台模板（Amazon / Shopify / WooCommerce / TEMU …）。'}, {label: '授权', state: 'todo', help: '「连接」跳转平台登录授权；令牌加密保存，到期自动刷新。'}, {label: '映射', state: 'todo', help: '连接设置里对应店铺 SKU ↔ 仓库 SKU、服务类型 ↔ 渠道。'}, {label: '自动拉单 / 回传', state: 'todo', help: '订单按周期自动拉取进「订单」；发货后运单号自动回传。同步历史可查。'}]},
    };
    main().innerHTML = W.guide(Object.assign({go: v => show(v)}, GUIDES[which] || GUIDES.carriers)) + `<div class="card"><div class="bar">${tab('carriers', '物流商账号 / 实时面单')}${tab('api', '开放 API / Webhook（ERP 对接）')}${tab('shops', '平台店铺授权')}</div><div id="intBody"><div class="empty">加载中…</div></div></div>`;
    W.guideBind(main(), v => show(v));
    $$('[data-int]').forEach(a => { a.style.background = a.dataset.int === which ? '#e3effa' : ''; a.onclick = () => INT.page(a.dataset.int); });
    try { await INT[which](); } catch (e) { $('#intBody').innerHTML = `<p class="badge bad">${esc(e.message)}</p>`; }
  };

  /* ── carriers ── */
  INT.carriers = async () => {
    const [adapters, accounts, purchases] = await Promise.all([get('/api/v2/carriers/adapters'), get('/api/v2/carrier-accounts'), staff() && W.me.role === 'admin' ? get('/api/v2/label-purchases') : Promise.resolve([])]);
    INT.adapters = adapters;
    $('#intBody').innerHTML = `<p class="muted">接入方式：聚合平台（Sendcloud / EasyPost / Shippo / ShipStation，一个账号覆盖上百家物流商）、直连（DHL Paket、DHL Express、UPS、FedEx、GLS、PostNL），以及「通用 REST」——任何其它物流商按接口文档配置即可接入，无需改代码。渠道设为「实时面单」后，打包称重时自动下单取面单，不再手填运单号。</p>
    <div class="bar">${act('新增物流商账号', () => INT.editAccount({}), 'primary')}</div>
    ${table(accounts, [['code', '代码'], ['name', '名称'], [a => esc((adapters.find(x => x.code === a.adapter) || {}).name || a.adapter), '接口'], ['client_code', '客户（空=仓库账号）'], [a => badge(a.environment === 'production' ? '生产' : '测试', {x: a.environment === 'production' ? 'ok' : 'warn'}), '环境'],
      [a => a.markup_pct ? a.markup_pct + '%' : '', '运费加价'], [a => esc(a.last_test_result || ''), '最近测试'], [a => a.active ? '启用' : badge('停用', {x: 'mute'}), ''],
      [a => act('编辑', () => INT.editAccount(a)) + act('测试连接', async () => { await run(() => post(`/api/v2/carrier-accounts/${a.id}/test`), r => r.ok ? '连接正常' : '失败：' + r.result); INT.page('carriers'); }), '']], {empty: '还没有物流商账号'})}
    ${W.me.role === 'admin' ? '<h3>面单购买记录</h3>' + table(purchases.slice(0, 200), [[p => dt(p.created_at), '时间'], ['order_ref', '订单'], ['reference', '包裹'], [p => badge(p.status, {x: p.status === 'bought' ? 'ok' : p.status === 'voided' ? 'mute' : p.status === 'pending' ? 'warn' : 'bad'}), '状态'], ['tracking_no', '运单'], [p => p.cost_minor ? (p.cost_minor / 100).toFixed(2) + ' ' + p.currency : '', '运费'], ['error', '错误']], {empty: '暂无'}) : ''}`;
  };

  INT.editAccount = (a) => {
    const adapters = INT.adapters;
    const sender = a.sender || {};
    modal(`<h3>${a.id ? '编辑' : '新增'}物流商账号</h3><div class="row" id="caF"><label>账号代码<input name="code" value="${esc(a.code || '')}" ${a.id ? 'readonly' : ''}></label><label>名称<input name="name" value="${esc(a.name || '')}"></label>
    <label>接口<select name="adapter" id="caA">${adapters.map(x => `<option value="${x.code}" ${x.code === a.adapter ? 'selected' : ''}>${esc(x.name)}</option>`).join('')}</select></label>
    ${staff() ? `<label>客户（空=仓库账号）<input name="client_code" value="${esc(a.client_code || '')}"></label>` : ''}<label>环境<select name="environment"><option value="sandbox">测试 sandbox</option><option value="production" ${a.environment === 'production' ? 'selected' : ''}>生产</option></select></label>
    <label>运费加价 %<input name="markup_pct" type="number" value="${a.markup_pct ?? 0}"></label><label class="chk"><input type="checkbox" name="bill_postage" ${a.bill_postage !== false ? 'checked' : ''}>运费转嫁客户</label><label class="chk"><input type="checkbox" name="active" ${a.active !== false ? 'checked' : ''}>启用</label></div>
    <h3>凭证 <span class="muted">加密保存；编辑时留空表示不修改</span></h3><div class="row" id="caC"></div><h3>设置</h3><div class="row" id="caS"></div>
    <h3>发货地址（面单寄件人）</h3><div class="row" id="caAddr">${['name', 'company', 'street', 'house_no', 'postal_code', 'city', 'country', 'phone', 'email'].map(k => `<label>${k}<input name="${k}" value="${esc(sender[k] ?? (k === 'country' ? 'DE' : ''))}"></label>`).join('')}</div>
    <button class="primary" id="caGo">保存</button>`);
    const sync = () => {
      const ad = adapters.find(x => x.code === $('#caA').value);
      $('#caC').innerHTML = ad.credential_fields.map(f => `<label>${f}<input name="${f}" type="password" autocomplete="off"></label>`).join('') || '<span class="muted">无需凭证</span>';
      $('#caS').innerHTML = ad.setting_fields.map(f => f === 'config' ? `<label style="grid-column:1/-1">config（JSON 模板，见说明）<textarea name="config" rows="10">${esc((a.settings || {}).config || '')}</textarea></label>` : `<label>${f}<input name="${f}" value="${esc((a.settings || {})[f] || '')}"></label>`).join('') || '<span class="muted">无</span>';
    };
    $('#caA').onchange = sync; sync();
    $('#caGo').onclick = async () => {
      const b = form('#caF'); const creds = form('#caC'); Object.keys(creds).forEach(k => { if (!creds[k]) delete creds[k]; });
      b.credentials = creds; b.settings = form('#caS'); b.sender = form('#caAddr');
      if (await run(() => put('/api/v2/carrier-accounts', b), '已保存')) { dlg.close(); INT.page('carriers'); }
    };
  };

  /* ── open API / webhooks ── */
  INT.api = async () => {
    const [keys, hooks, events] = await Promise.all([get('/api/v2/api-keys'), get('/api/v2/webhooks'), get('/api/v2/webhooks/events')]);
    INT.events = events;
    $('#intBody').innerHTML = `<p class="muted">ERP（领星、易仓、马帮、积加、通途、店小秘等）或客户自建系统通过开放 API 推送商品、入库预报、订单，查询库存、轨迹；仓库通过 Webhook 实时推送状态（出库、运单号、到货差异、异常）。接口文档：<a href="/docs#/open%20api%20(ERP%20%2F%20client%20systems)" target="_blank">/docs</a>，请求头 <code>X-Api-Key</code>。</p>
    <div class="bar">${act('生成 API Key', INT.newKey, 'primary')}${act('添加 Webhook', INT.newHook)}${W.me.role === 'admin' ? act('立即推送待发送', async () => { await run(() => post('/api/v2/webhooks/deliver'), r => `已发送 ${r.sent}，失败 ${r.failed}`); INT.page('api'); }) : ''}</div>
    <h3>API Key</h3>${table(keys, [['client_code', '客户'], ['name', '用途'], [k => `<code>${esc(k.prefix)}…</code>`, 'Key'], [k => dt(k.last_used_at), '最近使用'], [k => k.active ? badge('有效', {x: 'ok'}) : badge('已吊销', {x: 'mute'}), ''],
      [k => k.active ? act('吊销', async () => { if (confirm('吊销后使用该 Key 的系统立即无法访问，继续？') && await run(() => post(`/api/v2/api-keys/${k.id}/revoke`), '已吊销')) INT.page('api'); }, 'danger') : '', '']], {empty: '还没有 API Key'})}
    <h3>Webhook</h3>${table(hooks, [['client_code', '客户'], ['url', '地址'], ['events', '事件'], [h => h.consecutive_failures ? badge('连续失败 ' + h.consecutive_failures, {x: 'bad'}) : (h.active ? badge('正常', {x: 'ok'}) : badge('停用', {x: 'mute'})), '状态'],
      [h => h.deliveries.slice(0, 5).map(d => `${esc(d.event)} ${badge(d.status, {x: d.status === 'sent' ? 'ok' : d.status === 'failed' ? 'bad' : 'warn'})}`).join('<br>'), '最近推送'],
      [h => h.active ? act('发送测试', async () => { await run(() => post(`/api/v2/webhooks/${h.id}/test`), r => `已发送 ${r.sent}`); INT.page('api'); }) + act('停用', async () => { if (await run(() => post(`/api/v2/webhooks/${h.id}/disable`), '已停用')) INT.page('api'); }, 'danger') : '', '']], {empty: '还没有 Webhook'})}`;
  };
  INT.newKey = () => {
    modal(`<h3>生成 API Key</h3><div class="row" id="nkF"><label>用途（如：领星 ERP）<input name="name"></label>${staff() ? '<label>客户代码<input name="client_code"></label>' : ''}</div><button class="primary" id="nkGo">生成</button><div id="nkOut"></div>`);
    $('#nkGo').onclick = async () => { const r = await run(() => post('/api/v2/api-keys', form('#nkF'))); if (r) $('#nkOut').innerHTML = `<p class="badge warn">只显示这一次，请立即复制到 ERP：</p><pre class="mono" style="white-space:pre-wrap;user-select:all">${esc(r.api_key)}</pre>`; };
  };
  INT.newHook = () => {
    modal(`<h3>添加 Webhook</h3><div class="row" id="nhF"><label style="grid-column:1/-1">接收地址（https）<input name="url" placeholder="https://erp.example.com/segen/webhook"></label>${staff() ? '<label>客户代码<input name="client_code"></label>' : ''}</div>
    <div class="row">${INT.events.map(e => `<label class="chk"><input type="checkbox" class="nhE" value="${e.event}" checked>${esc(e.description)} <span class="muted">${e.event}</span></label>`).join('')}</div><button class="primary" id="nhGo">添加</button><div id="nhOut"></div>`);
    $('#nhGo').onclick = async () => {
      const b = form('#nhF'); b.events = $$('.nhE').filter(x => x.checked).map(x => x.value);
      if (b.events.length === INT.events.length) b.events = ['*'];
      const r = await run(() => post('/api/v2/webhooks', b)); if (r) $('#nhOut').innerHTML = `<p class="badge warn">签名密钥只显示一次：</p><pre class="mono" style="user-select:all">${esc(r.secret)}</pre><p class="muted">${esc(r.note)}</p>`;
    };
  };

  /* ── shops ── */
  INT.shops = async () => {
    const [plats, conns] = await Promise.all([get('/api/v2/platforms'), get('/api/v2/platform-connections')]);
    INT.plats = plats;
    $('#intBody').innerHTML = `<p class="muted">授权店铺后，系统每 15 分钟自动拉取待发货订单（按平台订单号去重），出库交接后自动回传运单号。平台 SKU 必须与商品资料的 SKU 一致，否则该订单停在异常中心等待处理。</p>
    <div class="bar">${plats.map(p => act('连接 ' + p.name, () => INT.connect(p))).join('')}</div>
    ${table(conns, [['platform', '平台'], ['shop_name', '店铺'], ['client_code', '客户'], [c => badge(c.status, {x: c.status === 'active' ? 'ok' : c.status === 'error' ? 'bad' : 'warn'}), '状态'], [c => dt(c.last_sync_at), '最近同步'],
      [c => (c.push_pending ? `待回传 ${c.push_pending}` : '') + (c.push_failed ? ' ' + badge(`回传失败 ${c.push_failed}`, {x: 'bad'}) : ''), '运单回传'], [c => esc(c.last_error || ''), '错误'],
      [c => (c.status === 'pending' ? act('去授权', async () => { const r = await run(() => post(`/api/v2/platform-connections/${c.id}/authorize`)); if (r) location.href = r.url; }, 'primary') : '')
        + (['active', 'error'].includes(c.status) ? act('立即同步', async () => { await run(() => post(`/api/v2/platform-connections/${c.id}/sync`), r => r.error ? '同步失败：' + r.error : `拉取 ${r.fetched}，新建 ${r.created}，重复 ${r.duplicates}，失败 ${r.failed}`); INT.page('shops'); }) : '')
        + act('设置', () => INT.connSettings(c)) + (c.status !== 'disabled' ? act('停用', async () => { if (await run(() => post(`/api/v2/platform-connections/${c.id}/disable`), '已停用')) INT.page('shops'); }, 'danger') : ''), '']], {empty: '还没有连接店铺'})}`;
  };
  INT.connect = (p) => {
    const hint = p.oauth ? '保存后点「去授权」跳转到平台登录确认；应用凭证可留空（使用仓库统一的开发者应用）。' : '填写平台后台生成的 API 凭证，保存时会测试连接。';
    modal(`<h3>连接 ${esc(p.name)}</h3><p class="muted">${hint}</p><div class="row" id="pcF"><label>店铺名称<input name="shop_name"></label>${staff() ? '<label>客户代码<input name="client_code"></label>' : ''}</div>
    <h3>凭证</h3><div class="row" id="pcC">${p.credential_fields.map(f => `<label>${f}<input name="${f}" type="password" autocomplete="off"></label>`).join('')}</div>
    <h3>设置</h3><div class="row" id="pcS">${[...p.setting_fields, 'default_channel', 'sync_minutes'].map(f => `<label>${f}<input name="${f}" ${f === 'sync_minutes' ? 'value="15"' : ''}></label>`).join('')}</div><button class="primary" id="pcGo">保存</button>`);
    $('#pcGo').onclick = async () => {
      const b = form('#pcF'); b.platform = p.code; b.credentials = form('#pcC'); Object.keys(b.credentials).forEach(k => { if (!b.credentials[k]) delete b.credentials[k]; });
      b.settings = form('#pcS'); Object.keys(b.settings).forEach(k => { if (!b.settings[k]) delete b.settings[k]; });
      if (await run(() => post('/api/v2/platform-connections', b), p.oauth ? '已保存，请点「去授权」' : '已连接')) { dlg.close(); INT.page('shops'); }
    };
  };
  INT.connSettings = (c) => {
    const p = INT.plats.find(x => x.code === c.platform);
    modal(`<h3>${esc(c.shop_name)} 设置</h3><div class="row" id="csS">${[...p.setting_fields, 'default_channel', 'sync_minutes'].map(f => `<label>${f}<input name="${f}" value="${esc((c.settings || {})[f] ?? '')}"></label>`).join('')}</div><button class="primary" id="csGo">保存</button>`);
    $('#csGo').onclick = async () => { const s = form('#csS'); Object.keys(s).forEach(k => { if (s[k] === '') delete s[k]; }); if (await run(() => put(`/api/v2/platform-connections/${c.id}`, {settings: s}), '已保存')) { dlg.close(); INT.page('shops'); } };
  };

  window.INT = INT;
})();
