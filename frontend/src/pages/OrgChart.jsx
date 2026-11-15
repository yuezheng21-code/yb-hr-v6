import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { hasPermission } from '../services/permissions.js';
import { Loading } from '../components/Spinner.jsx';
import { useToast } from '../context/ToastContext.jsx';
import { useLang } from '../context/LangContext.jsx';
import { brandCompanyName } from '../brand.js';
import DepartmentSettings from '../components/DepartmentSettings.jsx';
import DepartmentAssignments from '../components/DepartmentAssignments.jsx';
import PositionSettings from '../components/PositionSettings.jsx';
import { roleLabel } from '../i18n/uiText.js';

// Branch by: warehouse and department can be changed by dragging a person onto another branch.
// 组织层级 (services/org.py): 办公室序列 → 部门, 片区序列 → 片区, 现场序列 → 仓库; reporting line 工人 → 组长 → 驻仓经理 →
// 区域经理 → 运营总监 → CEO → 董事长, 人事 / 财务 / 行政 → CEO
const TIER_LABEL = { office: '办公室序列', region: '片区序列', site: '现场序列' };
const TIER_ORDER = { office: 0, region: 1, site: 2 };
const DIMENSIONS = {
  tier: { label: '按层级', field: '_tier', empty: '未分层级', movable: false },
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
  const [dim, setDim] = useState('tier');
  const [open, setOpen] = useState({});
  const [query, setQuery] = useState('');
  const [drag, setDrag] = useState(null);
  const [deps, setDeps] = useState(null);          // 部门主数据: { departments, can_edit, unlisted }
  const [settings, setSettings] = useState(false);
  const [appointments, setAppointments] = useState(false);
  const [positionSettings, setPositionSettings] = useState(false);
  const canMove = hasPermission(user, 'employees.write');

  const load = useCallback(async () => {
    try {
      const list = await api('/api/v1/employees?status=active&limit=5000', { token });
      setRows((list || []).map(r => ({ ...r, _tier: r.org_tier_effective ? `${TIER_LABEL[r.org_tier_effective] || r.org_tier_effective} · ${r.org_unit || ''}` : '',
                                        _tierOrder: TIER_ORDER[r.org_tier_effective] ?? 9 })));
    } catch (e) { setRows([]); toast(e.message, 'err'); }
  }, [token]);
  useEffect(() => { load(); }, [load]);
  const loadDeps = useCallback(() => api('/api/v1/org/departments', { token }).then(setDeps).catch(() => setDeps(null)), [token]);
  useEffect(() => { loadDeps(); }, [loadDeps]);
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
    const byTier = (x, y) => (x[0]?._tierOrder ?? 9) - (y[0]?._tierOrder ?? 9);
    return Object.entries(map).sort(([a, x], [b, y]) => (!a) - (!b) || (dim === 'tier' ? byTier(x, y) || a.localeCompare(b, 'zh') : y.length - x.length))
      .map(([key, people]) => {
        const positions = {};
        for (const p of people) (positions[p.position || p.grade || '未填职位'] ||= []).push(p);
        return { key, people, positions: Object.entries(positions).sort(([, x], [, y]) => y.length - x.length) };
      });
  }, [rows, d, dim]);
  // 按部门: the department tree (parent → children), people in their own department; names not in the table and
  // people without a department as extra branches at the top level
  const tree = useMemo(() => {
    if (dim !== 'department' || !deps?.departments?.length) return null;
    const listed = new Set(deps.departments.map(x => x.name));
    const people = {};
    for (const e of rows || []) (people[e.department || ''] ||= []).push(e);
    const kids = {};
    for (const x of deps.departments) (kids[x.parent_id || 0] ||= []).push(x);
    const total = x => (people[x.name] || []).length + (kids[x.id] || []).reduce((n, c) => n + total(c), 0);
    const extra = Object.keys(people).filter(k => !listed.has(k)).sort((a, b) => (!a) - (!b) || a.localeCompare(b, 'zh'));
    const acting = {};                              // 兼任 (dotted): shown in the department, not counted in it
    for (const a of deps.assignments || []) (acting[a.department_id] ||= []).push(a);
    return { people, kids, total, extra, acting, roots: kids[0] || [] };
  }, [dim, deps, rows]);
  const positionsOf = people => {
    const positions = {};
    for (const p of people) (positions[p.position || p.grade || '未填职位'] ||= []).push(p);
    return Object.entries(positions).sort(([, x], [, y]) => y.length - x.length);
  };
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
            点分支展开职位和人员，点人员打开档案{d.movable && canMove ? '；把人员拖到另一个分支即可调整其' + d.label.slice(1) : ''}。深色 = 自有员工，金色 = 第三方；分支下的细条 = 自有 / 第三方比例。{dim === 'department' && tree ? ' 虚线 = 兼任（在左下角切换身份）。' : ''}
          </div>
        </div>
        <div className="ab" style={{ gap: 8 }}>
          {Object.entries(DIMENSIONS).map(([k, v]) => (
            <button key={k} className={`mz-btn mz-btn-s${dim === k ? ' mz-btn-primary' : ''}`} onClick={() => { setDim(k); setOpen({}); }}>{v.label}</button>
          ))}
          {deps?.can_edit && <button className="mz-btn mz-btn-s" onClick={() => setSettings(true)}>部门设置</button>}
          {deps?.can_edit && <button className="mz-btn mz-btn-s" onClick={() => setPositionSettings(true)}>职位设置</button>}
          {deps && (deps.can_edit || deps.can_appoint?.length > 0 || user?.acting_options?.length > 0) &&
            <button className="mz-btn mz-btn-s" onClick={() => setAppointments(true)}>部门兼任</button>}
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
          {tree ? <ul>{[...tree.roots.map((x, i) => renderDept(x, COLORS[i % COLORS.length])),
                       ...tree.extra.map((key, i) => renderBranch(key, branchName(key), null, tree.people[key], tree.people[key].length,
                                                                 COLORS[(tree.roots.length + i) % COLORS.length], null))]}</ul> :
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
          })}</ul>}
        </li></ul>
      </div>
      {positionSettings && <PositionSettings token={token} onClose={() => { setPositionSettings(false); load(); }} />}
      {appointments && deps && <DepartmentAssignments token={token} departments={deps.departments} canAppoint={deps.can_appoint || []}
                                                      onClose={() => setAppointments(false)} onChanged={loadDeps} />}
      {settings && deps && <DepartmentSettings token={token} data={deps} onClose={() => setSettings(false)}
                                               onChanged={async () => { await loadDeps(); await load(); }} />}
    </div>
  );

  function renderPeople(people, color) {
    return positionsOf(people).map(([pos, list]) => (
      <li key={pos}>
        <div className="org-node org-pos" style={{ '--c': color }}><b>{pos}</b><span>{list.length} 人</span></div>
        <div className="org-people">{list.map(p => (
          <button key={p.id} className={`org-person ${p.source_type === 'own' ? 'own' : 'ext'}${hit(p) ? ' hit' : ''}`}
                  draggable={d.movable && canMove} onDragStart={() => setDrag(p)} onDragEnd={() => setDrag(null)}
                  onClick={() => navigate(`/employees/${p.id}`)} title={`${p.emp_no} · ${p.grade || ''} ${p.languages || ''}`}>
            <span className="org-av">{(p.name || '?').slice(0, 1)}</span>{p.name}
          </button>
        ))}</div>
      </li>
    ));
  }

  // One branch of the department tree: its own people by position, then the departments below it.
  function renderBranch(key, title, heads, people, count, color, children, acting) {
    people = people || [];
    const nodeKey = `dep:${key}`;
    const expanded = open[nodeKey] || (query && people.some(hit));
    const ownCount = people.filter(p => p.source_type === 'own').length;
    return (
      <li key={nodeKey}>
        <div className={`org-node org-branch${drag ? ' org-drop' : ''}`} style={{ '--c': color }}
             onClick={() => setOpen(prev => ({ ...prev, [nodeKey]: !prev[nodeKey] }))}
             onDragOver={e => drag && canMove && e.preventDefault()}
             onDrop={e => { e.preventDefault(); if (drag) move(drag, key); setDrag(null); }}>
          <b>{title}</b>
          {heads}
          <span className="org-count">{count} 人</span>
          <span className="org-split"><i style={{ width: `${people.length ? ownCount / people.length * 100 : 0}%` }} /></span>
          <small>{expanded ? '▲ 收起' : '▼ 展开'}</small>
          {acting?.length > 0 && <div className="org-acting">{acting.map(a => (
            <button key={a.id} className="org-person acting" title={`${roleLabel(a.role)} · ${a.end_date}`}
                    onClick={e => { e.stopPropagation(); if (a.employee_id) navigate(`/employees/${a.employee_id}`); }}>
              <span className="org-av" style={{ background: 'transparent', color: 'inherit', border: '1px dashed currentColor' }}>{(a.display_name || '?').slice(0, 1)}</span>
              {a.display_name} <em>兼任</em> <em>{roleLabel(a.role)}</em>
            </button>
          ))}</div>}
        </div>
        {(expanded || children) && <ul>{[...(expanded ? renderPeople(people, color) : []), ...(children || [])]}</ul>}
      </li>
    );
  }

  function renderDept(x, color) {
    const heads = x.head || x.co_head
      ? <small className="org-heads">{x.head && <><span>部门负责人</span> {x.head.name}</>}{x.head && x.co_head && ' · '}{x.co_head && <><span>共同负责人</span> {x.co_head.name}</>}</small>
      : <small className="org-heads mz-muted">{x.parent_id ? '由上级部门负责人统筹' : '未指定负责人'}</small>;
    const children = (tree.kids[x.id] || []).map(c => renderDept(c, color));
    return renderBranch(x.name, x.name, heads, tree.people[x.name], tree.total(x), color, children.length ? children : null,
                        tree.acting[x.id]);
  }
}
