/* Shared helpers for the console, PDA and client portal (/api/v2). No build step, no dependencies. */
(function () {
  const W = {};
  const tokenKey = 'segen_wms_session';
  W.token = sessionStorage.getItem(tokenKey) || '';
  W.me = null;
  W.$ = (s, r) => (r || document).querySelector(s);
  W.$$ = (s, r) => Array.from((r || document).querySelectorAll(s));
  W.esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  W.uid = () => (crypto.randomUUID ? crypto.randomUUID() : Date.now().toString(36) + Math.random().toString(36).slice(2));
  W.money = (minor, cur) => ((Number(minor || 0) / 100).toLocaleString('de-DE', {minimumFractionDigits: 2, maximumFractionDigits: 2}) + ' ' + (cur || 'EUR'));
  W.sum = o => Object.values(o || {}).reduce((s, n) => s + Number(n || 0), 0);
  W.dt = v => v ? new Date(v).toLocaleString('zh-CN', {hour12: false}) : '';

  W.api = async function (path, opt) {
    opt = opt || {};
    const headers = Object.assign({'Content-Type': 'application/json'}, W.token ? {Authorization: 'Bearer ' + W.token} : {}, opt.headers || {});
    const body = opt.body !== undefined && typeof opt.body !== 'string' ? JSON.stringify(opt.body) : opt.body;
    const res = await fetch(path, Object.assign({}, opt, {headers, body}));
    if (res.status === 401 && W.token) {
      let detail = '';
      try { const d = await res.json(); detail = d && typeof d.detail === 'string' ? d.detail : ''; } catch (e) { /* no body */ }
      W.sessionLost(detail);
      const ended = W.fromHrMarker();
      throw new Error(ended ? W.hrEndedText(ended) : /[一-鿿]/.test(detail) ? detail : '登录已过期，请重新登录');
    }
    const type = res.headers.get('content-type') || '';
    const data = type.includes('json') ? await res.json() : await res.text();
    if (!res.ok) {
      let msg = data && data.detail !== undefined ? data.detail : data;
      if (Array.isArray(msg)) msg = msg.map(x => (x.loc ? x.loc.slice(1).join('.') + ': ' : '') + x.msg).join('；');
      throw new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
    }
    return data;
  };
  W.get = p => W.api(p);
  W.post = (p, b) => W.api(p, {method: 'POST', body: b === undefined ? {} : b});
  W.put = (p, b) => W.api(p, {method: 'PUT', body: b});

  let audio;
  W.beep = function (ok) {
    try {
      audio = audio || new (window.AudioContext || window.webkitAudioContext)();
      const o = audio.createOscillator(), g = audio.createGain();
      o.frequency.value = ok ? 1320 : 220; o.type = ok ? 'sine' : 'square';
      g.gain.value = .15; o.connect(g); g.connect(audio.destination); o.start();
      o.stop(audio.currentTime + (ok ? .09 : .45));
    } catch (e) { /* audio unavailable */ }
    if (!ok && navigator.vibrate) navigator.vibrate([180, 80, 180]);
  };
  W.toast = function (msg, ok) {
    let el = W.$('#toast');
    if (!el) { el = document.createElement('div'); el.id = 'toast'; document.body.appendChild(el); }
    el.className = ok === false ? 'toast bad' : 'toast good';
    el.textContent = msg; el.style.display = 'block';
    clearTimeout(W._t); W._t = setTimeout(() => { el.style.display = 'none'; }, ok === false ? 6000 : 2600);
  };
  /* Run an action, report success / failure with sound. Returns the result or undefined on failure. */
  W.run = async function (fn, okMsg) {
    try { const r = await fn(); if (okMsg) W.toast(typeof okMsg === 'function' ? okMsg(r) : okMsg, true); W.beep(true); return r; }
    catch (e) { W.toast(e.message || String(e), false); W.beep(false); return undefined; }
  };

  W.table = function (rows, cols, opts) {
    opts = opts || {};
    if (!rows || !rows.length) return '<div class="empty">' + (opts.empty || '暂无数据') + '</div>';
    const head = cols.map(c => '<th>' + W.esc(c[1]) + '</th>').join('');
    const body = rows.map((r, i) => '<tr>' + cols.map(c => {
      const v = typeof c[0] === 'function' ? c[0](r, i) : W.esc(r[c[0]]);
      return '<td>' + (v ?? '') + '</td>';
    }).join('') + '</tr>').join('');
    return '<div class="tbl"><table><thead><tr>' + head + '</tr></thead><tbody>' + body + '</tbody></table></div>';
  };
  W.badge = (v, map) => '<span class="badge ' + W.esc((map && map[v]) || '') + '">' + W.esc(v) + '</span>';
  W.form = sel => {
    const out = {};
    W.$$('[name]', W.$(sel)).forEach(el => {
      if (el.type === 'checkbox') out[el.name] = el.checked;
      else if (el.type === 'number') { if (el.value !== '') out[el.name] = Number(el.value); }
      else out[el.name] = el.value.trim();
    });
    return out;
  };
  W.csv = function (text) {
    const rows = []; let row = [], cell = '', q = false;
    for (let i = 0; i < text.length; i++) {
      const c = text[i];
      if (q) { if (c === '"' && text[i + 1] === '"') { cell += '"'; i++; } else if (c === '"') q = false; else cell += c; }
      else if (c === '"') q = true;
      else if (c === ',' || c === ';') { row.push(cell); cell = ''; }
      else if (c === '\n') { row.push(cell); rows.push(row); row = []; cell = ''; }
      else if (c !== '\r') cell += c;
    }
    if (cell || row.length) { row.push(cell); rows.push(row); }
    const head = (rows.shift() || []).map(h => h.trim());
    return rows.filter(r => r.some(x => x.trim())).map(r => Object.fromEntries(head.map((h, i) => [h, (r[i] || '').trim()])));
  };
  W.download = async function (path, name) {
    const res = await fetch(path, {headers: {Authorization: 'Bearer ' + W.token}});
    if (!res.ok) throw new Error('下载失败 ' + res.status);
    const url = URL.createObjectURL(await res.blob());
    const a = document.createElement('a'); a.href = url; a.download = name; a.click(); URL.revokeObjectURL(url);
  };

  /* Label output: HTML opens a print window (any printer with an OS driver); ZPL is sent to a local
     Zebra Browser Print if it is running, otherwise every printer language downloads as a .prn file
     for the printer's own utility / raw port. */
  W.printLabels = async function (path, opt) {
    opt = opt || {};
    const res = await fetch(path, {method: opt.method || 'GET', headers: Object.assign({Authorization: 'Bearer ' + W.token},
      opt.body ? {'Content-Type': 'application/json'} : {}), body: opt.body ? JSON.stringify(opt.body) : undefined});
    if (!res.ok) { let m = res.status; try { const d = await res.json(); m = d.detail || m; } catch (e) { /* not json */ } throw new Error(typeof m === 'string' ? m : JSON.stringify(m)); }
    const type = res.headers.get('content-type') || '';
    if (/application\/pdf|image\//.test(type)) {  // carrier labels: open for printing with the OS driver
      W.openUrl(URL.createObjectURL(await res.blob()), '打印面单');
      return 'html';
    }
    const text = await res.text();
    if (type.includes('text/html')) {
      W.openUrl(URL.createObjectURL(new Blob([text], {type: 'text/html'})), '打印标签');
      return 'html';
    }
    if (text.startsWith('^XA')) {
      try {
        const ctl = new AbortController(); setTimeout(() => ctl.abort(), 1500);
        const dev = await (await fetch('http://localhost:9100/default?type=printer', {signal: ctl.signal})).json();
        await fetch('http://localhost:9100/write', {method: 'POST', body: JSON.stringify({device: dev, data: text})});
        return 'browserprint';
      } catch (e) { /* Browser Print not running: fall back to file */ }
    }
    const url = URL.createObjectURL(new Blob([text], {type: 'application/octet-stream'}));
    const a = document.createElement('a'); a.href = url; a.download = (opt.name || 'labels') + '.prn'; a.click();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
    return 'file';
  };

  /* Camera / file → compressed JPEG data URL. Must be called straight from a tap (browsers block the
     camera otherwise). Resolves null when the picker is closed without a photo. */
  /* Overlays go into an open <dialog> when there is one: a modal dialog sits in the browser's top
     layer and would otherwise cover them. */
  W.overlayHost = () => document.querySelector('dialog[open]') || document.body;

  W.pickFile = function (accept) {
    return new Promise(resolve => {
      const input = document.createElement('input');
      input.type = 'file'; input.accept = accept; input.capture = 'environment';
      input.addEventListener('cancel', () => resolve(null));
      input.onchange = () => resolve(input.files[0] || null);
      input.click();
    });
  };

  /* A recorded video, uploaded in 4 MB pieces (a weak signal only repeats one piece); onProgress(0..1). */
  W.uploadVideo = async function (kind, file, onProgress) {
    const v = await W.post('/api/v2/videos', {kind, size_bytes: file.size, content_type: file.type || 'video/mp4'});
    const n = Math.ceil(file.size / v.chunk_bytes);
    for (let i = 0; i < n; i++) {
      const piece = file.slice(i * v.chunk_bytes, (i + 1) * v.chunk_bytes);
      for (let attempt = 1; ; attempt++) {
        const r = await fetch(`/api/v2/videos/${v.id}/chunks/${i}`, {method: 'PUT', body: piece,
          headers: {Authorization: 'Bearer ' + W.token, 'Content-Type': 'application/octet-stream'}}).catch(() => null);
        if (r && r.ok) break;
        if (attempt >= 4) throw new Error('网络不稳，视频上传中断，请点重录或稍后重试');
        await new Promise(ok => setTimeout(ok, 1500 * attempt));
      }
      if (onProgress) onProgress((i + 1) / n);
    }
    await W.post(`/api/v2/videos/${v.id}/finish`, {});
    return v.id;
  };

  W.pickImage = function () {
    return new Promise((resolve, reject) => {
      const input = document.createElement('input');
      input.type = 'file'; input.accept = 'image/*'; input.capture = 'environment';
      input.addEventListener('cancel', () => resolve(null));
      input.onchange = () => {
        const file = input.files[0]; if (!file) return resolve(null);
        const img = new Image();
        img.onload = () => {
          const scale = Math.min(1, 1600 / Math.max(img.width, img.height));
          const c = document.createElement('canvas'); c.width = Math.round(img.width * scale); c.height = Math.round(img.height * scale);
          c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
          URL.revokeObjectURL(img.src);
          resolve(c.toDataURL('image/jpeg', 0.72));
        };
        img.onerror = () => reject(new Error('无法读取这张图片，请重拍'));
        img.src = URL.createObjectURL(file);
      };
      input.click();
    });
  };

  /* One photo, with feedback: 上传中… then ✓. Resolves with the photo id (null if cancelled). */
  W.takePhoto = async function (kind) {
    const dataUrl = await W.pickImage();
    if (!dataUrl) return null;
    W.toast('照片上传中…', true);
    const r = await W.post('/api/v2/photos', {kind, data_url: dataUrl});
    W.toast('照片已上传 ✓', true);
    return r.id;
  };

  /* 拍照清单: every required photo has its own button (a fresh tap each time, so the camera always
     opens), shows 待拍 / 上传中 / ✓ with a thumbnail, and can be retaken. Optional fields (e.g. seal)
     sit on the same sheet. Resolves {ids, values} when confirmed, null when cancelled.
     kinds: [[kind, label], …]; fields: [{name, label, type: 'text' | 'check', value}] */
  W.photoSheet = function (title, kinds, fields = []) {
    kinds = kinds.map(k => (Array.isArray(k) ? k : [k.kind, k.label, {video: k.video}]));
    return new Promise(resolve => {
      const ids = {}, box = document.createElement('div');
      box.className = 'cam-ov';
      box.innerHTML = `<div class="cam-box ps"><div class="cam-h"><b>${W.esc(title)}</b><button type="button" class="cam-x">✕</button></div>
        ${kinds.map(([k, label, o]) => `<div class="ps-row${o && o.video ? ' video' : ''}" data-k="${W.esc(k)}"><span class="ps-thumb"></span><span class="ps-l"><b>${W.esc(label)}</b><em>${o && o.video ? '待录（从开门到看清货物）' : '待拍'}</em></span><button type="button" class="ps-shot">${o && o.video ? '录像' : '拍照'}</button></div>`).join('')}
        ${fields.map(f => f.type === 'check'
          ? `<label class="ps-f chk"><input type="checkbox" data-f="${W.esc(f.name)}" ${f.value ? 'checked' : ''}> ${W.esc(f.label)}</label>`
          : `<label class="ps-f">${W.esc(f.label)}<input data-f="${W.esc(f.name)}" value="${W.esc(f.value || '')}"></label>`).join('')}
        <button type="button" class="primary big ps-ok" disabled>确认</button></div>`;
      W.overlayHost().appendChild(box);
      const ok = box.querySelector('.ps-ok');
      const done = v => { box.remove(); resolve(v); };
      const refresh = () => {
        const left = kinds.filter(([k]) => !ids[k]).length;
        ok.disabled = left > 0;
        ok.textContent = left ? `还差 ${left} 项` : '确认';
      };
      box.querySelector('.cam-x').onclick = () => done(null);
      box.querySelectorAll('.ps-row').forEach(row => {
        const k = row.dataset.k, state = row.querySelector('em'), btn = row.querySelector('.ps-shot');
        if (row.classList.contains('video')) {
          btn.onclick = async () => {
            const file = await W.pickFile('video/*');
            if (!file) return;
            const thumb = row.querySelector('.ps-thumb');
            thumb.innerHTML = `<video src="${URL.createObjectURL(file)}" muted playsinline preload="metadata"></video>`;
            row.className = 'ps-row video busy'; btn.disabled = true; delete ids[k]; refresh();
            const mb = (file.size / 1e6).toFixed(0);
            try {
              ids[k] = await W.uploadVideo(k, file, p => { state.textContent = `上传中 ${Math.round(p * 100)}% · ${mb} MB`; });
              row.className = 'ps-row video ok'; state.textContent = `✓ 已上传 · ${mb} MB`; btn.textContent = '重录';
            } catch (e) {
              row.className = 'ps-row video bad'; state.textContent = '上传失败：' + e.message; btn.textContent = '重录';
            }
            btn.disabled = false; refresh();
          };
          return;
        }
        btn.onclick = async () => {
          let dataUrl;
          try { dataUrl = await W.pickImage(); } catch (e) { state.textContent = e.message; row.className = 'ps-row bad'; return; }
          if (!dataUrl) return;  // closed without a photo: nothing changes
          row.querySelector('.ps-thumb').style.backgroundImage = `url(${dataUrl})`;
          row.className = 'ps-row busy'; state.textContent = '上传中…'; btn.disabled = true; delete ids[k]; refresh();
          try {
            ids[k] = (await W.post('/api/v2/photos', {kind: k, data_url: dataUrl})).id;
            row.className = 'ps-row ok'; state.textContent = '✓ 已上传'; btn.textContent = '重拍';
          } catch (e) {
            row.className = 'ps-row bad'; state.textContent = '上传失败：' + e.message; btn.textContent = '重拍';
          }
          btn.disabled = false; refresh();
        };
      });
      ok.onclick = () => {
        const values = {};
        box.querySelectorAll('[data-f]').forEach(i => { values[i.dataset.f] = i.type === 'checkbox' ? i.checked : i.value.trim(); });
        done({ids: kinds.map(([k]) => ids[k]), values});
      };
      refresh();
    });
  };

  /* Opens a page / file in a new tab. After a wait (download, server call) browsers block pop-ups:
     then a button appears that opens it with the next tap instead of failing silently. */
  W.openUrl = function (url, label) {
    const w = window.open(url, '_blank');
    if (w) return true;
    const box = document.createElement('div');
    box.className = 'cam-ov';
    box.innerHTML = `<div class="cam-box"><div class="cam-h"><b>${W.esc(label || '打开')}</b><button type="button" class="cam-x">✕</button></div>
      <p class="cam-st">已准备好，点下面的按钮打开。</p><a class="primary big" href="${url}" target="_blank" rel="noopener" style="display:block;text-align:center;padding:12px;text-decoration:none">打开</a></div>`;
    box.querySelector('.cam-x').onclick = () => box.remove();
    box.querySelector('a').onclick = () => setTimeout(() => box.remove(), 300);
    W.overlayHost().appendChild(box);
    return false;
  };

  /* Photo thumbnails need the auth header, so they are fetched as blobs. */
  W.loadPhotos = function (root) {
    W.$$('img[data-photo]', root).forEach(async img => {
      try { const r = await fetch('/api/v2/photos/' + img.dataset.photo, {headers: {Authorization: 'Bearer ' + W.token}}); if (r.ok) img.src = URL.createObjectURL(await r.blob()); } catch (e) { /* ignore */ }
    });
  };
  W.PHOTO_LABELS = {door_closed: '闭门照（柜号）', doors_open: '双开门照', seal: '铅封照', gate_in: '收柜照', empty: '空柜照', plate: '车牌照',
    dock: '垛口照', full: '柜满照', unplanned: '来货照片', damage: '破损照', unload_video: '开柜视频'};
  W.playVideo = async function (id) {
    const r = await W.get(`/api/v2/media/${id}/link`);
    const box = document.createElement('div');
    box.className = 'cam-ov';
    box.innerHTML = `<div class="cam-box"><div class="cam-h"><b>开柜全过程视频</b><button type="button" class="cam-x">✕</button></div>
      <video src="${r.url}" controls playsinline autoplay style="width:100%;max-height:70vh;background:#111"></video></div>`;
    box.querySelector('.cam-x').onclick = () => box.remove();
    W.overlayHost().appendChild(box);
  };
  W.photoStrip = (photos) => (photos || []).map(p => p.video
    ? `<a class="ps-vid" title="${W.esc(W.PHOTO_LABELS[p.kind] || p.kind)}" onclick="W.playVideo('${W.esc(p.id)}').catch(e => W.toast(e.message, false))">▶<small>${W.esc(W.PHOTO_LABELS[p.kind] || p.kind)}</small></a>`
    : `<a title="${W.esc(W.PHOTO_LABELS[p.kind] || p.kind)}"><img data-photo="${W.esc(p.id)}" alt="${W.esc(p.kind)}" style="width:96px;height:72px;object-fit:cover;border-radius:6px;margin:0 6px 6px 0;background:#eee;cursor:zoom-in" onclick="window.open(this.src)"></a>`).join('');

  /* Where a session came from. The password form below notes the token it got (pwKey: its last 24 characters); any other
     session in this tab was written by HR's single sign-on page (/sso), so a roster account — which has no password here —
     is always an HR session. When such a session gets a 401 (the roster switched the account off: placement ended or the
     home warehouse changed; HR revoked it; the session was ended), the next screen is not the password form, which would
     not help, but 「你今天不在这个仓的 HR 名单里…」 with a link back to HR (endedKey, kept until a new session arrives). */
  const pwKey = 'segen_wms_pw', endedKey = 'segen_wms_hr_ended';
  const tail = t => String(t || '').slice(-24);
  W.fromHr = () => !!W.token && sessionStorage.getItem(pwKey) !== tail(W.token);
  W.fromHrMarker = () => { try { const m = JSON.parse(sessionStorage.getItem(endedKey) || 'null'); return m && m.hr ? m : null; } catch (e) { return null; } };
  W.HR_ENDED = '你今天不在这个仓的 HR 名单里（驻场结束或改了家仓）：请从 HR「我的作业」进入，或找驻仓经理';
  W.HR_ENDED_ADMIN = '你从 HR 进来的登录已失效（任命变了或账号被收回）：请从 HR「仓库作业」重新进入，或找驻仓经理';
  W.HR_ENDED_CLIENT = '你从 HR 进来的登录已失效：请从 HR 重新进入';
  W.hrEndedText = m => (m && m.role === 'admin' ? W.HR_ENDED_ADMIN : m && m.role === 'client' ? W.HR_ENDED_CLIENT : W.HR_ENDED);
  /* The HR page to go back to: 我的作业 for a worker (PDA), 仓库作业 for an admin, HR's sign-in for a client. Built from
     the HR address this warehouse gives on its login page (/api/v1/instance?slug=…); '' when it gives none. */
  W.hrBackUrl = (d, role) => {
    const login = W.safeUrl(d && d.hr_login_url), ticket = W.safeUrl(d && d.hr_ticket_url);
    const base = /\/login\?entry=wms$/.test(login) ? login.replace(/\/login\?entry=wms$/, '')
      : /\/tickets\?from=wms$/.test(ticket) ? ticket.replace(/\/tickets\?from=wms$/, '') : '';
    if (role === 'client') return login || (base ? base + '/login' : '');
    return base ? base + (role === 'admin' ? '/warehouse-ops' : '/my-jobs') : login;
  };
  W.HR_BACK_LABEL = {worker: '回到 HR「我的作业」 →', admin: '回到 HR「仓库作业」 →', client: '回到 HR 登录 →'};
  /* The screen after an HR session ended (instead of the password form). 「我有本仓的 WMS 账号和密码」 still opens the
     form for someone with a local password account (a WMS admin); it resolves like W.boot. */
  W.hrEnded = function (root, allowedRoles, title, m) {
    const role = W.HR_BACK_LABEL[m.role] ? m.role : 'worker';
    const said = /[一-鿿]/.test(m.detail || '') && m.detail !== W.hrEndedText(m) ? m.detail : '';  // the WMS's own Chinese reason
    root.innerHTML = '<div class="login card hr-ended"><h2>' + W.esc(title) + '</h2>' +
      '<p id="lhrMsg"><b>' + W.esc(W.hrEndedText(m)) + '</b></p>' + (said ? '<p class="muted">WMS：' + W.esc(said) + '</p>' : '') +
      '<a id="lhrBack" class="sso" hidden>' + W.esc(W.HR_BACK_LABEL[role]) + '</a><p class="muted" id="lm"></p>' +
      '<p style="margin-top:14px"><button id="lpw" class="sm">我有本仓的 WMS 账号和密码</button></p></div>';
    fetch(W.instanceUrl(m.slug)).then(r => r.json()).then(d => {
      if (d.inactive) { W.$('#lm').textContent = '这个仓的 WMS 已停用：请联系 HR 或仓库主管'; return; }
      const url = W.hrBackUrl(d, role), a = W.$('#lhrBack');
      if (url) { a.href = url; a.hidden = false; } else W.$('#lm').textContent = '这个仓没有登记 HR 的地址：请直接打开 HR，进「我的作业」';
    }).catch(() => {});
    return new Promise(resolve => {
      W.$('#lpw').onclick = () => { sessionStorage.removeItem(endedKey); resolve(W.boot(root, allowedRoles, title)); };
    });
  };
  /* ctxKey: the warehouse and role of the last session that worked in this tab, so a session that is already dead when a
     page opens (the next morning, say) still knows which warehouse's HR link to offer. Code and role only, no name. */
  const ctxKey = 'segen_wms_ctx';
  const lastCtx = () => { try { return JSON.parse(sessionStorage.getItem(ctxKey) || 'null') || {}; } catch (e) { return {}; } };
  W.sessionLost = function (detail) {
    const ctx = lastCtx();
    if (W.fromHr() || (W.me && /^hr:/.test(W.me.username || ''))) {
      const slug = (W.me && W.me.tenant_slug) || ctx.slug || W.loginSlug();
      sessionStorage.setItem(endedKey, JSON.stringify({hr: true, slug, role: (W.me && W.me.role) || ctx.role || 'worker', detail: String(detail || '').slice(0, 200)}));
    }
    W.token = ''; sessionStorage.removeItem(tokenKey); sessionStorage.removeItem(pwKey); location.reload();
  };
  W.logout = function () {
    W.token = ''; [tokenKey, pwKey, endedKey, ctxKey].forEach(k => sessionStorage.removeItem(k)); location.reload();
  };
  /* The warehouse named in the address: HR's 开通 hands out /console?slug=<warehouse> (also /pda, /oms). '' when there is
     none or it is not a warehouse code (letters, digits, . _ -; 2–80), so nothing else reaches the page or the query. */
  W.loginSlug = function (search) {
    let v = '';
    try { v = new URLSearchParams(search === undefined ? location.search : search).get('slug') || ''; } catch (e) { v = ''; }
    v = v.trim().toLowerCase();
    return /^[\p{L}\p{N}._-]{2,80}$/u.test(v) ? v : '';
  };
  /* GET /api/v1/instance for one warehouse: a shared deployment answers HR links only for the warehouse it is asked about. */
  W.instanceUrl = slug => '/api/v1/instance' + (slug ? '?slug=' + encodeURIComponent(slug) : '');
  W.safeUrl = u => (/^https?:\/\/[^\s]+$/i.test(String(u || '')) ? String(u) : '');  // only http(s) links go on a page
  /* Render a login box into `root` unless already signed in; resolves with /api/v1/me.
     仓库代码: the address's ?slug= (read-only) or the deployment's pinned warehouse; 「用集团账号登录」 and 「反馈 / 工单 → HR」
     come from /api/v1/instance?slug=<that warehouse>, asked again when a code is typed by hand. */
  W.boot = async function (root, allowedRoles, title) {
    if (W.token) {
      try { W.me = await W.get('/api/v1/me'); } catch (e) { W.token = ''; sessionStorage.removeItem(tokenKey); }
    }
    if (W.me && allowedRoles.includes(W.me.role)) {
      sessionStorage.removeItem(endedKey);  // a working session (HR's sign-on again, or the password form): the old notice goes
      sessionStorage.setItem(ctxKey, JSON.stringify({slug: W.me.tenant_slug || '', role: W.me.role}));
      return W.me;
    }
    const ended = !W.token && !W.me && W.fromHrMarker();
    if (ended) return W.hrEnded(root, allowedRoles, title, ended);
    if (W.me) { root.innerHTML = '<div class="login card"><h2>' + W.esc(title) + '</h2><p>当前账号角色（' + W.esc(W.me.role) + '）无权使用本端。</p><button id="lo">切换账号</button></div>'; W.$('#lo').onclick = W.logout; return new Promise(() => {}); }
    root.innerHTML = '<div class="login card"><h2>' + W.esc(title) + '</h2>' +
      '<label>仓库代码<input id="lt" autocomplete="organization"></label><label>用户名<input id="lu" autocomplete="username"></label>' +
      '<label>密码<input id="lp" type="password" autocomplete="current-password"></label><button id="lb" class="primary">登录</button>' +
      '<a id="lhr" class="sso" hidden>用集团账号登录 →</a><p class="muted" id="lm"></p></div>';
    const given = W.loginSlug();
    if (given) { W.$('#lt').value = given; W.$('#lt').readOnly = true; }
    let asked = 0, ticket = null;
    const links = slug => {
      const n = ++asked;  // only the answer for the code shown last counts
      fetch(W.instanceUrl(slug)).then(r => r.json()).then(d => {
        if (n !== asked) return;
        if (d.tenant_slug) { W.$('#lt').value = d.tenant_slug; W.$('#lt').readOnly = true; }  // a one-warehouse deployment
        const login = W.safeUrl(d.hr_login_url), help = W.safeUrl(d.hr_ticket_url), lhr = W.$('#lhr');
        if (login) lhr.href = login; else lhr.removeAttribute('href');
        lhr.hidden = !login;
        if (ticket) { ticket.remove(); ticket = null; }
        if (help) { ticket = document.createElement('a'); ticket.className = 'sso'; ticket.href = help; ticket.target = '_blank'; ticket.rel = 'noopener'; ticket.textContent = '反馈 / 工单 → HR'; lhr.after(ticket); }
        W.$('#lm').textContent = d.inactive ? '这个仓的 WMS 已停用：请联系 HR 或仓库主管' : '';
      }).catch(() => {});
    };
    links(given);
    W.$('#lt').onchange = () => { if (!W.$('#lt').readOnly) links(W.loginSlug('?slug=' + encodeURIComponent(W.$('#lt').value))); };
    return new Promise(resolve => {
      const go = async () => {
        try {
          const d = await W.post('/api/v1/auth/login', {tenant_slug: W.$('#lt').value.trim().toLowerCase(), username: W.$('#lu').value.trim(), password: W.$('#lp').value});
          W.token = d.access_token; sessionStorage.setItem(tokenKey, W.token);
          sessionStorage.setItem(pwKey, tail(W.token));  // a password session: a later 401 shows this form again
          W.me = await W.get('/api/v1/me');
          if (!allowedRoles.includes(W.me.role)) { W.$('#lm').textContent = '该账号角色无权使用本端'; W.token = ''; sessionStorage.removeItem(tokenKey); return; }
          sessionStorage.removeItem(endedKey);
          sessionStorage.setItem(ctxKey, JSON.stringify({slug: W.me.tenant_slug || '', role: W.me.role}));
          resolve(W.me);
        } catch (e) { W.$('#lm').textContent = e.message; W.beep(false); }
      };
      W.$('#lb').onclick = go; W.$('#lp').onkeydown = e => { if (e.key === 'Enter') go(); };
    });
  };
  W.statusMap = {draft: '', submitted: 'info', arrived: 'info', receiving: 'warn', received: 'info', closed: 'ok', cancelled: 'mute',
    pending: '', on_hold: 'bad', ready_to_wave: 'info', picking: 'warn', picked: 'info', packing: 'warn', packed: 'info', shipped: 'ok',
    short_pick: 'bad', open: 'warn', resolved: 'ok', critical: 'bad', high: 'bad', medium: 'warn', low: '', posted: 'ok', voided: 'mute',
    expected: '', inspected: 'info', completed: 'ok', unclaimed: 'bad', intercepted: 'bad', handed_over: 'ok', issued: 'ok', matched: 'ok', recount: 'warn',
    forecast: '', gated_in: 'warn', pending_review: '', awaiting_replenishment: 'warn', released: 'info', created: '', loaded: 'ok', void: 'mute', loading: 'warn', done: 'ok', active: 'warn', in_progress: 'warn', requested: ''};
  /* Flowchart: every step is a node, connected left to right.
     steps = [{label, n?, sub?, state: 'done'|'cur'|'todo'|'bad'|'jam', tag?, v?}]
     done = passed · cur = work waiting here · bad = 断点 (flow stopped) · jam = 堵点 (work piling up).
     A node with `v` is clickable (data-flow-v) so a page can jump to the matching list. */
  W.flow = function (steps, opts = {}) {
    steps = W.markJam(steps, opts.jamAt);
    return '<div class="wflow">' + steps.map((st, i) => {
      const prev = steps[i - 1], tag = st.tag || (st.state === 'bad' ? '断点' : st.state === 'jam' ? '堵点' : '');
      return `${i ? `<div class="wf-link ${prev.state === 'done' ? 'done' : ''} ${st.state === 'bad' ? 'broken' : ''}"><i></i></div>` : ''}
      <div class="wf-node ${st.state || 'todo'}${st.v ? ' click' : ''}" ${st.v ? `data-flow-v="${W.esc(st.v)}"` : ''}>
        <div class="wf-dot">${st.state === 'done' && st.n == null ? '✓' : st.n != null ? W.esc(st.n) : i + 1}</div>
        <div class="wf-l">${W.esc(st.label)}</div>${st.sub ? `<div class="wf-s">${W.esc(st.sub)}</div>` : ''}${tag ? `<div class="wf-tag">${W.esc(tag)}</div>` : ''}</div>`;
    }).join('') + '</div>';
  };
  // 堵点: among nodes with work waiting, the one holding the most (and at least jamAt, default 5) is marked.
  W.markJam = function (steps, jamAt = 5) {
    let max = -1, at = -1;
    steps.forEach((st, i) => { if (st.state === 'cur' && Number(st.n) > max) { max = Number(st.n); at = i; } });
    return steps.map((st, i) => i === at && max >= jamAt ? {...st, state: 'jam'} : st);
  };
  /* Process block — the same block as on every HR process page: title · 怎么做 · ✦ 问助手 · the flow ·
     现在做什么 (the how-to of the step that is up). steps = flow steps plus `help` (plain-language how-to).
     W.guide({title, page, note, steps, jamAt, facts, warnings, go}) → html; call W.guideBind(root, go) after inserting.
     `go(v)` opens the page a node's `v` points at (default: set the location hash). */
  W._guides = {};
  W.guide = function (o) {
    const steps = W.markJam(o.steps || [], o.jamAt);
    const now = steps.find(s => s.state === 'bad') || steps.find(s => s.state === 'jam') || steps.find(s => s.state === 'cur');
    const finished = steps.length > 0 && steps.every(s => s.state === 'done');
    const word = now ? (now.state === 'bad' ? '断点' : now.state === 'jam' ? '堵点' : '现在做') : '';
    const id = 'g' + W.uid().replace(/-/g, '').slice(0, 10);
    W._guides[id] = Object.assign({}, o, {steps});
    return `<div class="card wguide" data-guide="${id}"><div class="bar wg-h"><b class="wg-t">${W.esc(o.title || '流程')}</b>${o.note ? `<span class="muted">${W.esc(o.note)}</span>` : ''}<span class="grow"></span><button class="sm wg-how" type="button">怎么做</button><button class="sm wg-ask" type="button">✦ 问助手</button></div>
      ${W.flow(steps, {jamAt: Infinity})}
      ${now ? `<div class="wg-now ${now.state}"><b>${word}：${W.esc(now.label)}</b>${now.sub ? `<span class="muted">${W.esc(now.sub)}</span>` : ''}${now.v ? `<button class="sm" type="button" data-flow-v="${W.esc(now.v)}">去处理</button>` : ''}${now.help ? `<div class="wg-help">${W.esc(now.help)}</div>` : ''}</div>` : finished ? '<div class="wg-now done">这个流程本期已经走完。</div>' : ''}
      <ol class="wg-steps" hidden>${steps.map(s => `<li class="${s.state || 'todo'}"><b>${W.esc(s.label)}</b>${s.sub ? ` <span class="muted">· ${W.esc(s.sub)}</span>` : ''}${s.help ? `<div class="wg-help">${W.esc(s.help)}</div>` : ''}</li>`).join('')}</ol></div>`;
  };
  W.guideBind = function (root, go) {
    W.$$('.wguide', root).forEach(box => {
      const g = W._guides[box.dataset.guide]; if (!g) return;
      const jump = g.go || go || (v => { location.hash = v; });
      const how = W.$('.wg-how', box), list = W.$('.wg-steps', box);
      how.onclick = () => { list.hidden = !list.hidden; how.textContent = list.hidden ? '怎么做' : '收起说明'; };
      W.$('.wg-ask', box).onclick = () => W.askAssistant(g);
      W.$$('[data-flow-v]', box).forEach(b => b.onclick = e => { e.stopPropagation(); jump(b.dataset.flowV); });
    });
  };
  /* 问助手: fixed skills, never free chat. Answers come from the configured model (系统设置 › 智能体模型) when the
     server has a key, otherwise from the flow's own step texts (规则回答). Only what the page already shows is sent. */
  W.askAssistant = async function (g) {
    let dlg = W.$('#asDlg');
    if (!dlg) { dlg = document.createElement('dialog'); dlg.id = 'asDlg'; document.body.appendChild(dlg); }
    let meta = null; try { meta = await W.get('/api/v2/assistant/meta'); } catch (e) { meta = {skills: [], mode: 'rules', reason: e.message}; }
    let skill = 'next_step';
    const NEEDS = {explain: '把页面上的提示原文或数字粘到这里', draft_message: '写消息的目的和事实：给谁、为什么、日期、数量……'};
    const render = () => {
      dlg.innerHTML = `<h3 style="margin:0 0 10px">问助手 · ${W.esc(g.page || g.title || '流程')}</h3>
        <div class="as-chips">${(meta.skills || []).map(s => `<button type="button" class="as-chip${s.key === skill ? ' on' : ''}" data-k="${s.key}" title="${W.esc(s.hint || '')}">${W.esc(s.label)}</button>`).join('')}</div>
        <textarea id="asQ" rows="3" placeholder="${W.esc(NEEDS[skill] || '可以不填：直接点「提问」，助手按流程图的当前位置回答。也可以补充你的情况。')}"></textarea>
        <p class="muted" style="margin:6px 0">${meta.mode && meta.mode !== 'rules' ? `模型模式（${W.esc(meta.provider_label || 'AI')} · ${W.esc(meta.model || '')}）：只发送这个页面显示的流程状态和你写的文字。` : `规则模式：${W.esc(meta.reason || '')}。答案来自流程图每一步的说明。`}</p>
        <div id="asOut"></div>
        <div class="bar" style="justify-content:flex-end;margin:12px 0 0"><button type="button" id="asCopy" class="sm" hidden>复制答案</button><button type="button" id="asClose" class="sm">关闭</button><button type="button" id="asGo" class="primary sm">提问</button></div>`;
      W.$$('.as-chip', dlg).forEach(b => b.onclick = () => { skill = b.dataset.k; render(); });
      W.$('#asClose', dlg).onclick = () => dlg.close();
      W.$('#asGo', dlg).onclick = async () => {
        const q = W.$('#asQ', dlg).value.trim();
        if (NEEDS[skill] && q.length < 2) return W.toast(NEEDS[skill], false);
        W.$('#asGo', dlg).disabled = true; W.$('#asGo', dlg).textContent = '思考中…';
        try {
          const ctx = {page: g.page || g.title, path: location.pathname + location.hash, steps: g.steps.map(s => ({label: s.label, sub: s.sub, state: s.state, help: s.help})), facts: g.facts || {}, warnings: g.warnings || []};
          const r = await W.post('/api/v2/assistant/ask', {skill, page: g.page || g.title || '', question: q, context: ctx});
          W.$('#asOut', dlg).innerHTML = `<div class="bar" style="margin:8px 0 4px"><span class="badge ${r.source !== 'rules' ? 'ok' : ''}">${r.source !== 'rules' ? '模型 · ' + W.esc(r.model || '') : '规则回答'}</span>${r.note ? `<span class="muted">${W.esc(r.note)}</span>` : ''}</div><div class="as-answer">${W.esc(r.answer)}</div><p class="muted" style="margin:6px 0 0">${W.esc(r.disclaimer || '')}</p>`;
          const c = W.$('#asCopy', dlg); c.hidden = false; c.onclick = () => { try { navigator.clipboard.writeText(r.answer); W.toast('已复制', true); } catch (e) { /* clipboard blocked */ } };
        } catch (e) { W.$('#asOut', dlg).innerHTML = `<p class="badge bad">${W.esc(e.message)}</p>`; }
        W.$('#asGo', dlg).disabled = false; W.$('#asGo', dlg).textContent = '提问';
      };
    };
    render();
    if (!dlg.open) dlg.showModal();
  };
  /* ── Run-time UI translation (same approach as the HR side): Chinese is the source language; the dictionary for the
     chosen language comes from /api/v2/i18n/{lang}; Chinese text nodes and placeholder/title attributes are replaced
     and everything rendered later is translated through a MutationObserver. Untranslated Chinese is reported back. ── */
  const I18N = {lang: localStorage.getItem('segen_lang') || 'zh', dict: null, original: new WeakMap(), applied: new WeakMap(),
    attrs: new Map(), reported: new Set(), pending: [], timer: null, observer: null};
  const CJK = /[一-鿿]/, NUM = /\d[\d.,:/-]*/g, ATTRS = ['placeholder', 'title', 'aria-label'];
  const SKIP_TAGS = new Set(['SCRIPT', 'STYLE', 'TEXTAREA', 'CODE', 'PRE', 'NOSCRIPT']), SKIP_SEL = '.as-answer, [data-no-i18n], [contenteditable]';
  W.LANGS = [['zh', '中文'], ['en', 'English'], ['de', 'Deutsch'], ['ar', 'العربية'], ['pl', 'Polski'], ['tr', 'Türkçe']];
  const skip = el => !el || SKIP_TAGS.has(el.tagName) || (typeof el.closest === 'function' && el.closest(SKIP_SEL));
  const templ = t => { let n = 0; const nums = []; return [t.replace(NUM, m => { nums.push(m); return '{' + (n++) + '}'; }), nums]; };
  const report = key => {
    if (I18N.reported.has(key) || I18N.reported.size > 600) return;
    I18N.reported.add(key); I18N.pending.push(key); clearTimeout(I18N.timer);
    I18N.timer = setTimeout(() => { const texts = I18N.pending.splice(0, 200); if (texts.length) W.post('/api/v2/i18n/report', {texts, page: location.pathname + location.hash}).catch(() => {}); }, 2500);
  };
  const lookup = text => {
    const t = text.trim(); if (!t || !CJK.test(t) || !I18N.dict) return null;
    if (I18N.dict[t]) return I18N.dict[t];
    const [key, nums] = templ(t), hit = I18N.dict[key];
    if (hit) return hit.replace(/\{(\d+)\}/g, (_, i) => nums[Number(i)] ?? '');
    if (t.length <= 120) report(key); return null;
  };
  const tText = node => {
    const src = I18N.original.get(node) ?? node.nodeValue; if (!CJK.test(src)) return;
    const tr = lookup(src); if (!tr) return;
    if (!I18N.original.has(node)) I18N.original.set(node, src);
    const out = src.match(/^\s*/)[0] + tr + src.match(/\s*$/)[0];
    I18N.applied.set(node, out); if (node.nodeValue !== out) node.nodeValue = out;
  };
  const tAttrs = el => {
    if (typeof el.getAttribute !== 'function') return;
    for (const a of ATTRS) {
      const v = el.getAttribute(a); if (!v || !CJK.test(v)) continue;
      const tr = lookup(v); if (!tr) continue;
      const o = I18N.attrs.get(el) || {}; if (!(a in o)) { o[a] = v; I18N.attrs.set(el, o); }
      el.setAttribute(a, tr);
    }
  };
  const walk = root => {
    if (!root) return;
    if (root.nodeType === 3) { if (!skip(root.parentElement)) tText(root); return; }
    if (root.nodeType !== 1 || skip(root)) return;
    tAttrs(root);
    const it = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT, {acceptNode: n => n.nodeType === 1 ? (skip(n) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT) : (skip(n.parentElement) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT)});
    let n; while ((n = it.nextNode())) { try { n.nodeType === 3 ? tText(n) : tAttrs(n); } catch (e) { /* one odd node must not stop the page */ } }
  };
  const restore = () => {
    const it = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT); let n;
    while ((n = it.nextNode())) { const o = I18N.original.get(n); if (o != null) { I18N.applied.delete(n); if (n.nodeValue !== o) n.nodeValue = o; I18N.original.delete(n); } }
    I18N.attrs.forEach((o, el) => { for (const a of Object.keys(o)) el.setAttribute(a, o[a]); }); I18N.attrs.clear();
  };
  const observe = () => {
    if (I18N.observer) return;
    I18N.observer = new MutationObserver(muts => { if (!I18N.dict) return; for (const m of muts) { try {
      if (m.type === 'characterData') { const node = m.target; if (I18N.applied.get(node) === node.nodeValue) continue; I18N.original.delete(node); I18N.applied.delete(node); if (!skip(node.parentElement)) tText(node); }
      else if (m.type === 'attributes') { if (m.target.nodeType === 1 && !skip(m.target)) tAttrs(m.target); }
      else m.addedNodes.forEach(walk);
    } catch (e) { /* keep observing */ } } });
    I18N.observer.observe(document.body, {childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ATTRS});
  };
  W.setLanguage = async function (l) {
    I18N.lang = l; localStorage.setItem('segen_lang', l);
    document.documentElement.dir = l === 'ar' ? 'rtl' : 'ltr'; document.documentElement.lang = l;
    if (l === 'zh') { I18N.dict = null; restore(); return; }
    let entries; try { entries = (await W.get('/api/v2/i18n/' + l)).entries || {}; } catch (e) { I18N.dict = null; return; }
    if (I18N.lang !== l) return;
    I18N.dict = null; restore(); I18N.dict = entries; walk(document.body); observe();
  };
  W.lang = () => I18N.lang;
  /* <select> for the top bar; call after the page shell is in the DOM. */
  W.langSelect = function () {
    return '<select id="langSel" class="lang-sel" title="Language">' + W.LANGS.map(([c, l]) => `<option value="${c}" ${c === I18N.lang ? 'selected' : ''}>${l}</option>`).join('') + '</select>';
  };
  W.bindLang = function () { const s = W.$('#langSel'); if (s) s.onchange = () => W.setLanguage(s.value); if (I18N.lang !== 'zh' && W.token) W.setLanguage(I18N.lang); };
  // Status → flow for a document whose statuses run in order.
  W.statusFlow = function (order, labels, current, bad) {
    const at = order.indexOf(current);
    return W.flow(order.map((s, i) => ({label: labels[s] || s, state: bad && current === bad ? (i <= Math.max(at, 0) ? 'bad' : 'todo') : i < at ? 'done' : i === at ? 'cur' : 'todo'})));
  };
  /* Sidebar groups: turns `.cap` headings + links into colored, collapsible groups (remembered per browser);
     the group holding the open page stays open. Call again after the page changes. */
  W.sideGroups = function (nav, storeKey) {
    const colors = ['#2563eb', '#0891b2', '#7c3aed', '#ea580c', '#db2777', '#059669', '#ca8a04', '#64748b'];
    if (!nav.dataset.grouped) {
      const parts = [];
      for (const el of [...nav.children]) {
        if (el.classList.contains('cap')) parts.push({title: el.textContent, cls: el.className, links: []});
        else if (parts.length) parts[parts.length - 1].links.push(el);
      }
      nav.innerHTML = '';
      parts.forEach((p, i) => {
        const box = document.createElement('div');
        box.className = 'sgrp ' + p.cls.replace('cap', '').trim();
        box.style.setProperty('--c', colors[i % colors.length]);
        box.innerHTML = `<button class="cap" data-g="${W.esc(p.title)}"><i></i>${W.esc(p.title)}<span>${p.links.length}</span><b>▾</b></button>`;
        p.links.forEach(l => box.appendChild(l));
        nav.appendChild(box);
        box.querySelector('.cap').onclick = () => {
          const c = JSON.parse(localStorage.getItem(storeKey) || '{}'); c[p.title] = !c[p.title];
          try { localStorage.setItem(storeKey, JSON.stringify(c)); } catch (e) { /* storage unavailable */ }
          W.sideGroups(nav, storeKey);
        };
      });
      nav.dataset.grouped = '1';
    }
    let collapsed = {};
    try { collapsed = JSON.parse(localStorage.getItem(storeKey) || '{}'); } catch (e) { /* ignore */ }
    nav.querySelectorAll('.sgrp').forEach(box => {
      const title = box.querySelector('.cap').dataset.g;
      const open = !!box.querySelector('a.on') || !collapsed[title] || window.innerWidth <= 820;
      box.classList.toggle('open', open);
      box.querySelectorAll('a').forEach(a => a.classList.toggle('hide', !open));
    });
  };
  window.W = W;
})();

/* Installed like an app: service worker for the pages, and an 安装 button in the top bar where the
   browser offers installing (iPhone: explains 分享 → 添加到主屏幕). */
(function () {
  if ('serviceWorker' in navigator && window.isSecureContext) navigator.serviceWorker.register('/sw.js').catch(() => {});
  const installed = () => matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
  const ios = /iphone|ipad|ipod/i.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  let deferred = null;
  function button() {
    const top = document.querySelector('.top');
    if (!top || installed() || document.getElementById('wInstall') || (!deferred && !ios)) return;
    const b = document.createElement('button');
    b.id = 'wInstall'; b.className = 'sm w-install'; b.textContent = '安装 App';
    b.onclick = async () => {
      if (deferred) { deferred.prompt(); await deferred.userChoice; deferred = null; b.remove(); return; }
      const d = document.createElement('div');
      d.className = 'cam-ov';
      d.innerHTML = '<div class="cam-box"><div class="cam-h"><b>安装到 iPhone / iPad 主屏幕</b><button type="button" class="cam-x">✕</button></div>' +
        '<ol style="line-height:2;padding-left:20px"><li>用 Safari 打开本页，点底部的「分享」按钮</li><li>点「添加到主屏幕」→「添加」</li></ol>' +
        '<p class="cam-st">之后从主屏幕的「Segen WMS」图标打开，全屏使用，像普通 App 一样。</p></div>';
      d.querySelector('.cam-x').onclick = () => d.remove();
      document.body.appendChild(d);
    };
    (top.querySelector('.bar') || top.lastElementChild || top).prepend(b);
  }
  window.addEventListener('beforeinstallprompt', e => { e.preventDefault(); deferred = e; button(); });
  window.addEventListener('appinstalled', () => { const b = document.getElementById('wInstall'); if (b) b.remove(); });
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', button); else button();
})();
