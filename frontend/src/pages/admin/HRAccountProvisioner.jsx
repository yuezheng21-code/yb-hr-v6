import { useEffect, useMemo, useState } from 'react';
import { Copy, RefreshCw, UserPlus } from 'lucide-react';
import { api } from '../../services/api.js';
import { useToast } from '../../context/ToastContext.jsx';

const PASSWORD_CHARS = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789';

function generatePassword() {
  const values = new Uint8Array(18);
  window.crypto.getRandomValues(values);
  return Array.from(values, value => PASSWORD_CHARS[value % PASSWORD_CHARS.length]).join('');
}

export default function HRAccountProvisioner({ token }) {
  const showToast = useToast();
  const [employees, setEmployees] = useState([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [created, setCreated] = useState(null);
  const [passwordVisible, setPasswordVisible] = useState(false);
  const [form, setForm] = useState(() => ({
    employee_id: '', username: '', display_name: '', email: '',
    account_category: 'temporary_worker', password: generatePassword(),
  }));

  useEffect(() => {
    api('/api/v1/admin/users/employee-options', { token })
      .then(setEmployees)
      .catch(error => showToast(error.message, 'err'))
      .finally(() => setLoading(false));
  }, [token, showToast]);

  const availableEmployees = useMemo(() => employees, [employees]);
  const chooseEmployee = value => {
    const employee = availableEmployees.find(item => String(item.id) === value);
    // letters and digits only (services/login_id): the 工号 without its dashes, YB-2026-012 → yb2026012
    const suggestedUsername = employee?.emp_no
      ? employee.emp_no.toLowerCase().replace(/[^a-z0-9]/g, '').slice(0, 30)
      : '';
    setCreated(null);
    setForm(current => ({
      ...current,
      employee_id: value,
      display_name: employee?.name || current.display_name,
      username: employee ? suggestedUsername : current.username,
    }));
  };

  const copy = async value => {
    try {
      await navigator.clipboard.writeText(value);
      showToast('已复制');
    } catch {
      showToast('复制失败，请手动选择并复制', 'err');
    }
  };

  const createAccount = async event => {
    event.preventDefault();
    if (!form.employee_id) return showToast('请先选择已建立的人事档案', 'err');
    if (!form.username.trim() || !form.display_name.trim()) return showToast('请填写登录账号和姓名', 'err');
    if (form.password.length < 12 || new TextEncoder().encode(form.password).length > 72) {
      return showToast('密码需为 12 位以上，且不超过 72 个 UTF-8 字节', 'err');
    }
    setSaving(true);
    setCreated(null);
    try {
      const result = await api('/api/v1/admin/users', {
        method: 'POST',
        token,
        body: {
          username: form.username.trim(),
          display_name: form.display_name.trim(),
          email: form.email.trim() || null,
          password: form.password,
          role: 'worker',
          account_category: form.account_category,
          employee_id: Number(form.employee_id),
        },
      });
      setCreated({ username: result.username || form.username.trim(), display_name: form.display_name.trim(), password: form.password });
      setForm(current => ({ ...current, password: '' }));
      showToast('员工登录账号已创建');
    } catch (error) {
      showToast(error.message, 'err');
    } finally {
      setSaving(false);
    }
  };

  return <div className="mz">
    <div className="mz-head">
      <div>
        <div className="mz-title">员工登录账号</div>
        <div className="mz-sub">从在职人事档案建立员工或临时工账号；账号固定为员工权限，并自动绑定员工与主仓。</div>
      </div>
    </div>

    {created && <div className="mz-card" style={{ borderColor: 'var(--gn)', marginBottom: 14 }}>
      <div className="mz-card-t">账号已创建 · 请安全交付初始密码</div>
      <div className="mz-muted" style={{ margin: '6px 0 12px' }}>{created.display_name} · {created.username} · 初始密码只在此次页面中显示</div>
      <div className="mz-row" style={{ alignItems: 'end' }}>
        <label className="mz-field" style={{ flex: 1 }}><span>初始密码</span><input className="mz-input" readOnly value={created.password} /></label>
        <button className="mz-btn mz-btn-p" type="button" onClick={() => copy(created.password)}><Copy size={15} />复制密码</button>
        <button className="mz-btn" type="button" onClick={() => setCreated(null)}>关闭</button>
      </div>
    </div>}

    <form className="mz-card" onSubmit={createAccount}>
      <div className="mz-card-t" style={{ display: 'flex', alignItems: 'center', gap: 8 }}><UserPlus size={17} />创建员工账号</div>
      <div className="mz-grid mz-g2" style={{ marginTop: 12 }}>
        <label className="mz-field"><span>关联在职员工 *</span>
          <select className="mz-select" value={form.employee_id} onChange={event => chooseEmployee(event.target.value)} disabled={loading}>
            <option value="">{loading ? '正在读取员工档案…' : '选择员工档案'}</option>
            {availableEmployees.map(employee => <option key={employee.id} value={employee.id}>{employee.emp_no} · {employee.name} · {employee.primary_warehouse || '未分配仓库'}</option>)}
          </select>
        </label>
        <label className="mz-field"><span>账号类型 *</span>
          <select className="mz-select" value={form.account_category} onChange={event => { setCreated(null); setForm({ ...form, account_category: event.target.value }); }}>
            <option value="temporary_worker">临时工</option>
            <option value="probationary_worker">试用工</option>
            <option value="employee">正式员工</option>
          </select>
        </label>
        <label className="mz-field"><span>登录账号 *</span><input className="mz-input" autoComplete="off" autoCapitalize="none" autoCorrect="off" spellCheck={false} maxLength={30} value={form.username} onChange={event => { setCreated(null); setForm({ ...form, username: event.target.value.trim().toLowerCase() }); }} placeholder="选择员工后自动建议，可修改" /><small className="mz-muted">只用字母和数字（3–30 位）；员工也可以用工号或邮箱登录</small></label>
        <label className="mz-field"><span>显示姓名 *</span><input className="mz-input" maxLength={100} value={form.display_name} onChange={event => setForm({ ...form, display_name: event.target.value })} /></label>
        <label className="mz-field"><span>关联邮箱（可选）</span><input className="mz-input" type="email" autoComplete="email" value={form.email} onChange={event => setForm({ ...form, email: event.target.value })} placeholder="用于密码找回" /></label>
        <label className="mz-field"><span>初始登录密码 *</span>
          <div style={{ display: 'flex', gap: 6 }}>
            <input className="mz-input" type={passwordVisible ? 'text' : 'password'} autoComplete="new-password" minLength={12} value={form.password} onChange={event => { setCreated(null); setForm({ ...form, password: event.target.value }); }} />
            <button className="mz-btn" type="button" title="生成安全临时密码" onClick={() => { setCreated(null); setForm({ ...form, password: generatePassword() }); }}><RefreshCw size={15} />生成</button>
          </div>
          <button className="mz-link" type="button" style={{ marginTop: 5 }} onClick={() => setPasswordVisible(value => !value)}>{passwordVisible ? '隐藏密码' : '显示密码'}</button>
        </label>
      </div>
      <div className="mz-muted" style={{ margin: '10px 0 14px' }}>
        临时工和试用工账号关联现有员工档案，不会自动创建空白员工记录。员工档案需先建立并处于在职状态。账号只授予员工端权限，密码按 bcrypt 哈希保存。
      </div>
      <button className="mz-btn mz-btn-p" type="submit" disabled={saving || loading || !availableEmployees.length}>
        {saving ? '正在创建…' : '创建并显示一次初始密码'}
      </button>
      {!loading && availableEmployees.length === 0 && <span className="mz-muted" style={{ marginLeft: 10 }}>目前没有未关联登录账号的在职员工档案。</span>}
    </form>
  </div>;
}
