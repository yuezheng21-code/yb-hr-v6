import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { hasPermission } from '../services/permissions.js';
import { Loading } from '../components/Spinner.jsx';
import { useToast } from '../context/ToastContext.jsx';
import { useLang } from '../context/LangContext.jsx';
import { brandCompanyName } from '../brand.js';

// Branch by: warehouse and department can be changed by dragging a person onto another branch.
const DIMENSIONS = {
  warehouse: { label: '按仓库', field: 'primary_warehouse', empty: '未分配仓库', movable: true },
  department: { label: '按部门', field: 'department', empty: '未分配部门', movable: true },
  biz_line: { label: '按业务线', field: 'biz_line', empty: '未分业务线', movable: false },
  source: { label: '按用工来源', field: 'source_type', empty: '未知', movable: false },
};
const SOURCE = { own: '自有员工', supplier: '第三方' };
const COLORS = ['#2563eb', '#ea580c', '#7c3aed', '#059669', '#db2777', '#0891b2', '#ca8a04', '#64748b'];

/** 组织架构图: company → branch (warehouse / department / …) → position → people. */
export default function OrgChart({ token, user }) {
  const { lang } = useLang();
  const toast = useToast();
  const navigate = useNavigate();
  const [rows, setRows] = useState(null);
  const [whNames, setWhNames] = useState({});
  const [dim, setDim] = useState('warehouse');
  const [open, setOpen] = useState({});
  const [query, setQuery] = useState('');
  const [drag, setDrag] = useState(null);
  const canMove = hasPermission(user, 'employees.write');

  const load = useCallback(async () => {
    try {
      setRows(await api('/api/v1/employees?status=active&limit=5000', { token }));
    } catch (e) { setRows([]); toast(e.message, 'err'); }
  }, [token]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    api('/api/v1/warehouses', { token }).then(list => setWhNames(Object.fromEntries((list || []).map(w => [w.code, w.name])))).catch(() => {});
  }, [token]);

  const d = DIMENSIONS[dim];
  const branches = useMemo(() => {
    const map = {};
    for (const e of rows || []) {
      const key = e[d.field] || '';
      (map[key] ||= []).push(e);
    }
    return Object.entries(map).sort(([a, x], [b, y]) => (!a) - (!b) || y.length - x.length)
      .map(([key, people]) => {
        const positions = {};
        for (const p of people) (positions[p.position || p.grade || '未填职位'] ||= []).push(p);
        return { key, people, positions: Object.entries(positions).sort(([, x], [, y]) => y.length - x.length) };
      });
  }, [rows, d]);
  const branchName = key => !key ? d.empty : dim === 'warehouse' ? `${key}${whNames[key] ? ' · ' + whNames[key] : ''}` : dim === 'source' ? (SOURCE[key] || key) : key;
  const hit = p => query && (p.name || '').toLowerCase().includes(query.toLowerCase()) || (query && (p.emp_no || '').toLowerCase().includes(query.toLowerCase()));

  const move = async (person, key) => {
    if (!d.movable || !canMove || (person[d.field] || '') === key) return;
    if (!window.confirm(`把 ${person.name} 的${d.label.slice(1)}改为「${branchName(key)}」？`)) return;
    try {
      await api(`/api/v1/employees/${person.id}`, { method: 'PUT', token, body: { [d.field]: key || null } });
      toast(`${person.name} 已调整到 ${branchName(key)}`, 'ok');
      await load();
    } catch (e) { toast(e.message, 'err'); }
  };

  if (rows === null) return <Loading />;
  const own = rows.filter(r => r.source_type === 'own').length;
  return (
    <div className="mz org-page">
      <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', marginBottom: 14, flexWrap: 'wrap', gap: 10 }}>
        <div>
          <h2 style={{ margin: 0 }}>组织架构图</h2>
          <div className="tm" style={{ marginTop: 6 }}>
            点分支展开职位和人员，点人员打开档案{d.movable && canMove ? '；把人员拖到另一个分支即可调整其' + d.label.slice(1) : ''}。深色 = 自有员工，金色 = 第三方；分支下的细条 = 自有 / 第三方比例。
          </div>
        </div>
        <div className="ab" style={{ gap: 8 }}>
          {Object.entries(DIMENSIONS).map(([k, v]) => (
            <button key={k} className={`mz-btn mz-btn-s${dim === k ? ' mz-btn-primary' : ''}`} onClick={() => { setDim(k); setOpen({}); }}>{v.label}</button>
          ))}
          <input placeholder="找人：姓名 / 工号" value={query} onChange={e => setQuery(e.target.value)} style={{ width: 160 }} />
          <button className="mz-btn mz-btn-s" onClick={() => setOpen(Object.fromEntries(branches.map(b => [b.key, true])))}>全部展开</button>
          <button className="mz-btn mz-btn-s" onClick={() => setOpen({})}>全部收起</button>
        </div>
      </div>

      <div className="org">
        <ul><li>
          <div className="org-node org-root">
            <b>{brandCompanyName(lang)}</b>
            <span>在职 {rows.length} 人 · 自有 {own} · 第三方 {rows.length - own}</span>
          </div>
          <ul>{branches.map((b, i) => {
            const color = COLORS[i % COLORS.length];
            const expanded = open[b.key] || (query && b.people.some(hit));
            const ownCount = b.people.filter(p => p.source_type === 'own').length;
            return (
              <li key={b.key || '_'}>
                <div className={`org-node org-branch${drag ? ' org-drop' : ''}`} style={{ '--c': color }}
                     onClick={() => setOpen(prev => ({ ...prev, [b.key]: !prev[b.key] }))}
                     onDragOver={e => drag && d.movable && e.preventDefault()}
                     onDrop={e => { e.preventDefault(); if (drag) move(drag, b.key); setDrag(null); }}>
                  <b>{branchName(b.key)}</b>
                  <span className="org-count">{b.people.length} 人</span>
                  <span className="org-split"><i style={{ width: `${b.people.length ? ownCount / b.people.length * 100 : 0}%` }} /></span>
                  <small>{expanded ? '▲ 收起' : `▼ ${b.positions.length} 个职位`}</small>
                </div>
                {expanded && <ul>{b.positions.map(([pos, people]) => (
                  <li key={pos}>
                    <div className="org-node org-pos" style={{ '--c': color }}><b>{pos}</b><span>{people.length} 人</span></div>
                    <div className="org-people">{people.map(p => (
                      <button key={p.id} className={`org-person ${p.source_type === 'own' ? 'own' : 'ext'}${hit(p) ? ' hit' : ''}`}
                              draggable={d.movable && canMove} onDragStart={() => setDrag(p)} onDragEnd={() => setDrag(null)}
                              onClick={() => navigate(`/employees/${p.id}`)} title={`${p.emp_no} · ${p.grade || ''} ${p.languages || ''}`}>
                        <span className="org-av">{(p.name || '?').slice(0, 1)}</span>{p.name}
                      </button>
                    ))}</div>
                  </li>
                ))}</ul>}
              </li>
            );
          })}</ul>
        </li></ul>
      </div>
    </div>
  );
}
