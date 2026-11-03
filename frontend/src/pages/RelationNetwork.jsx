import { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { Building2, FileText, Handshake, Pencil, Warehouse } from 'lucide-react';
import { Loading } from '../components/Spinner.jsx';
import { NAV_ITEMS } from '../router/index.jsx';
import { canSee } from '../services/navLayout.js';

const KINDS = {
  customer: { label: '客户', color: '#3d5f86', col: 0, Icon: Building2 },
  contract: { label: '合同 / 项目', color: '#6b5b95', col: 1, Icon: FileText },
  warehouse: { label: '仓库', color: '#3f7d5a', col: 2, Icon: Warehouse },
  supplier: { label: '供应商（第三方用工）', color: '#a8864f', col: 3, Icon: Handshake },
};
const COL_W = 250, ROW_H = 74, NODE_W = 200, NODE_H = 54, GROUP_GAP = 28;
// the same tree as 仓库作业 (docs/HR与WMS仓库打通方案.md 2.2): 甲方 → 片区 → 仓, unlinked sites last
export const NO_ZONE = '未分片区';
export const OWN_GROUP = '自营 / 未挂甲方';
const GROUPINGS = [['none', '不分组'], ['zone', '按片区'], ['customer', '按甲方']];
const nav = key => NAV_ITEMS.find(n => n.key === key);

/** Which customers each warehouse serves: a direct customer → warehouse edge, or customer → contract → warehouse. */
export function customersByWarehouse(edges) {
  const contractCustomer = {};
  for (const e of edges) if (e.from.startsWith('c:') && e.to.startsWith('k:')) contractCustomer[e.to] = e.from;
  const out = {};
  for (const e of edges) {
    if (!e.to.startsWith('w:')) continue;
    const c = e.from.startsWith('c:') ? e.from : contractCustomer[e.from];
    if (c) (out[e.to] ||= new Set()).add(c);
  }
  return { byWarehouse: out, contractCustomer };
}

/** The part of the network a zone and / or customer filter keeps: the matching warehouses and what hangs on them. */
export function filterNetwork(data, zoneOf, zone, customer) {
  if (!zone && !customer) return data;
  const { byWarehouse, contractCustomer } = customersByWarehouse(data.edges);
  const zoneMatch = n => (zone === NO_ZONE ? !zoneOf[n.code] : zoneOf[n.code] === zone);
  const keepW = new Set(data.nodes.filter(n => n.kind === 'warehouse' && (!zone || zoneMatch(n))
    && (!customer || byWarehouse[n.id]?.has(customer))).map(n => n.id));
  const keep = new Set(keepW);
  for (const e of data.edges) {
    if (!keepW.has(e.to)) continue;
    const owner = e.from.startsWith('c:') ? e.from : contractCustomer[e.from];
    if (customer && owner && owner !== customer) continue; // another customer's contract at a shared site
    keep.add(e.from);
    if (e.from.startsWith('k:') && owner) keep.add(owner);
  }
  return { nodes: data.nodes.filter(n => keep.has(n.id)), edges: data.edges.filter(e => keep.has(e.from) && keep.has(e.to)) };
}

/** Node positions: warehouses in their groups (片区 or 甲方, the unzoned / unlinked last), every other node next to the
 * warehouses it is connected to, so the lines cross less. Returns { pos, labels } (labels = group headings). */
function layout(view, zoneOf, grouping, customerName) {
  const { byWarehouse } = customersByWarehouse(view.edges);
  const whs = view.nodes.filter(n => n.kind === 'warehouse');
  const groupOf = n => {
    if (grouping === 'zone') return zoneOf[n.code] || NO_ZONE;
    if (grouping === 'customer') {
      const names = [...(byWarehouse[n.id] || [])].map(customerName).sort();
      return names[0] || OWN_GROUP;
    }
    return '';
  };
  const last = g => (g === NO_ZONE || g === OWN_GROUP ? 1 : 0);
  whs.sort((a, b) => last(groupOf(a)) - last(groupOf(b)) || groupOf(a).localeCompare(groupOf(b)) || a.label.localeCompare(b.label));
  const pos = {}, labels = [];
  let y = 50, current = null;
  for (const n of whs) {
    const g = groupOf(n);
    if (grouping !== 'none' && g !== current) {
      if (current !== null) y += GROUP_GAP;
      labels.push({ text: g, x: 20 + KINDS.warehouse.col * COL_W, y: y - 18 });
      current = g;
    }
    pos[n.id] = { x: 20 + KINDS.warehouse.col * COL_W, y };
    y += ROW_H;
  }
  // every other node near the average height of its warehouses (customers via their contracts too), then stacked
  const adj = {};
  for (const e of view.edges) { (adj[e.from] ||= []).push(e.to); (adj[e.to] ||= []).push(e.from); }
  const want = {};
  const near = id => {
    const ys = (adj[id] || []).map(o => pos[o]?.y ?? want[o]).filter(v => v != null);
    return ys.length ? ys.reduce((t, v) => t + v, 0) / ys.length : Infinity;
  };
  for (const kind of ['contract', 'supplier', 'customer']) {
    const col = view.nodes.filter(n => n.kind === kind);
    for (const n of col) want[n.id] = near(n.id);
    col.sort((a, b) => want[a.id] - want[b.id] || a.label.localeCompare(b.label));
    let top = 50;
    for (const n of col) {
      const at = Number.isFinite(want[n.id]) ? Math.max(top, want[n.id]) : top;
      pos[n.id] = { x: 20 + KINDS[kind].col * COL_W, y: at };
      top = at + ROW_H;
    }
  }
  return { pos, labels };
}

/** 关系网: who works for whom, where — click a node to highlight its connections, drag nodes to untangle.
 * Filter and group by 片区 (Warehouse.zone) and 甲方; the 甲方 ↔ 仓 links are edited in ① 甲方 × 仓库. */
export default function RelationNetwork({ token, user }) {
  const navigate = useNavigate();
  const [data, setData] = useState(null);
  const [err, setErr] = useState('');
  const [zoneOf, setZoneOf] = useState({});   // warehouse code → zone (GET /api/v1/warehouses, the caller's scope)
  const [zonesKnown, setZonesKnown] = useState(true);
  const [zone, setZone] = useState('');
  const [customer, setCustomer] = useState('');
  const [grouping, setGrouping] = useState('none');
  const [pos, setPos] = useState({});
  const [labels, setLabels] = useState([]);
  const [focus, setFocus] = useState(null);
  const drag = useRef(null);

  useEffect(() => {
    api('/api/v1/relationships/network', { token }).then(setData).catch(e => setErr(e.message));
    api('/api/v1/warehouses', { token })
      .then(list => setZoneOf(Object.fromEntries((list || []).map(w => [w.code, (w.zone || '').trim()]))))
      .catch(() => setZonesKnown(false));
  }, [token]);

  const customers = useMemo(() => (data?.nodes || []).filter(n => n.kind === 'customer').sort((a, b) => a.label.localeCompare(b.label)), [data]);
  const zones = useMemo(() => {
    const codes = (data?.nodes || []).filter(n => n.kind === 'warehouse').map(n => n.code);
    const set = new Set(codes.map(c => zoneOf[c] || NO_ZONE));
    return [...set].sort((a, b) => (a === NO_ZONE) - (b === NO_ZONE) || a.localeCompare(b));
  }, [data, zoneOf]);
  const view = useMemo(() => (data ? filterNetwork(data, zoneOf, zone, customer) : null), [data, zoneOf, zone, customer]);
  useEffect(() => {
    if (!view) return;
    const names = Object.fromEntries(customers.map(c => [c.id, c.label]));
    const next = layout(view, zoneOf, grouping, id => names[id] || id);
    setPos(next.pos);
    setLabels(next.labels);
    setFocus(f => (f && view.nodes.some(n => n.id === f) ? f : null));
  }, [view, grouping, zoneOf, customers]);

  const related = useMemo(() => {
    if (!focus || !view) return null;
    // Everything reachable from the focused node (both directions), so a customer lights up its whole chain.
    const adj = {};
    for (const e of view.edges) { (adj[e.from] ||= []).push(e.to); (adj[e.to] ||= []).push(e.from); }
    const seen = new Set([focus]), queue = [focus];
    while (queue.length) for (const n of adj[queue.shift()] || []) if (!seen.has(n)) { seen.add(n); queue.push(n); }
    return seen;
  }, [focus, view]);

  if (err) return <div className="mz-empty">{err}</div>;
  if (!data || !view) return <Loading />;
  const placed = view.nodes.filter(n => pos[n.id]);
  const height = Math.max(320, ...placed.map(n => pos[n.id].y + NODE_H + 30));
  const onDown = (e, id) => {
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = { id, dx: e.clientX - pos[id].x, dy: e.clientY - pos[id].y, moved: false };
  };
  const onMove = e => {
    const d = drag.current;
    if (!d) return;
    d.moved = true;
    setPos(prev => ({ ...prev, [d.id]: { x: Math.max(0, e.clientX - d.dx), y: Math.max(30, e.clientY - d.dy) } }));
  };
  const onUp = id => { const d = drag.current; drag.current = null; if (d && !d.moved) setFocus(focus === id ? null : id); };
  const canEditLinks = canSee(user, nav('delivery_setup'));
  const canOps = canSee(user, nav('warehouse_ops'));
  const filtered = zone || customer;
  const whCount = view.nodes.filter(n => n.kind === 'warehouse').length;

  return (
    <div className="mz">
      <div style={{ marginBottom: 4, display: 'flex', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap', alignItems: 'flex-end' }}>
        <div>
          <h2 style={{ margin: 0 }}>关系网</h2>
          <div className="tm" style={{ marginTop: 6 }}>客户 → 合同 / 项目 → 仓库 ← 供应商。点一个方块高亮它的整条关系链，再点一次取消；方块可以拖动摆放。可以按片区、按甲方分组和筛选。</div>
        </div>
        <div className="mz-actions">
          {canOps && <button className="mz-btn" onClick={() => navigate('/warehouse-ops')}><Warehouse size={14} style={{ verticalAlign: -2 }} /> 仓库作业</button>}
          {canEditLinks && <button className="mz-btn mz-btn-p" title="甲方有哪几个仓，只在「客户合同与工作包 › ① 甲方 × 仓库」维护"
            onClick={() => navigate('/delivery-setup#customer-warehouse-links')}><Pencil size={14} style={{ verticalAlign: -2 }} /> 编辑「① 甲方 × 仓库」</button>}
        </div>
      </div>
      {data.nodes.length > 0 && <div className="net-bar">
        <select className="mz-select" aria-label="按甲方筛选" value={customer} onChange={e => setCustomer(e.target.value)}>
          <option value="">全部甲方</option>
          {customers.map(c => <option key={c.id} value={c.id}>{c.label}</option>)}
        </select>
        <select className="mz-select" aria-label="按片区筛选" value={zone} onChange={e => setZone(e.target.value)} disabled={!zonesKnown}>
          <option value="">全部片区</option>
          {zones.map(z => <option key={z} value={z}>{z}</option>)}
        </select>
        <div className="mz-seg" aria-label="分组">{GROUPINGS.map(([k, l]) => (
          <button key={k} className={grouping === k ? 'on' : ''} disabled={k === 'zone' && !zonesKnown} onClick={() => setGrouping(k)}>{l}</button>))}</div>
        {filtered && <button className="mz-btn mz-btn-s" onClick={() => { setZone(''); setCustomer(''); }}>清除筛选</button>}
        <span className="mz-muted">{whCount} 个仓{filtered ? '（已筛选）' : ''}{!zonesKnown ? ' · 片区读不到，只能按甲方筛选' : ''}</span>
      </div>}
      {!data.nodes.length ? <div className="mz-empty">还没有客户、仓库或供应商数据</div> : !view.nodes.length ? <div className="mz-empty">没有符合筛选的仓库</div> : (
        <div className="net-wrap">
          <div className="net" style={{ height, width: 4 * COL_W }} onPointerMove={onMove}>
            {Object.entries(KINDS).map(([k, v]) => <div key={k} className="net-col" style={{ left: 20 + v.col * COL_W }}>{v.label.toUpperCase()}</div>)}
            {labels.map(l => <div key={l.text} className="net-grp" style={{ left: l.x, top: l.y }}>{l.text}</div>)}
            <svg className="net-svg" width={4 * COL_W} height={height}>
              {view.edges.map((e, i) => {
                const a = pos[e.from], b = pos[e.to];
                if (!a || !b) return null;
                const [l, r] = a.x <= b.x ? [a, b] : [b, a];
                const x1 = l.x + NODE_W, y1 = l.y + NODE_H / 2, x2 = r.x, y2 = r.y + NODE_H / 2, mx = (x1 + x2) / 2;
                const on = !related || (related.has(e.from) && related.has(e.to));
                return (
                  <g key={i} className={on ? 'net-e on' : 'net-e off'}>
                    <path d={`M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`} strokeWidth={Math.min(6, 1.5 + (e.weight || 1) / 4)} />
                    {e.label && related && on && <text x={mx} y={(y1 + y2) / 2 - 4} textAnchor="middle">{e.label}</text>}
                  </g>
                );
              })}
            </svg>
            {placed.map(n => {
              const k = KINDS[n.kind] || KINDS.customer, p = pos[n.id];
              return (
                <div key={n.id} className={`net-n${related && !related.has(n.id) ? ' dim' : ''}${focus === n.id ? ' focus' : ''}`}
                     style={{ left: p.x, top: p.y, width: NODE_W, height: NODE_H, '--c': k.color }}
                     onPointerDown={e => onDown(e, n.id)} onPointerUp={() => onUp(n.id)} title={n.label}>
                  <span className="net-i"><k.Icon size={18} strokeWidth={1.6} /></span>
                  <span className="net-t"><b>{n.label}</b>
                    <small>{n.kind === 'warehouse' ? `${zoneOf[n.code] || NO_ZONE} · 自有员工 ${n.own_staff || 0} 人` : n.kind === 'supplier'
                      ? `派驻 ${view.edges.filter(e => e.from === n.id).reduce((t, e) => t + (e.weight || 0), 0)} 人` : n.status || k.label}</small></span>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
