import { useState, useEffect, useMemo } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../../services/api.js';
import { useToast } from '../../context/ToastContext.jsx';
import { Loading } from '../../components/Spinner.jsx';
import { useListTools, ListToolbar } from '../../components/ListTools.jsx';
import { ROLE_META, ROLES, initials, timeAgo } from './shared.js';
import HRAccountProvisioner from './HRAccountProvisioner.jsx';

const LANGS = [['zh', '中文'], ['en', 'English'], ['de', 'Deutsch'], ['tr', 'Türkçe'], ['ar', 'العربية'],
  ['hu', 'Magyar'], ['vi', 'Tiếng Việt'], ['pl', 'Polski']];
const BIZ_LINES = ['渊博', '579'];
const ACCOUNT_CATEGORIES = [
  ['non_employee', '非员工'],
  ['employee', '员工'],
  ['client', '甲方'],
  ['prospective_client', '潜在甲方'],
  ['supplier', '供应商'],
  ['applicant', '应聘者'],
  ['probationary_worker', '试用工'],
  ['temporary_worker', '临时工'],
  ['unassigned', '待分配'],
  ['terminated', '已离职'],
];
const PERMISSIONS = [
  ['employees.read', '查看花名册'], ['employees.write', '维护花名册'], ['employees.export', '导出花名册'],
  ['personnel.read', '查看人事档案'], ['personnel.request', '提交人事申请'],
  ['personnel.approve', '审批全部人事申请'],
  ['personnel.approve.leave', '审批请假'], ['personnel.approve.salary', '审批调薪'], ['personnel.approve.termination', '审批离职'],
  ['changes.read', '查看变更汇总'], ['changes.export', '导出变更汇总'],
];

const EMPTY = {
  username: '', display_name: '', email: '', password: '', role: 'worker', account_category: 'unassigned', manager_user_id: '', can_delegate_permissions: false, lang: 'zh',
  bound_warehouse: '', bound_supplier_id: '', bound_biz_line: '', bound_zone: '', client_warehouses: '', permissions: null, employee_id: '', is_active: true,
};

export default function Users({ token, user }) {
  const showToast = useToast();
  const [users, setUsers] = useState([]);
  const [loading, setLoading] = useState(true);
  const [q, setQ] = useState('');
  const [role, setRole] = useState('');
  const [category, setCategory] = useState('');
  const [status, setStatus] = useState('active');
  const [drawer, setDrawer] = useState(null); // { mode: 'new'|'edit', form }
  const [resetFor, setResetFor] = useState(null);   // the account whose password the admin resets (row button)
  const [resetPw, setResetPw] = useState('');
  const [warehouses, setWarehouses] = useState([]);
  const [pendingRoles, setPendingRoles] = useState({});
  const [orgMeta, setOrgMeta] = useState({ regions: [], role_tiers: {} });   // 组织层级: tiers and the region list
  const [suppliers, setSuppliers] = useState([]);
  const [employees, setEmployees] = useState([]);
  const [permissionMatrix, setPermissionMatrix] = useState(null);
  const [permissionKeys, setPermissionKeys] = useState([]);
  const [matrixDraft, setMatrixDraft] = useState(null);
  const [matrixSaving, setMatrixSaving] = useState(false);
  const [matrixOpen, setMatrixOpen] = useState(true);

  const load = () => {
    setLoading(true);
    api('/api/v1/admin/users?active_only=false&limit=1000', { token })
      .then(setUsers).catch(e => showToast(e.message, 'err')).finally(() => setLoading(false));
  };
  useEffect(() => {
    if (user?.role !== 'admin') return;
    load();
    api('/api/v1/warehouses', { token }).then(setWarehouses).catch(() => {});
    api('/api/v1/org/meta', { token }).then(setOrgMeta).catch(() => {});
    // 账号角色确认 (decision B): role changes the roster filed that wait for 管理员 / 董事长
    api('/api/v1/org/role-requests', { token }).then(d => setPendingRoles(Object.fromEntries((d.requests || []).map(r => [r.user_id, r])))).catch(() => {});
    api('/api/v1/suppliers', { token }).then(setSuppliers).catch(() => {});
    api('/api/v1/employees?limit=5000', { token }).then(setEmployees).catch(() => {});
    api('/api/v1/admin/permission-matrix', { token }).then(data => {
      setPermissionMatrix(data.matrix);
      setMatrixDraft(data.matrix);
      setPermissionKeys(data.permission_keys || []);
    }).catch(e => showToast(e.message, 'err'));
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const supName = useMemo(() => Object.fromEntries(suppliers.map(s => [s.id, s.name])), [suppliers]);
  const matrixChanged = JSON.stringify(permissionMatrix) !== JSON.stringify(matrixDraft);
  const toggleMatrixPermission = (roleName, permission) => setMatrixDraft(prev => ({
    ...prev, [roleName]: prev[roleName].includes(permission)
      ? prev[roleName].filter(value => value !== permission)
      : [...prev[roleName], permission].sort(),
  }));
  const savePermissionMatrix = async () => {
    setMatrixSaving(true);
    try {
      const result = await api('/api/v1/admin/permission-matrix', {
        method: 'PUT', token, body: { matrix: matrixDraft },
      });
      setPermissionMatrix(result.matrix);
      setMatrixDraft(result.matrix);
      showToast('角色权限矩阵已保存并立即生效');
    } catch (e) { showToast(e.message, 'err'); }
    finally { setMatrixSaving(false); }
  };
  const matrixLabel = key => {
    const known = PERMISSIONS.find(([permission]) => permission === key);
    return known ? known[1] : key.replaceAll('.', ' · ');
  };

  const employeeName = useMemo(
    () => Object.fromEntries(employees.map(e => [e.id, `${e.emp_no} · ${e.name}`])),
    [employees],
  );

  // 花名册 → 账号 (services/account_sync): linked accounts that still differ from their personnel record
  const differing = users.filter(u => (u.record_diff || []).length);
  const [onlyDiff, setOnlyDiff] = useState(false);
  const byStatus = users.filter(u => (!onlyDiff || (u.record_diff || []).length) && (status === 'all' || (status === 'active' ? u.is_active : !u.is_active)));
  const counts = ROLES.reduce((acc, r) => ({ ...acc, [r]: byStatus.filter(u => u.role === r).length }), {});
  const list = byStatus.filter(u => (!role || u.role === role) && (!category || u.account_category === category) && (!q ||
    `${u.username} ${u.display_name}`.toLowerCase().includes(q.toLowerCase())));
  const lt = useListTools(list, { date: 'created_at', warehouse: 'bound_warehouse', supplier: 'bound_supplier_id' }, token);
  const COLS = [
    { label: '用户名', value: 'username' }, { label: '姓名', value: 'display_name' }, { label: '角色', value: u => ROLE_META[u.role]?.label || u.role },
    { label: '仓库', value: u => u.bound_warehouse || u.client_warehouses }, { label: '供应商', value: u => lt.supName(u.bound_supplier_id) },
    { label: '语言', value: 'language' }, { label: '最近登录', value: 'last_login', type: 'date' }, { label: '状态', value: u => (u.is_active ? '启用' : '停用') },
    { label: '创建', value: 'created_at', type: 'date' },
  ];

  if (user?.role === 'hr') return <HRAccountProvisioner token={token} />;
  if (user?.role !== 'admin') return <div className="mz-empty">仅管理员或人事可访问</div>;

  const openNew = () => setDrawer({ mode: 'new', form: { ...EMPTY } });
  const openEdit = (u) => setDrawer({
    mode: 'edit',
    form: {
      ...EMPTY, ...u, password: '', employee_id: u.employee_id || '',
      manager_user_id: u.manager_user_id || '',
      bound_warehouse: u.bound_warehouse || '', bound_supplier_id: u.bound_supplier_id || '', bound_biz_line: u.bound_biz_line || '', bound_zone: u.bound_zone || '',
      client_warehouses: u.client_warehouses || '',
    },
  });

  const resetPassword = async () => {
    if (resetPw.length < 8) { showToast('新密码至少 8 位', 'err'); return; }
    try {
      await api(`/api/v1/admin/users/${resetFor.id}/reset-password`, { method: 'POST', token, body: { new_password: resetPw } });
      showToast(`${resetFor.display_name || resetFor.username} 的密码已重置`);
      setResetFor(null); setResetPw('');
    } catch (e) { showToast(e.message, 'err'); }
  };

  const syncAll = async () => {
    if (!window.confirm(`把 ${differing.length} 个账号按花名册同步？\n账号的姓名、邮箱、仓库改成员工档案上的；档案上空着、账号上有的（例如只在这里填过的邮箱），写进员工档案。`)) return;
    try { const r = await api('/api/v1/admin/users/follow-record', { method: 'POST', token }); showToast(`已同步 ${r.synced} 个账号`); setOnlyDiff(false); load(); }
    catch (e) { showToast(e.message, 'err'); }
  };
  const syncOne = async u => {
    try { await api(`/api/v1/admin/users/${u.id}/follow-record`, { method: 'POST', token }); showToast('已按花名册同步'); setDrawer(null); load(); }
    catch (e) { showToast(e.message, 'err'); }
  };

  const save = async () => {
    const f = drawer.form;
    const record = f.employee_id ? employees.find(employee => String(employee.id) === String(f.employee_id)) : null;
    if (record) f.display_name = record.name;   // 花名册 → 账号: a linked account's name, e-mail and warehouse are the record's
    if (!f.display_name) { showToast('请填写显示名称', 'err'); return; }
    if (f.role === 'sup' && !f.bound_supplier_id) { showToast('供应商账号必须绑定供应商', 'err'); return; }
    if (f.role === 'client' && !f.client_warehouses) { showToast('甲方账号至少选择一个仓库', 'err'); return; }
    if (f.role === 'wh' && !f.bound_warehouse && !record) { showToast('仓管账号必须绑定仓库', 'err'); return; }
    const body = {
      display_name: f.display_name, email: f.email?.trim() || null, role: f.role, account_category: f.account_category, lang: f.lang, is_active: f.is_active,
      manager_user_id: f.manager_user_id ? parseInt(f.manager_user_id) : null,
      can_delegate_permissions: !!f.can_delegate_permissions,
      bound_warehouse: f.bound_warehouse || null,
      bound_supplier_id: f.bound_supplier_id ? parseInt(f.bound_supplier_id) : null,
      bound_biz_line: f.bound_biz_line || null,
      bound_zone: f.bound_zone || null,
      client_warehouses: f.role === 'client' ? f.client_warehouses : null,
      permissions: f.permissions,
      employee_id: f.employee_id ? parseInt(f.employee_id) : null,
    };
    try {
      if (drawer.mode === 'new') {
        if (!f.username || !f.password) { showToast('用户名和密码必填', 'err'); return; }
        await api('/api/v1/admin/users', { method: 'POST', token, body: { ...body, username: f.username, password: f.password } });
        showToast('用户已创建');
      } else {
        if (f.password) body.password = f.password;
        await api(`/api/v1/admin/users/${f.id}`, { method: 'PUT', token, body });
        showToast('已保存');
      }
      setDrawer(null); load();
    } catch (e) { showToast(e.message, 'err'); }
  };

  const toggleActive = async (u) => {
    if (u.is_active && !window.confirm(`停用 ${u.display_name}？停用后无法登录。`)) return;
    try {
      if (u.is_active) await api(`/api/v1/admin/users/${u.id}`, { method: 'DELETE', token });
      else await api(`/api/v1/admin/users/${u.id}`, { method: 'PUT', token, body: { is_active: true } });
      showToast(u.is_active ? '已停用' : '已恢复'); setDrawer(null); load();
    } catch (e) { showToast(e.message, 'err'); }
  };

  const scope = (u) => {
    const parts = [];
    if (u.bound_warehouse) parts.push(`仓库 ${u.bound_warehouse}`);
    if (u.role === 'client') return u.client_warehouses ? `可见仓库 ${u.client_warehouses.split(',').join('、')}` : <span style={{ color: 'var(--og)' }}>未绑定仓库</span>;
    if (u.bound_supplier_id) parts.push(supName[u.bound_supplier_id] || `供应商 #${u.bound_supplier_id}`);
    if (u.bound_biz_line) parts.push(`业务线 ${u.bound_biz_line}`);
    if (u.bound_zone) parts.push(`区域 ${u.bound_zone}`);
    if (parts.length) return parts.join(' · ');
    if ((u.role === 'sup' || u.role === 'wh')) return <span style={{ color: 'var(--og)' }}>未绑定</span>;
    return <span className="mz-muted">全部</span>;
  };

  return (
    <div className="mz">
      <div className="mz-head">
        <div>
          <div className="mz-sub">{users.filter(u => u.is_active).length} 个启用账号 · {users.filter(u => !u.is_active).length} 个已停用</div>
        </div>
        <div className="mz-actions"><button className="mz-btn mz-btn-p" onClick={openNew}>新建用户</button></div>
      </div>

      <div className="mz-card">
        <div className="mz-row" style={{ justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
          <div>
            <div className="mz-card-t" style={{ marginBottom: 4 }}>角色权限矩阵</div>
            <div className="mz-muted">勾选角色可用功能；数据范围仍由账号的仓库、供应商、业务线和区域绑定控制。管理员权限固定。</div>
          </div>
          <div className="mz-actions">
            <button className="mz-btn" onClick={() => setMatrixOpen(v => !v)}>{matrixOpen ? '收起矩阵' : '展开矩阵'}</button>
            {matrixOpen && <button className="mz-btn" disabled={!matrixChanged || matrixSaving} onClick={() => setMatrixDraft(permissionMatrix)}>撤销</button>}
            {matrixOpen && <button className="mz-btn mz-btn-p" disabled={!matrixChanged || matrixSaving} onClick={savePermissionMatrix}>{matrixSaving ? '保存中…' : '保存权限矩阵'}</button>}
          </div>
        </div>
        {matrixOpen && (matrixDraft ? (
          <div className="mz-scroll" style={{ maxHeight: '65vh', marginTop: 14 }}>
            <table className="mz-table" style={{ minWidth: 900 }}>
              <thead><tr><th style={{ minWidth: 210 }}>功能权限</th>{ROLES.map(r => <th key={r} style={{ minWidth: 100, textAlign: 'center' }}>{ROLE_META[r]?.label || r}</th>)}</tr></thead>
              <tbody>
                {permissionKeys.map(key => (
                  <tr key={key}>
                    <td><div style={{ fontWeight: 500 }}>{matrixLabel(key)}</div><div className="mz-muted">{key}</div></td>
                    {ROLES.map(r => <td key={r} style={{ textAlign: 'center' }}>
                      {r === 'admin' ? <span className="mz-muted">固定全部</span> : (
                        <input aria-label={`${ROLE_META[r]?.label || r}：${key}`} type="checkbox"
                          checked={matrixDraft[r]?.includes(key) || false}
                          onChange={() => toggleMatrixPermission(r, key)} />
                      )}
                    </td>)}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : <Loading />)}
      </div>

      <div className="mz-card">
        <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center', marginBottom: 18 }}>
          <input className="mz-input" style={{ width: 220 }} placeholder="搜索用户名或姓名" value={q} onChange={e => setQ(e.target.value)} />
          <div className="mz-seg">
            <button className={role === '' ? 'on' : ''} onClick={() => setRole('')}>全部<em>{byStatus.length}</em></button>
            {ROLES.filter(r => counts[r]).map(r => (
              <button key={r} className={role === r ? 'on' : ''} onClick={() => setRole(r)}>{ROLE_META[r].label}<em>{counts[r]}</em></button>
            ))}
          </div>
          <select className="mz-select" style={{ width: 140 }} value={category} onChange={e => setCategory(e.target.value)}>
           <option value="">全部分类</option>
           {ACCOUNT_CATEGORIES.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
          <div className="mz-seg" style={{ marginLeft: 'auto' }}>
            {[['active', '启用'], ['inactive', '停用'], ['all', '全部']].map(([k, l]) => (
              <button key={k} className={status === k ? 'on' : ''} onClick={() => setStatus(k)}>{l}</button>
            ))}
          </div>
        </div>

        {differing.length > 0 && (
          <div className="mz-hint" style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', padding: '10px 12px', marginBottom: 12, borderRadius: 10, background: 'var(--bg3)' }}>
            <span>{`${differing.length} 个关联了员工档案的账号，姓名、邮箱、仓库或登录状态和花名册不一致。以后花名册一改，账号自动跟着改；这些是以前留下的。`}</span>
            <button className="mz-btn mz-btn-s" onClick={() => setOnlyDiff(v => !v)}>{onlyDiff ? '显示全部账号' : '只看不一致的'}</button>
            <button className="mz-btn mz-btn-s mz-btn-p" onClick={syncAll}>全部按花名册同步</button>
          </div>
        )}
        <ListToolbar lt={lt} title="用户列表" columns={COLS} token={token} dateLabel="创建日期" />
        {loading ? <Loading /> : (
          <div className="mz-scroll">
            <table className="mz-table">
              <thead><tr><th>用户</th><th>角色</th><th>分类</th><th>数据范围</th><th>关联员工</th><th>语言</th><th>最近登录</th><th>状态</th><th /></tr></thead>
              <tbody>
                {lt.rows.map(u => (
                  <tr key={u.id} style={{ cursor: 'pointer', opacity: u.is_active ? 1 : .55 }} onClick={() => openEdit(u)}>
                    <td>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
                        <div className="mz-av" style={{ background: ROLE_META[u.role]?.color || '#6a7498' }}>{initials(u.display_name)}</div>
                        <div>
                          <div style={{ fontWeight: 500 }}>{u.display_name}{u.id === user.id && <span className="mz-muted"> （我）</span>}
                            {(u.record_diff || []).length > 0 && <span className="mz-tag" style={{ marginLeft: 6, color: 'var(--og, #b26a00)' }} title={u.record_diff.map(d => `${d.label}：账号 ${d.account || '空'} / 花名册 ${d.record || '空'}`).join('\n')}>与花名册不一致</span>}</div>
                          <div className="mz-muted">{u.username}</div>
                        </div>
                      </div>
                    </td>
                    <td><span className="mz-tag"><span className="mz-dot" style={{ background: ROLE_META[u.role]?.color }} />{ROLE_META[u.role]?.label || u.role}</span></td>
                    <td>{ACCOUNT_CATEGORIES.find(([key]) => key === u.account_category)?.[1] || u.account_category || '非员工'}</td>
                    <td style={{ fontSize: 12 }}>{scope(u)}</td>
                    <td className="mz-muted">{u.employee_id ? (employeeName[u.employee_id] || `员工 #${u.employee_id}`) : '—'}</td>
                    <td className="mz-muted">{(LANGS.find(l => l[0] === u.lang) || [, u.lang])[1]}</td>
                    <td className="mz-muted">{timeAgo(u.last_login)}</td>
                    <td><span className="mz-tag"><span className="mz-dot" style={{ background: u.is_active ? 'var(--gn)' : 'var(--tx3)' }} />{u.is_active ? '启用' : '停用'}</span></td>
                    <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                      <button type="button" className="mz-link" style={{ marginRight: 10 }}
                        onClick={e => { e.stopPropagation(); setResetPw(''); setResetFor(u); }}>重置密码</button>
                      <span className="mz-link">编辑</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
            {list.length === 0 && <div className="mz-empty">没有符合条件的用户</div>}
          </div>
        )}
      </div>

      {drawer && (
        <UserDrawer
          drawer={drawer} setDrawer={setDrawer} onSave={save} onToggle={toggleActive} onSyncRecord={syncOne}
          warehouses={warehouses} suppliers={suppliers} employees={employees} users={users}
          isSelf={drawer.form.id === user.id} orgMeta={orgMeta} pendingRole={pendingRoles[drawer.form.id]}
        />
      )}
      {resetFor && (
        <div className="mz-drawer-bg" onClick={e => { if (e.target === e.currentTarget) setResetFor(null); }}>
          <div className="mz-card" style={{ maxWidth: 380, margin: '15vh auto', padding: 18 }}>
            <div style={{ fontSize: 15, fontWeight: 600, marginBottom: 4 }}>重置密码：{resetFor.display_name}</div>
            <div className="mz-muted" style={{ marginBottom: 12 }}>{resetFor.username} · 新密码 8–72 位；把它告诉本人，本人登录后可自己再改</div>
            <input className="mz-input" type="password" autoFocus value={resetPw} placeholder="新密码" onChange={e => setResetPw(e.target.value)}
              onKeyDown={e => { if (e.key === 'Enter') resetPassword(); }} style={{ width: '100%' }} />
            <div className="mz-actions" style={{ marginTop: 14, justifyContent: 'flex-end' }}>
              <button className="mz-btn" onClick={() => setResetFor(null)}>取消</button>
              <button className="mz-btn mz-btn-p" disabled={resetPw.length < 8} onClick={resetPassword}>重置密码</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function UserDrawer({ drawer, setDrawer, onSave, onToggle, onSyncRecord, warehouses, suppliers, employees, users, isSelf, orgMeta = { regions: [], role_tiers: {} }, pendingRole }) {
  const f = drawer.form;
  const isNew = drawer.mode === 'new';
  // functional update: a click that sets several fields (role + the bindings its tier drops) keeps every one of them;
  // with the form captured at render, the second set started from the old form and put the old role back
  const set = (k, v) => setDrawer(d => ({ ...d, form: { ...d.form, [k]: v } }));
  const linkedEmployee = employees.find(employee => String(employee.id) === String(f.employee_id));
  const delegatorRoles = ['hr', 'fin', 'operations_director'];
  // 部门树 (services/departments.may_lead): the same department, a department above it, or the head / co-head of one
  const tree = orgMeta.department_tree || [];
  // 角色跟着组织架构走: a role card also drops the bindings its tier does not have
  const pickRole = r => {
    set('role', r);
    const tier = orgMeta.role_tiers?.[r];
    if (tier === 'office') { set('bound_warehouse', ''); set('bound_zone', ''); }
    if (tier === 'region') set('bound_warehouse', '');
  };
  // the role the org chart expects: the head role of a department this account heads, else the role the linked
  // record's position names (services/org.role_for_position)
  const expected = (() => {
    const headed = !isNew && tree.find(d => (d.head_user_id === f.id && d.head_role) || (d.co_head_user_id === f.id && d.co_head_role));
    if (headed) return { from: 'head', what: headed.name, role: headed.head_user_id === f.id ? headed.head_role : headed.co_head_role };
    const position = (linkedEmployee?.position || '').trim();
    if (!position) return null;
    const listed = (orgMeta.positions || []).find(p => p.name === position);   // 职位表 first, then the words of an old spelling
    if (listed) return listed.role ? { from: 'position', what: position, role: listed.role } : null;
    const hit = (orgMeta.position_roles || []).find(([words]) => words.some(w => position.toUpperCase().includes(w.toUpperCase())));
    return hit ? { from: 'position', what: position, role: hit[1] } : null;
  })();
  const above = [];
  for (let d = tree.find(x => x.name === linkedEmployee?.department); d && !above.includes(d); d = tree.find(x => x.id === d.parent_id)) above.push(d);
  const headIds = new Set(above.flatMap(d => [d.head_user_id, d.co_head_user_id]).filter(Boolean));
  const managers = users.filter(account => {
    if (account.id === f.id || !account.is_active || ['client', 'sup', 'worker'].includes(account.role)) return false;
    if (!linkedEmployee?.department) return false;
    if (headIds.has(account.id)) return true;
    const managerEmployee = account.employee_id && employees.find(employee => employee.id === account.employee_id);
    if (!managerEmployee?.department) return false;
    return above.length ? above.some(d => d.name === managerEmployee.department) : managerEmployee.department === linkedEmployee.department;
  });

  return (
    <div className="mz-drawer-bg" onClick={e => { if (e.target === e.currentTarget) setDrawer(null); }}>
      <div className="mz-drawer">
        <div className="mz-drawer-h">
          <div>
            <div style={{ fontSize: 15, fontWeight: 600 }}>{isNew ? '新建用户' : f.display_name}</div>
            {!isNew && <div className="mz-muted" style={{ marginTop: 2 }}>{f.username} · 创建于 {f.created_at?.slice(0, 10)}</div>}
          </div>
          <button className="mz-link" style={{ fontSize: 18 }} onClick={() => setDrawer(null)}>×</button>
        </div>

        <div className="mz-drawer-b">
          <div className="mz-section">账号</div>
          {!isNew && (
            <div className="mz-field"><label>登录名</label>
              <div className="mz-login-ids">
                <span><small>用户名</small><b>{f.username}</b></span>
                {linkedEmployee?.emp_no && <span><small>工号</small><b>{linkedEmployee.emp_no}</b></span>}
                {f.email && <span><small>邮箱</small><b>{f.email}</b></span>}
              </div>
              <span className="mz-hint">这几个都可以登录，不分大小写；用户名建好后不能改。</span></div>
          )}
          {isNew && (
            <div className="mz-field"><label>用户名</label>
              <input className="mz-input" value={f.username} autoCapitalize="none" autoCorrect="off" spellCheck={false} maxLength={30}
                onChange={e => set('username', e.target.value.trim().toLowerCase())} autoFocus />
              <div className="mz-hint" style={{ color: f.username && !/^[a-z0-9]{3,30}$/.test(f.username) ? 'var(--rd, #c0392b)' : undefined }}>
                只用英文字母和数字（3–30 位），不要空格、横线、下划线、点；登录时不分大小写。员工也可以用工号登录，填了邮箱以后也可以用邮箱登录。</div></div>
          )}
          {linkedEmployee ? <>
            {/* 花名册 → 账号 (services/account_sync): a linked account shows the record's name, e-mail and warehouse */}
            <div className="mz-field"><label>显示名称 · 邮箱（跟着花名册）</label>
              <div className="mz-login-ids">
                <span><small>姓名</small><b>{linkedEmployee.name}</b></span>
                <span><small>邮箱</small><b>{linkedEmployee.email || (isNew && f.email) || '—'}</b></span>
              </div>
              <span className="mz-hint">关联了员工档案的账号，姓名、邮箱、仓库都以花名册为准：在员工档案里改，账号自动跟着变。</span>
              <Link className="mz-link" style={{ fontSize: 12 }} to={`/employees/${linkedEmployee.id}?tab=basic`}>打开员工档案</Link>
              {isNew && !linkedEmployee.email && <span className="mz-hint">档案上还没有邮箱：下面填的邮箱会写进员工档案。</span>}
              {isNew && !linkedEmployee.email && (
                <input className="mz-input" type="email" value={f.email || ''} onChange={e => set('email', e.target.value)} placeholder="name@example.com" style={{ marginTop: 6 }} />
              )}
            </div>
            {(f.record_diff || []).length > 0 && (
              <div className="mz-card" style={{ padding: 12, marginBottom: 12, borderColor: 'var(--og, #b26a00)' }}>
                <div style={{ fontWeight: 600, marginBottom: 6 }}>和花名册不一致</div>
                <table className="mz-table" style={{ width: '100%', fontSize: 12 }}>
                  <thead><tr><th>项目</th><th>账号上</th><th>花名册上</th><th>同步时</th></tr></thead>
                  <tbody>{f.record_diff.map(d => (
                    <tr key={d.field}>
                      <td>{d.label}</td>
                      <td style={{ wordBreak: 'break-all' }}><bdi>{d.account || '—'}</bdi></td>
                      <td style={{ wordBreak: 'break-all' }}><bdi>{d.record || '—'}</bdi></td>
                      <td>{d.action === 'to_record' ? '写进员工档案' : '账号改成花名册的'}</td>
                    </tr>
                  ))}</tbody>
                </table>
                <button className="mz-btn mz-btn-s mz-btn-p" style={{ marginTop: 8 }} onClick={() => onSyncRecord(f)}>按花名册同步</button>
              </div>
            )}
          </> : <>
          <div className="mz-field"><label>显示名称</label>
            <input className="mz-input" value={f.display_name} onChange={e => set('display_name', e.target.value)} />
          </div>
          <div className="mz-field"><label>关联邮箱（可以用来登录，也用于找回密码）</label>
            <input className="mz-input" type="email" value={f.email || ''} onChange={e => set('email', e.target.value)} placeholder="name@example.com" disabled={f.username === 'admin'} />
            <span className="mz-hint">{f.username === 'admin' ? '管理员邮箱由 Railway 变量 ADMIN_RECOVERY_EMAIL 管理。' : '密码重置链接只发送到此账号关联的邮箱。'}</span>
          </div>
          </>}
          <div className="mz-field"><label>{isNew ? '密码' : '重置密码'}</label>
            <input className="mz-input" type="password" value={f.password} placeholder={isNew ? '至少 8 位' : '留空则不修改'}
              onChange={e => set('password', e.target.value)} /></div>
          <div className="mz-field"><label>账号分类</label>
            <select className="mz-select" value={f.account_category} onChange={e => set('account_category', e.target.value)}>
              {ACCOUNT_CATEGORIES.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
            </select>
          </div>
          <div className="mz-field"><label>关联员工（用于打卡）</label>
            <select className="mz-select" value={f.employee_id || ''} onChange={e => set('employee_id', e.target.value)}>
              <option value="">不关联员工</option>
              {employees.map(employee => {
                const linkedElsewhere = users.some(u => u.id !== f.id && u.employee_id === employee.id);
                return (
                  <option key={employee.id} value={employee.id} disabled={linkedElsewhere}>
                    {employee.emp_no} · {employee.name}{employee.status !== 'active' ? '（非在职）' : ''}{linkedElsewhere ? '（已关联）' : ''}
                  </option>
                );
              })}
            </select>
            <span className="mz-hint">关联的在职员工可使用本账号登录后进行定位打卡；每个员工仅能关联一个账号。</span>
            {f.employee_id && <span className="mz-hint">在职状态也跟着花名册：离职执行时登录自动关闭（离职审批时可选保留，用来看工资条），重新签合同回来时自动恢复。下面的「停用账号」只是临时锁定登录。</span>}
          </div>

          <div className="mz-section">角色</div>
          <div className="mz-roles">
            {ROLES.map(r => (
              <button key={r} type="button" className={`mz-role ${f.role === r ? 'on' : ''}`} disabled={isSelf && r !== 'admin'}
                onClick={() => pickRole(r)}>
                <span className="mz-tag" style={{ color: 'inherit' }}><span className="mz-dot" style={{ background: ROLE_META[r].color }} />{ROLE_META[r].label}</span>
                <small>{ROLE_META[r].desc}</small>
              </button>
            ))}
          </div>
          {pendingRole && (
            <div className="mz-hint" style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', color: 'var(--warn, #b7791f)' }}>
              <span>待确认</span><b>{ROLE_META[pendingRole.to_role]?.label || pendingRole.to_role}</b>
              <span>{pendingRole.reason}</span>
              <a className="mz-link" href="/role-confirm">账号角色确认</a>
            </div>
          )}
          {expected && expected.role !== f.role && !pendingRole && (
            <div className="mz-hint" style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
              <span>{expected.from === 'head' ? '组织架构：负责' : '档案职位'}</span><b>{expected.what}</b>
              <span>→</span><b>{ROLE_META[expected.role]?.label || expected.role}</b>
              <button type="button" className="mz-btn mz-btn-s" onClick={() => pickRole(expected.role)}>改成这个角色</button>
            </div>
          )}

          <div className="mz-section">组织关系与权限委派</div>
          <div className="mz-field"><label>直属负责人</label>
            <select className="mz-select" value={f.manager_user_id || ''} onChange={e => set('manager_user_id', e.target.value)} disabled={!linkedEmployee}>
              <option value="">无直属负责人</option>
              {managers.map(account => <option key={account.id} value={account.id}>{account.display_name} · {account.role}</option>)}
            </select>
            <span className="mz-hint">仅显示员工所在部门或上级部门的内部管理账号，以及这些部门的负责人；员工没有部门时不能设直属负责人。</span>
          </div>
          {delegatorRoles.includes(f.role) && (() => {
            // the server's rule (routers/admin._validate_user_org_settings): an active linked record with a department,
            // or the account heads a department (部门设置)
            const headsDepartment = !isNew && tree.some(d => d.head_user_id === f.id || d.co_head_user_id === f.id);
            const allowed = (linkedEmployee?.status === 'active' && !!linkedEmployee.department) || headsDepartment;
            return <>
              <label className="mz-switch">指定为本部门权限负责人
                <input type="checkbox" checked={!!f.can_delegate_permissions} disabled={!allowed && !f.can_delegate_permissions}
                  onChange={e => set('can_delegate_permissions', e.target.checked)} />
              </label>
              <span className="mz-hint">勾选后，这个账号在「部门员工权限」页面可以给直属下属（本部门及下级部门）临时开通低风险权限（培训记录、管理报表、人员申请），最长 180 天；不能开通高风险权限，也不能扩大数据范围。</span>
              {!allowed && <span className="mz-hint" style={{ color: 'var(--rd, #c0392b)' }}>现在不能勾选：要先关联一个填了部门的在职员工档案（在 员工花名册 里填部门），或在 组织架构图 › 部门设置 里把这个账号设为某个部门的负责人。</span>}
            </>;
          })()}

          <div className="mz-section">数据范围</div>
          {(() => {
            const tier = orgMeta.role_tiers?.[f.role];
            const text = { office: '办公室序列：属于公司和部门，没有片区和仓库归属（全公司按权限看）；在办公室打卡点打卡，或记居家办公 / 出差。',
              region: '片区序列：只归属片区（绑定片区或片区任命），不归属仓库；本片区的仓库都算他自己的地点（外勤）。',
              site: '现场序列：归属仓库（绑定仓库或驻场任命）。' }[tier];
            return text ? <span className="mz-hint">{text}</span> : null;
          })()}
          {f.role !== 'client' && !['office', 'region'].includes(orgMeta.role_tiers?.[f.role]) && linkedEmployee && (
            ['warehouse_manager', 'team_leader', 'wh'].includes(f.role) || f.bound_warehouse ? (
              <div className="mz-field"><label>绑定仓库（跟着花名册的主仓库）</label>
                <div className="mz-login-ids"><span><small>主仓库</small><b>{linkedEmployee.primary_warehouse || '—'}</b></span></div>
                <span className="mz-hint">在员工档案里改主仓库，或走人员变动单「调仓」；账号自动跟着变。</span></div>
            ) : (
              <div className="mz-field"><label>仓库（花名册）</label>
                <div className="mz-login-ids"><span><small>主仓库</small><b>{linkedEmployee.primary_warehouse || '—'}</b></span></div>
                <span className="mz-hint">工人账号不绑定仓库：按花名册的主仓库和次仓库打卡、派工。</span></div>
            )
          )}
          {f.role !== 'client' && !['office', 'region'].includes(orgMeta.role_tiers?.[f.role]) && !linkedEmployee && (
            <div className="mz-field"><label>绑定仓库{f.role === 'wh' ? '（必填）' : ''}</label>
              <select className="mz-select" value={f.bound_warehouse} onChange={e => set('bound_warehouse', e.target.value)}>
                <option value="">不限</option>
                {warehouses.map(w => <option key={w.code} value={w.code}>{w.code} · {w.name}</option>)}
              </select></div>
          )}
          {f.role === 'client' && (
            <div className="mz-field"><label>可见仓库（必选，可多选）</label>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                {warehouses.map(w => {
                  const sel = (f.client_warehouses || '').split(',').filter(Boolean);
                  const on = sel.includes(w.code);
                  return (
                    <button key={w.code} type="button" className={`mz-role ${on ? 'on' : ''}`} style={{ padding: '6px 10px' }}
                      onClick={() => set('client_warehouses', (on ? sel.filter(c => c !== w.code) : [...sel, w.code]).join(','))}>
                      {w.code}<small>{w.name}</small>
                    </button>
                  );
                })}
              </div>
              <span className="mz-hint">甲方只能看到所选仓库已确认的作业汇总，看不到员工个人信息、工资和供应商成本。</span>
            </div>
          )}
          {f.role !== 'client' && (
            <div className="mz-field"><label>绑定供应商{f.role === 'sup' ? '（必填）' : ''}</label>
              <select className="mz-select" value={f.bound_supplier_id} onChange={e => set('bound_supplier_id', e.target.value)}>
                <option value="">不限</option>
                {suppliers.map(s => <option key={s.id} value={s.id}>{s.code} · {s.name}</option>)}
              </select></div>
          )}
          {f.role !== 'client' && (
            <div className="mz-field"><label>业务线</label>
              <select className="mz-select" value={f.bound_biz_line} onChange={e => set('bound_biz_line', e.target.value)}>
                <option value="">不限</option>
                {BIZ_LINES.map(b => <option key={b} value={b}>{b}</option>)}
              </select></div>
          )}
          {f.role !== 'client' && orgMeta.role_tiers?.[f.role] !== 'office' && (
            <div className="mz-field"><label>绑定片区</label>
              <select className="mz-select" value={f.bound_zone} onChange={e => set('bound_zone', e.target.value)}>
                <option value="">不限</option>
                {(orgMeta.regions?.length ? orgMeta.regions : [...new Set(warehouses.map(w => w.zone).filter(Boolean))])
                  .map(zone => <option key={zone} value={zone}>{zone}</option>)}
              </select><span className="mz-hint">片区从「系统设置 › 片区」的列表里选；片区范围会与仓库、供应商和业务线范围同时生效。</span></div>
          )}
          <div className="mz-section">权限矩阵</div>
          <span className="mz-hint">未自定义时使用该角色的默认权限；勾选后仅授予所选权限。</span>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 8 }}>
            {PERMISSIONS.map(([key, label]) => {
              const selected = f.permissions || [];
              const on = selected.includes(key);
              return <button key={key} type="button" className={`mz-role ${on ? 'on' : ''}`} style={{ padding: '6px 10px' }}
                onClick={() => set('permissions', (on ? selected.filter(x => x !== key) : [...selected, key]))}>{label}</button>;
            })}
          </div>
          {f.permissions && <button type="button" className="mz-link" style={{ marginTop: 8 }} onClick={() => set('permissions', null)}>恢复角色默认权限</button>}
          {f.role !== 'wh' && f.role !== 'sup' && f.role !== 'client' && !f.bound_warehouse && !f.bound_supplier_id && (
            <span className="mz-hint">{f.role === 'worker' ? '工人只能看到自己的数据。' : '该角色默认可查看全部仓库与供应商数据。'}</span>
          )}

          <div className="mz-section">偏好</div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
            <div className="mz-field"><label>界面语言</label>
              <select className="mz-select" value={f.lang} onChange={e => set('lang', e.target.value)}>
                {LANGS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
              </select></div>
          </div>

          {isNew && (
            <label className="mz-switch">启用账号
              <input type="checkbox" checked={f.is_active} onChange={e => set('is_active', e.target.checked)} /></label>
          )}
        </div>

        <div className="mz-drawer-f">
          {!isNew && !isSelf && (
            <button className={`mz-btn ${f.is_active ? 'mz-btn-d' : ''}`} style={{ marginRight: 'auto' }} onClick={() => onToggle(f)}>
              {f.is_active ? '停用账号' : '恢复账号'}
            </button>
          )}
          <button className="mz-btn" onClick={() => setDrawer(null)}>取消</button>
          <button className="mz-btn mz-btn-p" onClick={onSave}>{isNew ? '创建' : '保存'}</button>
        </div>
      </div>
    </div>
  );
}
