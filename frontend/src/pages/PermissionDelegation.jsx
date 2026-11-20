import { useEffect, useMemo, useState } from 'react';
import { ShieldCheck, UserRoundCog } from 'lucide-react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';

const LABELS = {
  'management.report.read': '查看部门周报和月报',
  'management.report.write': '编辑部门周报和月报',
  'management.report.feedback': '提交工作反馈',
  'hr.training.read': '查看培训记录',
  'hr.training.write': '维护培训记录',
  'personnel.request': '提交人事申请',
};

function defaultExpiry() {
  const date = new Date();
  date.setDate(date.getDate() + 30);
  return date.toISOString().slice(0, 10);
}

export default function PermissionDelegation({ token, user }) {
  const toast = useToast();
  const [data, setData] = useState(null);
  const [selectedId, setSelectedId] = useState('');
  const [selectedPermissions, setSelectedPermissions] = useState([]);
  const [expiresAt, setExpiresAt] = useState(defaultExpiry());
  const [reason, setReason] = useState('');
  const [loading, setLoading] = useState(true);
  const [refused, setRefused] = useState(false);
  const [saving, setSaving] = useState(false);
  const selectedUser = useMemo(() => data?.users?.find(item => String(item.id) === String(selectedId)), [data, selectedId]);

  const load = async () => {
    setLoading(true);
    try {
      const result = await api('/api/v1/permission-delegation', { token });
      setData(result);
      setSelectedId(current => result.users.some(item => String(item.id) === String(current)) ? current : String(result.users[0]?.id || ''));
    } catch (error) {
      // refused = this account is not the permission owner of a department: said on the page, not as a failure
      if (error?.status === 403) setRefused(true); else toast(error.message, 'err');
    } finally { setLoading(false); }
  };

  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!selectedUser) { setSelectedPermissions([]); return; }
    setSelectedPermissions(selectedUser.permissions.map(row => row.permission));
    setExpiresAt(defaultExpiry());
    setReason('');
  }, [selectedUser?.id]);

  const toggle = permission => setSelectedPermissions(current => current.includes(permission)
    ? current.filter(value => value !== permission) : [...current, permission]);

  const save = async () => {
    if (!selectedUser) return;
    setSaving(true);
    try {
      await api(`/api/v1/permission-delegation/${selectedUser.id}`, {
        method: 'PUT', token,
        body: { permissions: selectedPermissions, expires_at: expiresAt, reason },
      });
      toast('个人权限已更新');
      await load();
    } catch (error) { toast(error.message, 'err'); }
    finally { setSaving(false); }
  };

  if (loading && !data) return <div className="mz-empty">正在加载…</div>;
  if (refused) return <div className="mz-empty">这个页面给各部门的权限负责人用。你的账号没有被指定为部门权限负责人，所以这里没有内容；需要的话请管理员在「用户管理」里指定。</div>;
  if (!data) return <div className="mz-empty">无法读取权限范围，请联系系统管理员。</div>;

  return (
    <div className="mz">
      <div className="mz-head">
        <div>
          <div className="mz-card-t">部门员工权限</div>
          <div className="mz-muted">{data.department} · 仅限你的有效管理树 · 权限最长 180 天</div>
        </div>
      </div>
      <div className="mz-card pd-grid" style={{ display: 'grid', gridTemplateColumns: 'minmax(220px, 0.8fr) minmax(320px, 1.2fr)', gap: 18 }}>
        <div>
          <div className="mz-section">可管理员工</div>
          {data.users.length === 0 ? <div className="mz-empty">当前没有已关联、在你的部门或下级部门的在职下属。请联系管理员维护员工账号和直属负责人关系。</div> : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              {data.users.map(item => (
                <button key={item.id} type="button" className={`mz-role ${String(item.id) === String(selectedId) ? 'on' : ''}`}
                  onClick={() => setSelectedId(String(item.id))} style={{ textAlign: 'left' }}>
                  <span style={{ display: 'flex', gap: 8, alignItems: 'center' }}><UserRoundCog size={15} />{item.display_name}</span>
                  <small>{item.emp_no} · {item.role} · {item.permissions.length} 项临时授权</small>
                </button>
              ))}
            </div>
          )}
        </div>
        <div>
          <div className="mz-section">{selectedUser ? `为 ${selectedUser.display_name} 设定权限` : '选择员工'}</div>
          {selectedUser && <>
            <div className="mz-hint" style={{ marginBottom: 10 }}>在员工本身岗位权限之外，临时增加你拥有的低风险权限（周报/通告、培训、人事申请），到期自动失效；数据范围仍由员工岗位、部门和仓库绑定决定。取消勾选会撤销你此前授予的权限。</div>
            <div style={{ display: 'grid', gap: 8 }}>
              {data.permission_keys.map(permission => (
                <label key={permission} className="mz-switch" style={{ justifyContent: 'flex-start', gap: 10 }}>
                  <input type="checkbox" checked={selectedPermissions.includes(permission)} onChange={() => toggle(permission)} />
                  <span>{LABELS[permission] || permission}</span>
                </label>
              ))}
              {data.permission_keys.length === 0 && <div className="mz-empty">你的岗位没有可委派权限。</div>}
            </div>
            <div className="mz-field" style={{ marginTop: 14 }}><label>有效至</label>
              <input className="mz-input" type="date" min={defaultExpiry()} value={expiresAt} onChange={event => setExpiresAt(event.target.value)} />
            </div>
            <div className="mz-field"><label>授权原因（必填）</label>
              <input className="mz-input" value={reason} maxLength={300} onChange={event => setReason(event.target.value)} placeholder="例如：承担本月培训记录维护" />
            </div>
            <button className="mz-btn mz-btn-p" type="button" disabled={saving || data.permission_keys.length === 0} onClick={save}>
              <ShieldCheck size={15} style={{ verticalAlign: 'middle', marginRight: 6 }} />{saving ? '保存中…' : '保存权限'}
            </button>
          </>}
        </div>
      </div>
    </div>
  );
}
