import { useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../services/api.js';
import { Building2, FileText, Handshake, Warehouse } from 'lucide-react';
import { Loading } from '../components/Spinner.jsx';

const KINDS = {
  customer: { label: '客户', color: '#3d5f86', col: 0, Icon: Building2 },
  contract: { label: '合同 / 项目', color: '#6b5b95', col: 1, Icon: FileText },
  warehouse: { label: '仓库', color: '#3f7d5a', col: 2, Icon: Warehouse },
  supplier: { label: '供应商（第三方用工）', color: '#a8864f', col: 3, Icon: Handshake },
};
const COL_W = 250, ROW_H = 74, NODE_W = 200, NODE_H = 54;

/** 关系网: who works for whom, where — click a node to highlight its connections, drag nodes to untangle. */
export default function RelationNetwork({ token }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState('');
  const [pos, setPos] = useState({});
  const [focus, setFocus] = useState(null);
  const drag = useRef(null);

  useEffect(() => {
    api('/api/v1/relationships/network', { token }).then(d => {
      const rows = [0, 0, 0, 0], p = {};
      for (const n of d.nodes) {
        const col = KINDS[n.kind]?.col ?? 0;
        p[n.id] = { x: 20 + col * COL_W, y: 50 + rows[col]++ * ROW_H };
      }
      setPos(p);
      setData(d);
    }).catch(e => setErr(e.message));
  }, [token]);

  const related = useMemo(() => {
    if (!focus || !data) return null;
    // Everything reachable from the focused node (both directions), so a customer lights up its whole chain.
    const adj = {};
    for (const e of data.edges) { (adj[e.from] ||= []).push(e.to); (adj[e.to] ||= []).push(e.from); }
    const seen = new Set([focus]), queue = [focus];
    while (queue.length) for (const n of adj[queue.shift()] || []) if (!seen.has(n)) { seen.add(n); queue.push(n); }
    return seen;
  }, [focus, data]);

  if (err) return <div className="mz-empty">{err}</div>;
  if (!data) return <Loading />;
  const height = Math.max(320, ...Object.values(pos).map(p => p.y + NODE_H + 30));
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

  return (
    <div className="mz">
      <div style={{ marginBottom: 12 }}>
        <h2 style={{ margin: 0 }}>关系网</h2>
        <div className="tm" style={{ marginTop: 6 }}>客户 → 合同 / 项目 → 仓库 ← 供应商。点一个方块高亮它的整条关系链，再点一次取消；方块可以拖动摆放。</div>
      </div>
      {!data.nodes.length ? <div className="mz-empty">还没有客户、仓库或供应商数据</div> : (
        <div className="net-wrap">
          <div className="net" style={{ height, width: 4 * COL_W }} onPointerMove={onMove}>
            {Object.entries(KINDS).map(([k, v]) => <div key={k} className="net-col" style={{ left: 20 + v.col * COL_W }}>{v.label.toUpperCase()}</div>)}
            <svg className="net-svg" width={4 * COL_W} height={height}>
              {data.edges.map((e, i) => {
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
            {data.nodes.map(n => {
              const k = KINDS[n.kind] || KINDS.customer, p = pos[n.id];
              return (
                <div key={n.id} className={`net-n${related && !related.has(n.id) ? ' dim' : ''}${focus === n.id ? ' focus' : ''}`}
                     style={{ left: p.x, top: p.y, width: NODE_W, height: NODE_H, '--c': k.color }}
                     onPointerDown={e => onDown(e, n.id)} onPointerUp={() => onUp(n.id)} title={n.label}>
                  <span className="net-i"><k.Icon size={18} strokeWidth={1.6} /></span>
                  <span className="net-t"><b>{n.label}</b>
                    <small>{n.kind === 'warehouse' ? `自有员工 ${n.own_staff || 0} 人` : n.kind === 'supplier'
                      ? `派驻 ${data.edges.filter(e => e.from === n.id).reduce((t, e) => t + (e.weight || 0), 0)} 人` : n.status || k.label}</small></span>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
