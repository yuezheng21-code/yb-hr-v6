import { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { flushOfflineQueue, listOfflineRequests, offlineQueueChangeEvent } from '../services/offlineQueue.js';
import { useToast } from '../context/ToastContext.jsx';
import { ArrowLeft, CheckCircle2, Clock3, HardHat, LogOut, QrCode, ScanLine } from 'lucide-react';

const localDate = () => {
  const now = new Date();
  return [now.getFullYear(), String(now.getMonth() + 1).padStart(2, '0'), String(now.getDate()).padStart(2, '0')].join('-');
};
const nowTime = () => {
  const now = new Date();
  return [String(now.getHours()).padStart(2, '0'), String(now.getMinutes()).padStart(2, '0')].join(':');
};
const ALLOWED = ['admin', 'hr', 'mgr', 'wh'];

export default function WarehouseTerminal({ token, user, onLogout, onBack }) {
  const navigate = useNavigate();
  const showToast = useToast();
  const [tab, setTab] = useState('piece');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [offlinePending, setOfflinePending] = useState(0);
  const [offlineFailure, setOfflineFailure] = useState('');
  const [online, setOnline] = useState(typeof navigator === 'undefined' ? true : navigator.onLine);
  const [warehouse, setWarehouse] = useState(user?.bound_warehouse || '');
  const [badge, setBadge] = useState('');
  const [opCode, setOpCode] = useState('');
  const [qty, setQty] = useState('');
  const [refNo, setRefNo] = useState('');
  const [recent, setRecent] = useState([]);
  const [employees, setEmployees] = useState([]);
  const [clockMatch, setClockMatch] = useState(null);
  const [operationTypes, setOperationTypes] = useState([]);
  const [employeeQuery, setEmployeeQuery] = useState('');
  const [form, setForm] = useState({
    employee_id: '', work_date: localDate(), start_time: '', end_time: '',
    break_minutes: 0, settlement_type: 'hourly', notes: '',
  });
  const badgeRef = useRef(null);

  useEffect(() => {
    if (!user?.username) return;
    let active = true;
    const refresh = async () => {
      try {
        const entries = await listOfflineRequests(user.username);
        if (active) {
          setOfflinePending(entries.length);
          setOfflineFailure(entries.find(item => item.lastError)?.lastError || '');
        }
      } catch { if (active) setOfflineFailure('无法读取本地暂存'); }
    };
    const sync = async () => {
      setOnline(navigator.onLine);
      if (!navigator.onLine) return refresh();
      try {
        const result = await flushOfflineQueue({ token, username: user.username });
        if (result.sent > 0) showToast(`网络恢复，已同步 ${result.sent} 条现场记录`);
      } catch { /* keep queued items for the next retry */ }
      await refresh();
    };
    const onQueueChange = () => refresh();
    const onOnline = () => sync();
    const onOffline = () => setOnline(false);
    window.addEventListener(offlineQueueChangeEvent(), onQueueChange);
    window.addEventListener('online', onOnline);
    window.addEventListener('offline', onOffline);
    const retryTimer = window.setInterval(() => { if (navigator.onLine) sync(); }, 30000);
    refresh();
    if (navigator.onLine) sync();
    return () => {
      active = false;
      window.removeEventListener(offlineQueueChangeEvent(), onQueueChange);
      window.removeEventListener('online', onOnline);
      window.removeEventListener('offline', onOffline);
      window.clearInterval(retryTimer);
    };
  }, [token, user?.username]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    api('/api/v1/employees?status=active&limit=1000', { token })
      .then(setEmployees)
      .catch(e => setError(e.message));
    api('/api/v1/ops/types?active_only=true', { token })
      .then(setOperationTypes)
      .catch(e => setError(e.message));
  }, [token]);

  useEffect(() => {
    if (tab !== 'time' || !form.employee_id || !form.work_date) {
      setClockMatch(null);
      return;
    }
    let active = true;
    setClockMatch({ loading: true, events: [] });
    const query = new URLSearchParams({
      date_from: form.work_date,
      date_to: form.work_date,
      employee_id: String(form.employee_id),
      limit: '1000',
    });
    api('/api/v1/clock/records?' + query.toString(), { token })
      .then(rows => {
        if (!active) return;
        const events = (rows || []).filter(row => row.work_date === form.work_date)
          .sort((a, b) => a.id - b.id);
        const singleShift = events.length === 2 && events[0].clock_type === 'in' && events[1].clock_type === 'out';
        if (singleShift) {
          setForm(current => current.employee_id === form.employee_id && current.work_date === form.work_date
            ? { ...current, start_time: events[0].clock_time.slice(0, 5), end_time: events[1].clock_time.slice(0, 5) }
            : current);
        }
        setClockMatch({ loading: false, events, singleShift });
      })
      .catch(error => {
        if (active) setClockMatch({ loading: false, events: [], error: error.message });
      });
    return () => { active = false; };
  }, [tab, form.employee_id, form.work_date, token]);

  useEffect(() => {
    if (tab === 'piece') badgeRef.current?.focus();
  }, [tab]);

  const scopedEmployees = useMemo(() => {
    const q = employeeQuery.trim().toLowerCase();
    return employees.filter(employee => {
      const secondary = employee.secondary_warehouses;
      let extra = [];
      try {
        const parsed = Array.isArray(secondary) ? secondary : JSON.parse(secondary || '[]');
        extra = Array.isArray(parsed) ? parsed : typeof parsed === 'string' ? parsed.split(',') : [];
      } catch { extra = String(secondary || '').split(','); }
      const assigned = [employee.primary_warehouse, ...extra].filter(Boolean).map(value => String(value).trim().toUpperCase());
      const inWarehouse = !warehouse || assigned.includes(warehouse.toUpperCase());
      const matches = !q || (employee.name + ' ' + employee.emp_no).toLowerCase().includes(q);
      return inWarehouse && matches;
    }).slice(0, 20);
  }, [employees, employeeQuery, warehouse]);

  const submitPiece = async (event) => {
    event.preventDefault();
    if (!badge.trim() || !opCode.trim() || !(Number(qty) > 0)) {
      showToast('请扫描工牌、作业条码并填写有效数量', 'err');
      return;
    }
    setBusy(true);
    try {
      const result = await api('/api/v1/ops/station', {
        method: 'POST', token, idempotencyKey: crypto.randomUUID(), queueOnNetworkError: true, username: user.username,
        body: { badge: badge.trim(), op_code: opCode.trim(), qty: Number(qty), ref_no: refNo.trim() || null, warehouse_code: warehouse || null, work_date: localDate() },
      });
      if (result?.queued) {
        setBadge(''); setQty(''); setRefNo('');
        showToast('网络中断，计件记录已暂存在本机；联网后自动补交');
        return;
      }
      setRecent(items => [{ id: result.op_no + Date.now(), label: result.emp_name + ' · ' + result.op_name, qty: result.qty, op_no: result.op_no, time: nowTime() }, ...items].slice(0, 8));
      setBadge('');
      setQty('');
      setRefNo('');
      showToast('计件记录已保存，等待后续核验');
      badgeRef.current?.focus();
    } catch (e) {
      showToast(e.message, 'err');
    } finally {
      setBusy(false);
    }
  };

  const submitTime = async (event) => {
    event.preventDefault();
    if (!form.employee_id || !form.work_date || !form.start_time || !form.end_time) {
      showToast('请填写员工、日期、开始和结束时间', 'err');
      return;
    }
    if (clockMatch?.loading) {
      showToast('请等待个人打卡记录读取完成后再提交', 'err');
      return;
    }
    if (!clockMatch?.singleShift && !String(form.notes || '').trim()) {
      showToast('未检测到一组完整打卡，请在备注中说明漏打卡或异常原因', 'err');
      return;
    }
    if (form.end_time === form.start_time) {
      showToast('开始和结束时间不能相同', 'err');
      return;
    }
    const startMinutes = Number(form.start_time.slice(0, 2)) * 60 + Number(form.start_time.slice(3, 5));
    const endMinutes = Number(form.end_time.slice(0, 2)) * 60 + Number(form.end_time.slice(3, 5));
    const durationMinutes = endMinutes > startMinutes ? endMinutes - startMinutes : endMinutes - startMinutes + 1440;
    if (Number(form.break_minutes) < 0 || Number(form.break_minutes) > durationMinutes) {
      showToast('休息分钟需在 0 与班次总时长之间', 'err');
      return;
    }
    const selectedEmployee = employees.find(item => item.id === Number(form.employee_id));
    const timeWarehouse = String(warehouse || selectedEmployee?.primary_warehouse || '').trim().toUpperCase();
    if (!timeWarehouse) {
      showToast('请先设置仓库代码', 'err');
      return;
    }
    setBusy(true);
    try {
      const result = await api('/api/v1/timesheets', {
        method: 'POST', token, idempotencyKey: crypto.randomUUID(), queueOnNetworkError: true, username: user.username,
        body: {
          employee_id: Number(form.employee_id),
          work_date: form.work_date,
          warehouse_code: timeWarehouse,
          start_time: form.start_time,
          end_time: form.end_time,
          hours: 0,
          break_minutes: Number(form.break_minutes) || 0,
          settlement_type: form.settlement_type,
          notes: '仓库终端录入人：' + (user?.display_name || '未识别') + '；待员工与甲方核验' + ((form.notes || '').trim() ? '；' + form.notes.trim() : ''),
        },
      });
      if (result?.queued) {
        setForm(current => ({ ...current, employee_id: '', start_time: '', end_time: '', break_minutes: 0, notes: '' }));
        setEmployeeQuery('');
        showToast('网络中断，工时草稿已暂存在本机；联网后自动补交');
        return;
      }
      showToast('工时草稿 ' + result.ts_no + ' 已保存，尚未完成三方核验');
      setForm(current => ({ ...current, employee_id: '', start_time: '', end_time: '', break_minutes: 0, notes: '' }));
      setEmployeeQuery('');
    } catch (e) {
      showToast(e.message, 'err');
    } finally {
      setBusy(false);
    }
  };

  if (!ALLOWED.includes(user?.role)) {
    return <div style={{ minHeight: '100dvh', display: 'grid', placeItems: 'center', padding: 24, color: 'var(--tx)' }}>
      <div className="alert alert-rd">此入口仅供授权的仓库和运营人员使用。<button className="b bgh" onClick={() => navigate('/')}>返回</button></div>
    </div>;
  }

  const fieldStyle = { minHeight: 46, fontSize: 15, padding: '10px 12px' };
  const tabButton = (key, label, Icon) => {
    const active = tab === key;
    return <button type="button" className="warehouse-terminal-tab" onClick={() => setTab(key)} style={{
      minHeight: 46, borderRadius: 12, padding: '0 16px', display: 'flex', alignItems: 'center', gap: 8,
      border: '1px solid ' + (active ? 'var(--ac)' : 'var(--bd)'), color: active ? 'var(--ac)' : 'var(--tx2)',
      background: active ? 'color-mix(in srgb, var(--ac) 10%, var(--bg))' : 'var(--bg2)', font: 'inherit', fontWeight: 700,
    }}><Icon size={18} />{label}</button>;
  };

  return (
    <div className="warehouse-terminal" style={{ minHeight: '100dvh', background: 'var(--bg)', color: 'var(--tx)' }}>
      <header className="warehouse-terminal-header" style={{ position: 'sticky', top: 0, zIndex: 10, display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, padding: '12px 18px', background: 'var(--bg)', borderBottom: '1px solid var(--bd)' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <div className="warehouse-terminal-mark" style={{ width: 38, height: 38, borderRadius: 12, background: 'var(--ac)', color: '#fff', display: 'grid', placeItems: 'center' }}><HardHat size={20} strokeWidth={2.4} /><QrCode className="warehouse-terminal-qr" size={11} /></div>
          <div><div style={{ fontWeight: 750 }}>仓库终端</div><div style={{ fontSize: 11, color: 'var(--tx3)' }}>{warehouse || '请选择仓库'} · 操作人 {user?.display_name}</div></div>
        </div>
        <div style={{ display: 'flex', gap: 6 }}>
          {onBack && <button type="button" className="b bgh" onClick={onBack} title="返回后台"><ArrowLeft size={16} />后台</button>}
          <button type="button" className="b bgh" onClick={onLogout} title="退出登录"><LogOut size={16} /></button>
        </div>
      </header>
      {(!online || offlinePending > 0) && <div role="status" style={{ maxWidth: 1120, margin: '12px auto 0', padding: '10px 14px', borderRadius: 10, background: offlineFailure ? '#fff4e5' : '#e8f1ff', color: offlineFailure ? '#8a4b08' : '#244b7a', fontSize: 12 }}>
        {!online ? '当前离线。新增计件和工时会暂存在本机。' : '网络已恢复，现场记录正在同步。'}{offlinePending > 0 ? ` 暂存 ${offlinePending} 条。` : ''}{offlineFailure ? ` 最近一次同步未通过：${offlineFailure}。请检查记录后重试。` : ''}
      </div>}
      <main className="warehouse-terminal-content" style={{ maxWidth: 1120, margin: '0 auto', padding: '20px 16px 50px' }}>
        {!user?.bound_warehouse && <div className="fg" style={{ maxWidth: 360, marginBottom: 14 }}>
          <label className="fl">仓库代码</label><input className="fi" style={fieldStyle} value={warehouse} onChange={e => setWarehouse(e.target.value.toUpperCase())} placeholder="输入仓库代码" />
        </div>}
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 16 }}>
          {tabButton('piece', '扫码计件', ScanLine)}
          {tabButton('time', '工时核对补录', Clock3)}
        </div>

        <div className="crd warehouse-terminal-card" style={{ padding: 18 }}>
          {tab === 'piece' ? (
            <form onSubmit={submitPiece}>
              <h2 style={{ margin: '0 0 6px', fontSize: 20 }}>扫码录入作业数量</h2>
              <div className="tm" style={{ fontSize: 12, lineHeight: 1.7, marginBottom: 18 }}>
                扫工牌/员工号、作业条码后输入数量；每次提交都会生成独立记录。记录来源保留为仓库扫码，之后可进入三方核验。
              </div>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: 12 }}>
                <div className="fg"><label className="fl">工牌 / 员工号 *</label><input ref={badgeRef} className="fi" style={fieldStyle} autoComplete="off" value={badge} onChange={e => setBadge(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); document.getElementById('warehouse-terminal-opcode')?.focus(); } }} placeholder="扫描或输入" /></div>
                <div className="fg"><label className="fl">作业条码 / 作业代码 *</label><input id="warehouse-terminal-opcode" className="fi" style={fieldStyle} list="warehouse-terminal-opcodes" autoComplete="off" value={opCode} onChange={e => setOpCode(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); document.getElementById('warehouse-terminal-qty')?.focus(); } }} placeholder="扫描或输入作业代码" />
                  <datalist id="warehouse-terminal-opcodes">{operationTypes.map(type => <option key={type.id} value={type.code}>{type.name}</option>)}</datalist>
                </div>
                <div className="fg"><label className="fl">数量 *</label><input id="warehouse-terminal-qty" className="fi" style={fieldStyle} type="number" min="0.01" step="any" inputMode="decimal" value={qty} onChange={e => setQty(e.target.value)} placeholder="0" /></div>
                <div className="fg"><label className="fl">订单 / 波次 / 柜号</label><input className="fi" style={fieldStyle} autoComplete="off" value={refNo} onChange={e => setRefNo(e.target.value)} placeholder="可选" /></div>
              </div>
              <div style={{ display: 'flex', gap: 10, alignItems: 'center', marginTop: 16 }}>
                <button className="b bga" type="submit" disabled={busy} style={{ minHeight: 48, padding: '0 22px', fontSize: 14 }}>{busy ? '保存中…' : '提交本次计件'}</button>
                {error && <span className="tm">{error}</span>}
              </div>
            </form>
          ) : (
            <form onSubmit={submitTime}>
              <h2 style={{ margin: '0 0 6px', fontSize: 20 }}>工时核对与异常补录</h2>
              <div className="alert alert-ac" style={{ margin: '10px 0 16px', lineHeight: 1.7 }}>
                这是班次工时核对与异常补录入口，不是第二个打卡入口。选定员工和日期后会读取个人打卡；若当天恰好有一组上、下班打卡，将自动预填时间，请核对后再提交。无打卡或打卡不完整时才手工补录，并在备注说明原因。跨午夜班次按上班日期记录。
                {clockMatch?.loading && <div>正在读取个人打卡记录…</div>}
                {!clockMatch?.loading && clockMatch?.singleShift && <div>已按个人打卡预填：{clockMatch.events[0].clock_time.slice(0, 5)} – {clockMatch.events[1].clock_time.slice(0, 5)}；请核对休息时间后提交。</div>}
                {!clockMatch?.loading && clockMatch?.events?.length > 0 && !clockMatch.singleShift && <div>当天有 {clockMatch.events.length} 条打卡，无法自动合并为单一班次。请先核对记录，再通过补录处理异常。</div>}
                {!clockMatch?.loading && clockMatch && clockMatch.events?.length === 0 && <div>{clockMatch.error ? '暂时无法读取打卡；仍可手工补录，请在备注说明原因。' : '当天没有个人打卡记录；请确认属于漏打卡后再补录。'}</div>}
              </div>
              <div className="fr">
                <div className="fg"><label className="fl">查找员工（姓名 / 工号）</label>
                  <input className="fi" style={fieldStyle} value={employeeQuery} onChange={e => { setEmployeeQuery(e.target.value); setForm(current => ({ ...current, employee_id: '' })); }} placeholder="输入姓名或扫描工号" />
                  {employeeQuery && !form.employee_id && <div style={{ maxHeight: 180, overflowY: 'auto', border: '1px solid var(--bd)', borderRadius: 10, marginTop: 5 }}>
                    {scopedEmployees.map(employee => <button type="button" key={employee.id} onClick={() => { setForm(current => ({ ...current, employee_id: employee.id })); setEmployeeQuery(employee.name + ' · ' + employee.emp_no); }}
                      style={{ display: 'block', width: '100%', textAlign: 'left', border: 0, borderBottom: '1px solid var(--bd)', background: 'var(--bg2)', padding: 11, color: 'var(--tx)', font: 'inherit' }}>
                      {employee.name} · {employee.emp_no} · {employee.primary_warehouse || '未分仓'}
                    </button>)}
                    {!scopedEmployees.length && <div className="tm" style={{ padding: 10 }}>没有匹配员工</div>}
                  </div>}
                  {form.employee_id && <div className="tm" style={{ marginTop: 6 }}>已选择：{employeeQuery}</div>}
                </div>
                <div className="fg"><label className="fl">工作日期 *</label><input className="fi" style={fieldStyle} type="date" value={form.work_date} onChange={e => setForm({ ...form, work_date: e.target.value })} /></div>
                <div className="fg"><label className="fl">上班时间 *</label><input className="fi" style={fieldStyle} type="time" value={form.start_time} onChange={e => setForm({ ...form, start_time: e.target.value })} /></div>
                <div className="fg"><label className="fl">下班时间 *</label><input className="fi" style={fieldStyle} type="time" value={form.end_time} onChange={e => setForm({ ...form, end_time: e.target.value })} /></div>
                <div className="fg"><label className="fl">休息分钟</label><input className="fi" style={fieldStyle} type="number" min="0" max="1440" value={form.break_minutes} onChange={e => setForm({ ...form, break_minutes: e.target.value })} /></div>
                <div className="fg"><label className="fl">结算方式</label><select className="fsl" style={fieldStyle} value={form.settlement_type} onChange={e => setForm({ ...form, settlement_type: e.target.value })}>
                  <option value="hourly">计时</option><option value="piece">计件</option><option value="hourly_kpi">计时 + KPI</option><option value="container">按柜</option>
                </select></div>
                <div className="fg ful"><label className="fl">备注 / 异常原因{clockMatch?.singleShift ? '（可选）' : '（必填）'}</label><input className="fi" style={fieldStyle} value={form.notes} onChange={e => setForm({ ...form, notes: e.target.value })} placeholder="说明缺卡、异常或工时调整原因" /></div>
              </div>
              <div style={{ display: 'flex', gap: 10, alignItems: 'center', marginTop: 16 }}>
                <button className="b bga" type="submit" disabled={busy} style={{ minHeight: 48, padding: '0 22px', fontSize: 14 }}>{busy ? '保存中…' : '保存为待核验草稿'}</button>
              </div>
            </form>
          )}
        </div>

        {tab === 'piece' && recent.length > 0 && <section className="crd" style={{ padding: 16, marginTop: 14 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10, fontWeight: 700 }}><CheckCircle2 size={17} color="var(--gn)" />本终端本次会话记录</div>
          {recent.map(item => <div key={item.id} style={{ display: 'flex', justifyContent: 'space-between', gap: 12, padding: '9px 0', borderTop: '1px solid var(--bd)', fontSize: 12 }}>
            <span>{item.time} · {item.label} · {item.qty}</span><span className="tm">{item.op_no}</span>
          </div>)}
        </section>}

        <div className="tm" style={{ marginTop: 14, fontSize: 11, lineHeight: 1.7 }}>
          仓库终端只录入本仓授权数据。计件扫码使用系统已维护的工牌映射和作业代码；工时草稿需再经过工人、甲方与公司核验。甲方 WMS/ERP 的实时接口状态在“系统对接/账号映射”中管理。
        </div>
      </main>
    </div>
  );
}
