import { useEffect, useMemo, useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import PositionSelect from './PositionSelect.jsx';

const today = () => new Date().toISOString().slice(0, 10);
const LABELS = { warehouse_transfer: '长期调仓', business_line: '业务线/合同变更', position: '调岗' };
const STATUS = { pending: '待人事确认', scheduled: '已确认待生效', executed: '已生效', rejected: '已驳回' };

export default function StaffChangeCenter({ token, user }) {
  const toast = useToast();
  const [rows, setRows] = useState([]);
  const [employees, setEmployees] = useState([]);
  const [warehouses, setWarehouses] = useState([]);
  const [busy, setBusy] = useState(false);
  const [form, setForm] = useState({ employee_id: '', change_type: 'warehouse_transfer', target_value: '', effective_date: today(), reason: '' });
  const canRequest = ['admin', 'hr', 'mgr', 'wh', 'operations_director', 'regional_manager', 'warehouse_manager'].includes(user?.role);
  const canDecide = ['admin', 'hr'].includes(user?.role);
  const lines = useMemo(() => [...new Set(warehouses.map(row => row.biz_line).filter(Boolean))], [warehouses]);

  async function reload() {
    setBusy(true);
    try {
      const [changes, people, sites] = await Promise.all([
        api('/api/v1/staff-changes', { token }),
        api('/api/v1/employees?status=active&limit=2000', { token }).catch(() => []),
        api('/api/v1/warehouses?status=active', { token }).catch(() => []),
      ]);
      setRows(Array.isArray(changes) ? changes : []);
      setEmployees(Array.isArray(people) ? people : people?.items || []);
      setWarehouses(Array.isArray(sites) ? sites : []);
    } catch (error) {
      toast(error.message || '读取调动记录失败', 'err');
    } finally { setBusy(false); }
  }
  useEffect(() => { reload(); }, [token]); // eslint-disable-line react-hooks/exhaustive-deps

  async function submit(event) {
    event.preventDefault();
    try {
      await api('/api/v1/staff-changes', {
        method: 'POST', token,
        body: { ...form, employee_id: Number(form.employee_id), target_value: form.target_value },
      });
      toast('已提交人事确认，当前人员归属保持不变');
      setForm({ ...form, employee_id: '', target_value: '', reason: '' });
      await reload();
    } catch (error) { toast(error.message || '提交失败', 'err'); }
  }

  async function decide(row, decision) {
    let note = '';
    if (decision === 'rejected') {
      note = window.prompt('请填写驳回意见') || '';
      if (!note.trim()) { toast('驳回必须填写意见', 'err'); return; }
    } else {
      note = window.prompt('确认意见（可选）') || '';
    }
    try {
      await api('/api/v1/staff-changes/' + row.id + '/decision', {
        method: 'POST', token, body: { decision, note },
      });
      toast(decision === 'approved' ? '已确认，人员归属和合同版本已更新' : '申请已驳回');
      await reload();
    } catch (error) { toast(error.message || '审批失败', 'err'); }
  }

  return (
    <section className="mz-card" style={{ padding: 16 }}>
      <div className="ab" style={{ justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
        <div>
          <strong>{canDecide ? '运营调动与合同变更确认' : '发起人员调动或合同变更'}</strong>
          <div className="tm" style={{ marginTop: 5, fontSize: 12 }}>
            长期调仓和业务线变更先进入人事确认；确认生效时更新员工归属，并保存员工事件和合同版本。
          </div>
        </div>
        <button className="mz-btn mz-btn-s" type="button" onClick={reload} disabled={busy}>刷新</button>
      </div>

      {canRequest && !canDecide && <form onSubmit={submit} className="mz-card" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit,minmax(180px,1fr))', gap: 10, padding: 14, marginTop: 14 }}>
        <label>员工<select className="fsl" required value={form.employee_id} onChange={e => setForm({ ...form, employee_id: e.target.value })}>
          <option value="">选择员工</option>{employees.map(person => <option key={person.id} value={person.id}>{person.emp_no} · {person.name}</option>)}
        </select></label>
        <label>申请类型<select className="fsl" value={form.change_type} onChange={e => setForm({ ...form, change_type: e.target.value, target_value: '' })}>
          <option value="warehouse_transfer">长期调仓</option><option value="business_line">业务线/合同变更</option><option value="position">调岗</option>
        </select></label>
        {form.change_type === 'position'
          ? <label>目标职位<PositionSelect token={token} className="fsl" required value={form.target_value} onChange={v => setForm({ ...form, target_value: v })} /></label>
          : <label>{form.change_type === 'warehouse_transfer' ? '目标仓库' : '目标业务线'}
          <select className="fsl" required value={form.target_value} onChange={e => setForm({ ...form, target_value: e.target.value })}>
            <option value="">选择目标</option>
            {form.change_type === 'warehouse_transfer'
              ? warehouses.map(site => <option key={site.code} value={site.code}>{site.code} · {site.name}</option>)
              : lines.map(line => <option key={line} value={line}>{line}</option>)}
          </select>
        </label>}
        {form.change_type === 'position' && <span className="mz-hint" style={{ gridColumn: '1 / -1' }}>人事确认后，员工档案的职位和劳动合同一起改；新职位要是对应办公室角色（人事、财务、行政、总监等），账号角色还要管理员或董事长在「账号角色确认」里确认。</span>}
        <label>生效日期<input className="fi" type="date" required min={today()} value={form.effective_date} onChange={e => setForm({ ...form, effective_date: e.target.value })} /></label>
        <label style={{ gridColumn: '1 / -1' }}>调动原因<textarea className="fi" required minLength={3} maxLength={1000} value={form.reason} onChange={e => setForm({ ...form, reason: e.target.value })} /></label>
        <div><button className="mz-btn mz-btn-primary" disabled={busy || !form.employee_id || !form.target_value}>提交人事确认</button></div>
      </form>}

      <div style={{ display: 'grid', gap: 10, marginTop: 14 }}>
        {rows.map(row => <article key={row.id} className="mz-card" style={{ padding: 14, margin: 0 }}>
          <div className="ab" style={{ justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
            <strong>{LABELS[row.change_type] || row.change_type} · {row.employee_name} ({row.emp_no})</strong>
            <span className="mz-badge">{STATUS[row.status] || row.status}</span>
          </div>
          <div style={{ marginTop: 6 }}>变更：{row.from_value || '未分配'} → {row.to_value} · 生效日 {row.effective_date}</div>
          <div className="tm" style={{ marginTop: 4 }}>发起：{row.requested_by_name} · {row.requested_at?.slice(0, 16)} · 原因：{row.reason}</div>
          {row.decided_by_name && <div className="tm" style={{ marginTop: 4 }}>确认：{row.decided_by_name} · {row.decision_note || '无审批备注'}</div>}
          {canDecide && row.status === 'pending' && <div className="ab" style={{ gap: 8, marginTop: 10 }}>
            <button className="mz-btn mz-btn-primary mz-btn-s" onClick={() => decide(row, 'approved')}>确认并执行</button>
            <button className="mz-btn mz-btn-d mz-btn-s" onClick={() => decide(row, 'rejected')}>驳回</button>
          </div>}
        </article>)}
        {!busy && rows.length === 0 && <div className="mz-empty">暂无调动或合同变更记录</div>}
      </div>
    </section>
  );
}
