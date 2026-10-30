/* Efficiency diagrams for the WMS pages, same look as the HR app (see viz.css):
   W.pulse 心电图 · W.fish 鱼骨图 · W.ring 环形分配图 · W.mosaic 拼接图. W.flow (串联图) lives in v2.js.
   Each returns HTML; clickable parts carry data-vz="<key>" for the page to wire up. */
(function () {
  const esc = W.esc;
  const TONES = ['#1c2430', '#a8864f', '#5a6472', '#c9b48a', '#8a909a', '#3f7d5a', '#7d6a4a', '#b9bcc2'];
  const fmt = v => Number(v || 0).toLocaleString('de-DE', {maximumFractionDigits: 1});

  W.pulse = function (series, labels = [], unit = '') {
    const Wd = 300, H = 56;
    const rows = series.map(s => {
      const pts = s.points.length ? s.points : [0], max = Math.max(1, ...pts);
      const x = i => (pts.length === 1 ? Wd : i / (pts.length - 1) * Wd), y = v => H - 6 - v / max * (H - 14);
      let flat = 0; for (let i = pts.length - 1; i >= 0 && pts[i] === 0; i--) flat++;
      const dead = flat >= 2 && pts.some(v => v > 0), from = pts.length - flat - 1, last = pts[pts.length - 1];
      const line = a => a.map(([v, i]) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ');
      return `<div class="vz-pulse-row${dead ? ' dead' : ''}"${s.key ? ` role="button" data-vz="${esc(s.key)}"` : ''}>
        <div class="vz-pulse-l"><b>${esc(s.label)}</b>${s.sub ? `<span>${esc(s.sub)}</span>` : ''}</div>
        <svg viewBox="0 0 ${Wd} ${H}" preserveAspectRatio="none" class="vz-pulse-svg">${[.25, .5, .75].map(f => `<line x1="${Wd * f}" x2="${Wd * f}" y1="0" y2="${H}" class="vz-grid"/>`).join('')}
          <line x1="0" x2="${Wd}" y1="${H - 6}" y2="${H - 6}" class="vz-base"/><polyline points="${line(pts.map((v, i) => [v, i]))}" class="vz-trace"/>
          ${dead ? `<polyline points="${line(pts.slice(from).map((v, i) => [v, from + i]))}" class="vz-trace bad"/>` : ''}
          <circle cx="${x(pts.length - 1)}" cy="${y(last)}" r="3.2" class="vz-beat${dead ? ' bad' : ''}"/></svg>
        <div class="vz-pulse-v"><b>${last}</b>${unit ? `<span>${esc(unit)}</span>` : ''}${dead ? '<em>停了</em>' : ''}</div></div>`;
    }).join('');
    return `<div class="vz-pulse">${rows}${labels.length > 1 ? `<div class="vz-pulse-axis"><span></span>${labels.map(l => `<span>${esc(l)}</span>`).join('')}<span></span></div>` : ''}</div>`;
  };

  W.fish = function (effect, sub, bones, active) {
    const bone = (b, side) => {
      const total = b.items.reduce((n, it) => n + (it.n || 0), 0);
      return `<div class="vz-bone ${side}${total ? ' hot' : ''}${active === b.key ? ' on' : ''}"><button type="button" class="vz-bone-h" data-vz="${esc(b.key)}">${esc(b.label)}<span>${total}</span></button>
        <div class="vz-bone-items">${b.items.length ? b.items.map(it => `<button type="button" class="vz-bone-it${it.n ? ' sev-' + (it.sev || 'warn') : ''}${active === it.key ? ' on' : ''}" data-vz="${esc(it.key)}">${esc(it.label)}<b>${it.n || 0}</b></button>`).join('') : '<span class="vz-bone-it">无</span>'}</div></div>`;
    };
    return `<div class="vz-fish"><div class="vz-fish-row vz-up">${bones.filter((_, i) => i % 2 === 0).map(b => bone(b, 'up')).join('')}</div>
      <div class="vz-fish-spine"><i></i><div class="vz-fish-head"><b>${esc(effect)}</b>${sub ? `<span>${esc(sub)}</span>` : ''}</div></div>
      <div class="vz-fish-row vz-down">${bones.filter((_, i) => i % 2 === 1).map(b => bone(b, 'down')).join('')}</div></div>`;
  };

  W.ring = function (parts, center, centerSub, unit = '', size = 160) {
    const total = parts.reduce((n, p) => n + Math.max(0, p.value || 0), 0), R = 15.9155;
    let acc = 0;
    const segs = total ? parts.map((p, i) => {
      const share = Math.max(0, p.value || 0) / total * 100, d = Math.max(0, share - .6);
      const s = `<circle cx="21" cy="21" r="${R}" class="vz-ring-seg" stroke="${p.color || TONES[i % TONES.length]}" stroke-dasharray="${d} ${100 - d}" stroke-dashoffset="${25 - acc}"${p.key ? ` data-vz="${esc(p.key)}"` : ''}><title>${esc(p.label)}</title></circle>`;
      acc += share; return s;
    }).join('') : '';
    return `<div class="vz-ring"><svg viewBox="0 0 42 42" width="${size}" height="${size}" class="vz-ring-svg"><circle cx="21" cy="21" r="${R}" class="vz-ring-bg"/>${segs}
      <text x="21" y="${centerSub ? 20.5 : 22.5}" class="vz-ring-c">${esc(center ?? fmt(total))}</text>${centerSub ? `<text x="21" y="26" class="vz-ring-cs">${esc(centerSub)}</text>` : ''}</svg>
      <ul class="vz-legend">${parts.map((p, i) => `<li${p.key ? ` class="click" data-vz="${esc(p.key)}"` : ''}><i style="background:${p.color || TONES[i % TONES.length]}"></i><span>${esc(p.label)}</span><b>${fmt(p.value)}${esc(unit)}</b><em>${total ? Math.round(p.value / total * 100) : 0}%</em></li>`).join('')}</ul></div>`;
  };

  function squarify(items, x, y, w, h, out) {
    if (!items.length) return out;
    const total = items.reduce((n, it) => n + it.area, 0);
    if (items.length === 1 || total <= 0) { items.forEach(it => out.push({...it, x, y, w, h: total ? h * it.area / total : 0})); return out; }
    const short = Math.min(w, h);
    const worst = row => { const s = row.reduce((n, r) => n + r.area, 0), mx = Math.max(...row.map(r => r.area)), mn = Math.min(...row.map(r => r.area)); return Math.max(short * short * mx / (s * s), s * s / (short * short * mn)); };
    let row = [items[0]], i = 1;
    while (i < items.length && worst([...row, items[i]]) <= worst(row)) { row.push(items[i]); i++; }
    const s = row.reduce((n, r) => n + r.area, 0);
    if (w >= h) { const rw = s / h; let cy = y; row.forEach(r => { const rh = r.area / rw; out.push({...r, x, y: cy, w: rw, h: rh}); cy += rh; }); return squarify(items.slice(i), x + rw, y, w - rw, h, out); }
    const rh = s / w; let cx = x; row.forEach(r => { const rw = r.area / rh; out.push({...r, x: cx, y, w: rw, h: rh}); cx += rw; });
    return squarify(items.slice(i), x, y + rh, w, h - rh, out);
  }
  W.mosaic = function (items, height = 240, unit = '') {
    const list = items.filter(it => it.value > 0).sort((a, b) => b.value - a.value), total = list.reduce((n, it) => n + it.value, 0);
    const tiles = total ? squarify(list.map(it => ({...it, area: it.value / total * 10000})), 0, 0, 100, 100, []) : [];
    return `<div class="vz-mosaic" style="height:${height}px">${tiles.length ? '' : '<div class="vz-empty">没有数据</div>'}${tiles.map((t, i) =>
      `<button type="button" class="vz-tile ${t.tone || ''}${t.key ? ' click' : ''}"${t.key ? ` data-vz="${esc(t.key)}"` : ''} style="left:${t.x}%;top:${t.y}%;width:${t.w}%;height:${t.h}%;${t.tone ? '' : `--vz-t:${TONES[i % TONES.length]}`}">
        <b>${esc(t.label)}</b><span>${fmt(t.value)}${esc(unit)}${t.sub ? ' · ' + esc(t.sub) : ''}</span></button>`).join('')}</div>`;
  };
})();
