import { useCallback, useEffect, useState } from 'react';
import { LogIn, LogOut } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { useToast } from '../context/ToastContext.jsx';
import { hasPermission } from '../services/permissions.js';
import CameraScanButton from '../components/CameraScanButton.jsx';

const today = () => new Date().toISOString().slice(0, 10);

function getCurrentPosition() {
  return new Promise((resolve, reject) => {
    if (!navigator.geolocation) {
      reject(new Error('当前浏览器不支持定位，无法进行定位打卡'));
      return;
    }
    navigator.geolocation.getCurrentPosition(
      resolve,
      error => {
        const messages = {
          1: '定位权限被拒绝，请允许浏览器访问位置后重试',
          2: '当前位置不可用，请检查定位服务后重试',
          3: '定位超时，请在信号良好的位置重试',
        };
        reject(new Error(messages[error.code] || '无法获取当前位置'));
      },
      { enableHighAccuracy: true, timeout: 15000, maximumAge: 0 },
    );
  });
}

export default function Clock({ token, user }) {
  const navigate = useNavigate();
  const [now, setNow] = useState(new Date());
  const [logs, setLogs] = useState([]);
  const [ownStatus, setOwnStatus] = useState('loading');
  const [ownError, setOwnError] = useState('');
  const [punching, setPunching] = useState(false);
  const [locationStatus, setLocationStatus] = useState('');
  const [scannedWarehouse, setScannedWarehouse] = useState('');
  const [mine, setMine] = useState(null);
  const [records, setRecords] = useState([]);
  const [recordsLoading, setRecordsLoading] = useState(false);
  const [recordFilters, setRecordFilters] = useState({ date_from: today(), date_to: today(), warehouse_code: '', employee_id: '' });
  const [employees, setEmployees] = useState([]);
  const [warehouses, setWarehouses] = useState([]);
  const { t } = useLang();
  const showToast = useToast();
  const canViewRecords = hasPermission(user, 'employees.read');
  const canReport = user?.role === 'worker';
  const ownAvailable = ownStatus === 'ready';

  const loadOwn = useCallback(async () => {
    setOwnStatus('loading');
    setOwnError('');
    try {
      const events = await api('/api/v1/clock/today', { token });
      setLogs(events);
      setOwnStatus('ready');
    } catch (error) {
      setLogs([]);
      setOwnError(error.message);
      setOwnStatus('unlinked');
    }
  }, [token]);

  const loadRecords = useCallback(async () => {
    if (!canViewRecords) return;
    setRecordsLoading(true);
    try {
      const query = new URLSearchParams();
      Object.entries(recordFilters).forEach(([key, value]) => {
        if (value) query.set(key, value);
      });
      setRecords(await api(`/api/v1/clock/records?${query.toString()}`, { token }));
    } catch (error) {
      showToast(error.message, 'err');
    } finally {
      setRecordsLoading(false);
    }
  }, [canViewRecords, recordFilters, showToast, token]);

  useEffect(() => { loadOwn(); }, [loadOwn]);

  useEffect(() => {
    const timer = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(timer);
  }, []);

  useEffect(() => {
    if (!ownAvailable || !canReport) return;
    api('/api/v1/ops/my', { token }).then(setMine).catch(() => setMine(null));
  }, [canReport, ownAvailable, token]);

  useEffect(() => {
    if (!canViewRecords) return;
    loadRecords();
  }, [canViewRecords, loadRecords]);

  useEffect(() => {
    if (!canViewRecords) return;
    api('/api/v1/employees?status=active&limit=5000', { token }).then(setEmployees).catch(() => {});
    api('/api/v1/warehouses?status=active', { token }).then(setWarehouses).catch(() => {});
  }, [canViewRecords, token]);

  const last = logs[logs.length - 1];
  const isIn = last?.clock_type === 'in';
  // 0.13 / people-4: yesterday's clock-in has been open more than 10 h — the worker chooses (no automatic clock-out)
  const openChoice = last?.open_shift_choice ? last : null;

  const punch = async (clockType) => {
    if (!scannedWarehouse) {
      showToast('请先扫描仓库固定打卡码', 'err');
      return;
    }
    setPunching(true);
    setLocationStatus('正在获取高精度定位…');
    try {
      const position = await getCurrentPosition();
      const { latitude, longitude, accuracy } = position.coords;
      setLocationStatus('正在验证打卡范围…');
      const result = await api('/api/v1/clock', {
        method: 'POST',
        body: { clock_type: clockType, latitude, longitude, accuracy_m: accuracy, warehouse_code: scannedWarehouse },
        token,
      });
      await loadOwn();
      showToast(result?.missing_clock_out
        ? `已记今天上班。${result.missing_clock_out.work_date} ${result.missing_clock_out.clock_time} 那一班没有下班打卡，已通知现场负责人和你核对更正`
        : (clockType === 'in' ? '上班打卡成功' : '下班打卡成功') + (result?.site_note ? `（${result.site_note}）` : ''));   // 0.6 待归属
    } catch (error) {
      showToast(error.message, 'err');
    } finally {
      setPunching(false);
      setLocationStatus('');
    }
  };

  return (
    <div>
      {ownAvailable && (
        <div style={{ display:'flex',flexDirection:'column',alignItems:'center',padding:'40px 0' }}>
          <div style={{ fontSize:56,fontWeight:300,color:'var(--tx)',letterSpacing:-1,fontVariantNumeric:'tabular-nums' }}>
            {now.toTimeString().slice(0, 8)}
          </div>
          <div style={{ color:'var(--tx3)',marginBottom:24 }}>
            {now.toLocaleDateString('de-DE')} · {user?.display_name}
          </div>

          <div style={{ width:'100%',maxWidth:400,marginBottom:14,padding:14,border:'1px solid var(--bd)',borderRadius:12,background:'var(--bg2)' }}>
            <div className="fw6" style={{ marginBottom:6 }}>先扫仓库门口的打卡码</div>
            <div className="tm" style={{ fontSize:11,marginBottom:8 }}>跨仓支援请在每个仓库分别扫码，上下班记录会关联到对应仓库和有效派工。</div>
            <div style={{ display:'flex',gap:8,alignItems:'center' }}>
              <CameraScanButton title="扫描仓库二维码" onScan={raw => { const text = String(raw).trim(); const site = (() => { try { return new URL(text).searchParams.get('qr'); } catch { return null; } })(); if (site) { navigate('/clock?qr=' + encodeURIComponent(site)); return; } const match = text.match(/^YBHR_CLOCK:([A-Z0-9_-]+)$/i); if (!match) { showToast('二维码不是有效的仓库打卡码', 'err'); return; } setScannedWarehouse(match[1].toUpperCase()); showToast('已选择仓库 ' + match[1].toUpperCase()); }} />
              <input className="fi" aria-label="仓库码" placeholder="仓库码" value={scannedWarehouse} onChange={e => setScannedWarehouse(e.target.value.toUpperCase())} />
            </div>
            {scannedWarehouse && <div className="tm" style={{ fontSize:11,marginTop:6 }}>当前选择：{scannedWarehouse} <button className="mz-link" type="button" onClick={() => setScannedWarehouse('')}>清除</button></div>}
          </div>
          {openChoice && (
            <div style={{ width:'100%',maxWidth:400,display:'flex',flexDirection:'column',gap:10,alignItems:'stretch' }}>
              <div style={{ padding:12,border:'1px solid var(--og)',borderRadius:12,fontSize:12,lineHeight:1.7 }}>{openChoice.message}</div>
              <button type="button" className="mz-btn" disabled={punching} onClick={() => punch('out')}
                style={{ padding:'14px 0',fontSize:15 }}>昨天的班下班</button>
              <button type="button" className="mz-btn mz-btn-primary" disabled={punching} onClick={() => punch('in')}
                style={{ padding:'14px 0',fontSize:15 }}>今天上班</button>
              <div className="tm" style={{ fontSize:11 }}>选「今天上班」时，昨天那一班会交给现场负责人和你核对实际下班时间。</div>
            </div>
          )}
          {!openChoice && <button
            type="button"
            onClick={() => punch(isIn ? 'out' : 'in')}
            disabled={punching}
            style={{
              width:148, height:148, borderRadius:'50%',
              border: `1.5px solid ${isIn ? 'var(--rd)' : 'var(--ac)'}`,
              background: isIn ? 'color-mix(in srgb, var(--rd) 6%, transparent)' : 'var(--ac)',
              color: isIn ? 'var(--rd)' : '#fff',
              display:'flex', flexDirection:'column', alignItems:'center', gap:8,
              justifyContent:'center', cursor:punching ? 'wait' : 'pointer', transition:'transform .15s',
              opacity:punching ? .7 : 1,
            }}
          >
            {isIn ? <LogOut size={28} strokeWidth={1.5} /> : <LogIn size={28} strokeWidth={1.5} />}
            <div style={{ fontSize:14,fontWeight:500 }}>{punching ? '定位中…' : (isIn ? t('clock.clock_out') : t('clock.clock_in'))}</div>
          </button>}

          <div style={{ marginTop:12,fontSize:12,color:'var(--tx3)' }}>
            {isIn ? `${t('clock.clocked_in')} ${last.clock_time}` : t('clock.not_clocked')}
          </div>
          <div style={{ marginTop:4,fontSize:11,color:'var(--tx3)' }}>
            {locationStatus || '打卡需开启定位，精度须在 200 米以内。'}
          </div>

          {logs.length > 0 && (
            <div style={{ marginTop:16,width:'100%',maxWidth:400 }}>
              {logs.map(log => (
                <div key={log.id} style={{ display:'flex',alignItems:'center',gap:10,padding:'10px 0',borderBottom:'1px solid var(--bd)',fontSize:12 }}>
                  <span style={{ width:6,height:6,borderRadius:'50%',background:log.clock_type === 'in' ? 'var(--gn)' : 'var(--rd)' }} />
                  <span style={{ flex:1 }}>{log.clock_type === 'in' ? t('clock.clock_in') : t('clock.clock_out')}</span>
                  <span>{log.warehouse_code || '—'}</span>
                  <span className="tm mn">{log.clock_time}</span>
                </div>
              ))}
            </div>
          )}

          {canReport && mine && (
            <div style={{ marginTop:24,width:'100%',maxWidth:400 }}>
              <div className="fw6" style={{ marginBottom:6 }}>今天的作业记录</div>
              <div className="tm" style={{ fontSize:11,lineHeight:1.7,marginBottom:8 }}>数量在「我的作业」里报：开工、报数量、完成，系统按任务记录。</div>
              {mine.today.length > 0 ? (
                <div style={{ marginTop:8 }}>
                  {mine.today.map(log => {
                    const personal = log.source === 'worker_report' || (log.source === 'scan' && (log.notes || '').includes('工人自助报工'));
                    return (
                      <div key={log.id} style={{ display:'flex',justifyContent:'space-between',gap:8,padding:'8px 12px',background:'var(--bg2)',border:'1px solid var(--bd)',borderRadius:8,marginBottom:4,fontSize:12 }}>
                        <span>{log.op_name || log.op_label}<span className="tm" style={{ marginLeft:6,fontSize:10 }}>{personal ? '个人报工' : '终端/辅助录入'}</span></span>
                        <span className="mn">{log.qty} {log.unit}{log.hours ? ` · ${log.hours}h` : ''}</span>
                      </div>
                    );
                  })}
                </div>
              ) : <div className="tm" style={{ fontSize:11,marginTop:8 }}>今天还没有作业记录。</div>}
              {mine.month && (
                <div style={{ marginTop:8,padding:16,background:'var(--bg2)',border:'1px solid var(--bd)',borderRadius:12,fontSize:12,display:'flex',justifyContent:'space-around',textAlign:'center' }}>
                  <div><div className="tm" style={{ fontSize:10 }}>本月效率</div><div className="fw6">{mine.month.efficiency != null ? `${mine.month.efficiency}%` : '—'}</div></div>
                  <div><div className="tm" style={{ fontSize:10 }}>质量分</div><div className="fw6">{mine.month.quality_score}</div></div>
                  <div><div className="tm" style={{ fontSize:10 }}>等级</div><div className="fw6">{mine.month.grade}</div></div>
                  <div><div className="tm" style={{ fontSize:10 }}>计件</div><div className="fw6">€{mine.month.piece_amount}</div></div>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {!ownAvailable && ownStatus !== 'loading' && !canViewRecords && (
        <div style={{ maxWidth:420,margin:'60px auto',textAlign:'center' }}>
          <div style={{ fontSize:15,fontWeight:500,marginBottom:8 }}>当前账号不能打卡</div>
          <div className="tm" style={{ fontSize:12,lineHeight:1.7 }}>
            {ownError || '请联系管理员在「用户管理」中关联您的在职员工档案。'}
          </div>
        </div>
      )}

      {canViewRecords && (
        <section className="mz-card" style={{ marginTop:ownAvailable ? 8 : 32,padding:16 }}>
          <div style={{ fontSize:15,fontWeight:600,marginBottom:12 }}>考勤记录</div>
          <div style={{ display:'flex',gap:8,flexWrap:'wrap',marginBottom:14 }}>
            <input className="fi" type="date" value={recordFilters.date_from} onChange={e => setRecordFilters({...recordFilters,date_from:e.target.value})} />
            <input className="fi" type="date" value={recordFilters.date_to} onChange={e => setRecordFilters({...recordFilters,date_to:e.target.value})} />
            <select className="fsl" value={recordFilters.warehouse_code} onChange={e => setRecordFilters({...recordFilters,warehouse_code:e.target.value})}>
              <option value="">全部仓库</option>
              {warehouses.map(warehouse => <option key={warehouse.code} value={warehouse.code}>{warehouse.code} · {warehouse.name}</option>)}
            </select>
            <select className="fsl" value={recordFilters.employee_id} onChange={e => setRecordFilters({...recordFilters,employee_id:e.target.value})}>
              <option value="">全部员工</option>
              {employees.map(employee => <option key={employee.id} value={employee.id}>{employee.emp_no} · {employee.name}</option>)}
            </select>
            <span className="tm" style={{ fontSize:11 }}>打卡二维码在「现场派工」打印，或用「现场平板」显示会变的码</span>
          </div>
          <div className="tw"><div className="ts"><table>
            <thead><tr><th>日期</th><th>员工</th><th>类型</th><th>仓库</th><th>时间</th><th>距离</th><th>定位精度</th></tr></thead>
            <tbody>
              {records.map(record => (
                <tr key={record.id}>
                  <td className="mn">{record.work_date}</td>
                  <td>{record.emp_no} · {record.emp_name}</td>
                  <td>{record.clock_type === 'in' ? '上班' : '下班'}</td>
                  <td>{record.warehouse_code || '—'}</td>
                  <td className="mn">{record.clock_time}</td>
                  <td className="mn">{record.distance_m == null ? '—' : `${Math.round(record.distance_m)} m`}</td>
                  <td className="mn">{record.accuracy_m == null ? '—' : `±${Math.round(record.accuracy_m)} m`}</td>
                </tr>
              ))}
              {!recordsLoading && records.length === 0 && <tr><td colSpan="7" className="mz-empty">暂无考勤记录</td></tr>}
            </tbody>
          </table></div></div>
          {recordsLoading && <div className="mz-muted" style={{ paddingTop:10 }}>加载中…</div>}
        </section>
      )}
    </div>
  );
}
