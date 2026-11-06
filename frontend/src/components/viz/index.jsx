/**
 * Efficiency diagrams in one line style (graphite lines, brass accent, red / amber only for trouble).
 * Each fits one kind of question:
 *   Pulse     心电图  — is it alive right now? (activity over the last hours, a flat line = stopped)
 *   Fishbone  鱼骨图  — why is it going wrong? (problems grouped by cause)
 *   Ring      环形分配图 — where does it go? (shares of one whole)
 *   Mosaic    拼接图  — what is big, what is small? (area = size)
 *   Parallel  并联图  — what runs side by side? (one start, branches at once, one finish)
 *   MindMap   脑图    — what is there and where? (centre, branches, leaves to click)
 *   Architecture 构架图 — how do the systems connect? (layers, nodes, status)
 * The 串联图 (series, one step after another) is components/Flow.jsx; the 树图 is the org chart.
 */
import '../../styles/viz.css';
import { currentLanguage, LOCALES } from '../../i18n/locale.js';
import { uiText } from '../../i18n/uiText.js';

export const VIZ_TONES = ['#1c2430', '#a8864f', '#5a6472', '#c9b48a', '#8a909a', '#3f7d5a', '#7d6a4a', '#b9bcc2'];
const tone = i => VIZ_TONES[i % VIZ_TONES.length];
const isolateText = value => `\u2068${value ?? ''}\u2069`;

/** 心电图: one strip per series; the last point blinks; a run of zeros at the end is drawn red (flat line). */
export function Pulse({ series, labels = [], unit = '', flatAfter = 2 }) {
  const W = 300, H = 56;
  return (
    <div className="vz-pulse">
      {series.map(s => {
        const pts = s.points.length ? s.points : [0];
        const max = Math.max(1, ...pts);
        const x = i => (pts.length === 1 ? W : (i / (pts.length - 1)) * W);
        const y = v => H - 6 - (v / max) * (H - 14);
        let flat = 0;
        for (let i = pts.length - 1; i >= 0 && pts[i] === 0; i--) flat++;
        const dead = flat >= flatAfter && pts.some(v => v > 0);
        const line = pts.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ');
        const deadFrom = pts.length - flat - 1;
        const last = pts[pts.length - 1];
        return (
          <div key={s.label} className={`vz-pulse-row${dead ? ' dead' : ''}`} onClick={s.onClick} role={s.onClick ? 'button' : undefined}>
            <div className="vz-pulse-l"><b><bdi>{s.label}</bdi></b>{s.sub && <span dir="auto">{s.sub}</span>}</div>
            <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" className="vz-pulse-svg">
              {[0.25, 0.5, 0.75].map(f => <line key={f} x1={W * f} x2={W * f} y1="0" y2={H} className="vz-grid" />)}
              <line x1="0" x2={W} y1={H - 6} y2={H - 6} className="vz-base" />
              <polyline points={line} className="vz-trace" />
              {dead && <polyline points={pts.slice(deadFrom).map((v, i) => `${x(deadFrom + i).toFixed(1)},${y(v).toFixed(1)}`).join(' ')} className="vz-trace bad" />}
              <circle cx={x(pts.length - 1)} cy={y(last)} r="3.2" className={`vz-beat${dead ? ' bad' : ''}`} />
            </svg>
            <div className="vz-pulse-v"><b>{Number(last).toLocaleString(LOCALES[currentLanguage()])}</b>{unit && <span>{unit}</span>}{dead && <em>{uiText('停了')}</em>}</div>
          </div>
        );
      })}
      {labels.length > 1 && <div className="vz-pulse-axis"><span />{labels.map((l, i) => <span key={i}>{l}</span>)}<span /></div>}
    </div>
  );
}

/** 鱼骨图: effect at the head, cause groups as bones above and below the spine, items along each bone. */
export function Fishbone({ effect, sub, bones, active, onPick }) {
  const top = bones.filter((_, i) => i % 2 === 0), bottom = bones.filter((_, i) => i % 2 === 1);
  const bone = (b, side) => {
    const total = b.items.reduce((n, it) => n + (it.n || 0), 0);
    return (
      <div key={b.key} className={`vz-bone ${side}${total ? ' hot' : ''}${active === b.key ? ' on' : ''}`}>
        <button type="button" className="vz-bone-h" onClick={() => onPick?.(active === b.key ? null : b.key)}>{b.label}<span>{total}</span></button>
        <div className="vz-bone-items">
          {b.items.map(it => (
            <button type="button" key={it.key} className={`vz-bone-it${it.n ? ` sev-${it.sev || 'warn'}` : ''}${active === it.key ? ' on' : ''}`}
                    onClick={() => onPick?.(active === it.key ? null : it.key)}>{it.label}<b>{it.n || 0}</b></button>
          ))}
        </div>
      </div>
    );
  };
  return (
    <div className="vz-fish">
      <div className="vz-fish-row vz-up">{top.map(b => bone(b, 'up'))}</div>
      <div className="vz-fish-spine"><i /><div className="vz-fish-head"><b>{effect}</b>{sub && <span>{sub}</span>}</div></div>
      <div className="vz-fish-row vz-down">{bottom.map(b => bone(b, 'down'))}</div>
    </div>
  );
}

/** 环形分配图: shares of one whole; hover / click a part to highlight it in the legend. */
export function Ring({ parts, center, centerSub, unit = '', onPick, size = 168 }) {
  const total = parts.reduce((n, p) => n + Math.max(0, p.value || 0), 0);
  const R = 15.9155; // circumference 100
  let acc = 0;
  return (
    <div className="vz-ring">
      <svg viewBox="0 0 42 42" width={size} height={size} className="vz-ring-svg">
        <circle cx="21" cy="21" r={R} className="vz-ring-bg" />
        {total > 0 && parts.map((p, i) => {
          const share = (Math.max(0, p.value || 0) / total) * 100;
          const seg = <circle key={p.label} cx="21" cy="21" r={R} className="vz-ring-seg" stroke={p.color || tone(i)}
                              strokeDasharray={`${Math.max(0, share - 0.6)} ${100 - Math.max(0, share - 0.6)}`} strokeDashoffset={25 - acc}
                              onClick={() => onPick?.(p)}><title>{isolateText(p.label)}</title></circle>;
          acc += share;
          return seg;
        })}
        <text x="21" y={centerSub ? 20.5 : 22.5} className="vz-ring-c">{center ?? total}</text>
        {centerSub && <text x="21" y="26" className="vz-ring-cs">{centerSub}</text>}
      </svg>
      <ul className="vz-legend">
        {parts.map((p, i) => (
          <li key={p.label} onClick={() => onPick?.(p)} className={onPick ? 'click' : ''}>
            <i style={{ background: p.color || tone(i) }} /><span dir="auto"><bdi>{p.label}</bdi></span>
            <b>{Number(p.value || 0).toLocaleString(LOCALES[currentLanguage()], { maximumFractionDigits: 1 })}{unit}</b>
            <em>{(total ? p.value / total : 0).toLocaleString(LOCALES[currentLanguage()], { style: 'percent', maximumFractionDigits: 0 })}</em>
          </li>
        ))}
      </ul>
    </div>
  );
}

// squarified treemap (Bruls et al.): rows of tiles whose aspect ratio stays close to 1
function squarify(items, x, y, w, h, out = []) {
  if (!items.length) return out;
  const total = items.reduce((n, it) => n + it.area, 0);
  if (items.length === 1 || total <= 0) { items.forEach(it => out.push({ ...it, x, y, w, h: total ? h * (it.area / total) : 0 })); return out; }
  const short = Math.min(w, h);
  const worst = (row) => { const s = row.reduce((n, r) => n + r.area, 0); const mx = Math.max(...row.map(r => r.area)), mn = Math.min(...row.map(r => r.area)); return Math.max((short * short * mx) / (s * s), (s * s) / (short * short * mn)); };
  let row = [items[0]], i = 1;
  while (i < items.length && worst([...row, items[i]]) <= worst(row)) { row.push(items[i]); i++; }
  const s = row.reduce((n, r) => n + r.area, 0);
  if (w >= h) {
    const rw = s / h; let cy = y;
    row.forEach(r => { const rh = r.area / rw; out.push({ ...r, x, y: cy, w: rw, h: rh }); cy += rh; });
    return squarify(items.slice(i), x + rw, y, w - rw, h, out);
  }
  const rh = s / w; let cx = x;
  row.forEach(r => { const rw = r.area / rh; out.push({ ...r, x: cx, y, w: rw, h: rh }); cx += rw; });
  return squarify(items.slice(i), x, y + rh, w, h - rh, out);
}

/** 拼接图: area = size; tone marks trouble (bad / warn) or highlights. */
export function Mosaic({ items, height = 260, unit = '' }) {
  const list = items.filter(it => it.value > 0).sort((a, b) => b.value - a.value);
  const total = list.reduce((n, it) => n + it.value, 0);
  const tiles = total ? squarify(list.map(it => ({ ...it, area: (it.value / total) * 100 * 100 })), 0, 0, 100, 100) : [];
  return (
    <div className="vz-mosaic" style={{ height }}>
      {!tiles.length && <div className="vz-empty">{uiText('没有数据')}</div>}
      {tiles.map((t, i) => (
        <button type="button" key={t.label} className={`vz-tile ${t.tone || ''}${t.onClick ? ' click' : ''}`} onClick={t.onClick}
                style={{ left: `${t.x}%`, top: `${t.y}%`, width: `${t.w}%`, height: `${t.h}%`, '--vz-t': t.tone ? undefined : tone(i) }}>
          <b><bdi>{t.label}</bdi></b>
          <span>{Number(t.value).toLocaleString(LOCALES[currentLanguage()], { maximumFractionDigits: 1 })}{unit}{t.sub ? ` · ${t.sub}` : ''}</span>
        </button>
      ))}
    </div>
  );
}

/** 并联图: one start, branches running at the same time, one finish. Branch: { label, sub, progress 0–1, state }. */
export function Parallel({ from, to, branches, onPick }) {
  const n = Math.max(1, branches.length), ROW = 64, H = n * ROW;
  const yMid = H / 2;
  return (
    <div className="vz-par" style={{ height: H }}>
      <div className="vz-par-end" style={{ top: yMid }}><b>{from.label}</b>{from.sub && <span>{from.sub}</span>}</div>
      <svg className="vz-par-svg" viewBox={`0 0 100 ${H}`} preserveAspectRatio="none">
        {branches.map((b, i) => {
          const y = i * ROW + ROW / 2;
          return <g key={i} className={`vz-par-wire ${b.state || ''}`}>
            <path d={`M 18 ${yMid} C 24 ${yMid}, 22 ${y}, 28 ${y}`} />
            <path d={`M 72 ${y} C 78 ${y}, 76 ${yMid}, 82 ${yMid}`} className={b.progress >= 1 ? 'done' : ''} />
          </g>;
        })}
      </svg>
      {branches.map((b, i) => (
        <button type="button" key={b.key || i} className={`vz-par-node ${b.state || ''}`} style={{ top: i * ROW + 8, height: ROW - 16 }} onClick={() => onPick?.(b)}>
          <span className="vz-par-t"><b>{b.label}</b>{b.sub && <span>{b.sub}</span>}</span>
          {b.progress != null && <i className="vz-par-bar"><s style={{ width: `${Math.round(Math.min(1, b.progress) * 100)}%` }} /></i>}
        </button>
      ))}
      <div className="vz-par-end right" style={{ top: yMid }}><b>{to.label}</b>{to.sub && <span>{to.sub}</span>}</div>
    </div>
  );
}

/** 脑图: centre node, branches split left and right, leaves clickable. */
export function MindMap({ center, branches }) {
  const half = Math.ceil(branches.length / 2);
  const sides = [branches.slice(0, half), branches.slice(half)];
  const side = (list, dir) => (
    <div className={`vz-mind-side ${dir}`}>
      {list.map(b => (
        <div key={b.label} className="vz-mind-br">
          <div className="vz-mind-b">{b.label}<span>{b.children.length}</span></div>
          <div className="vz-mind-leaves">
            {b.children.map(c => {
              const Icon = c.icon;
              return <button type="button" key={c.key || c.label} className="vz-mind-leaf" onClick={c.onClick}>{Icon && <Icon size={13} strokeWidth={1.6} />}{c.label}{c.n ? <em>{c.n}</em> : null}</button>;
            })}
          </div>
        </div>
      ))}
    </div>
  );
  return (
    <div className="vz-mind">
      {side(sides[0], 'left')}
      <div className="vz-mind-c">{center}</div>
      {side(sides[1], 'right')}
    </div>
  );
}

/** 构架图: layers top to bottom, nodes per layer with a status dot (ok / warn / off). */
export function Architecture({ layers }) {
  return (
    <div className="vz-arch">
      {layers.map((l, i) => (
        <div key={l.label} className="vz-arch-layer">
          {i > 0 && <div className="vz-arch-link"><span>{l.link || '⇅'}</span></div>}
          <div className="vz-arch-row">
            <div className="vz-arch-cap">{l.label}</div>
            <div className="vz-arch-nodes">
              {l.nodes.map(n => (
                <button type="button" key={n.label} className={`vz-arch-node ${n.state || ''}${n.ours ? ' ours' : ''}`} onClick={n.onClick} disabled={!n.onClick}>
                  <i /><b>{n.label}</b>{n.sub && <span>{n.sub}</span>}
                </button>
              ))}
            </div>
          </div>
        </div>
      ))}
    </div>
  );
}
