import { useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { useListTools, ListToolbar } from '../components/ListTools.jsx';
import { Modal } from '../components/Modal.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';

export default function Schedules({ token, user }) {
  const navigate = useNavigate();
  const [zk, setZK] = useState([]);
  const [loading, setLoading] = useState(true);
  const [sel, setSel] = useState(null);
  const [logs, setLogs] = useState([]);
  const [addModal, setAddModal] = useState(false);
  const [fzModal, setFzModal] = useState(null);
  const [fzHours, setFzHours] = useState('');
  const [form, setForm] = useState({
    employee_id: '',
    log_date: new Date().toISOString().slice(0, 10),
    entry_type: 'plus',
    hours: '',
    reason: '',
  });
  const { t } = useLang();
  const showToast = useToast();
  const lt = useListTools(zk, { warehouse: 'warehouse_code' }, token);
  const COLS = [
    { label: '员工', value: 'employee_name' }, { label: '员工ID', value: 'employee_id' }, { label: '仓库', value: 'warehouse_code' }, { label: '职级', value: 'grade' },
    { label: 'Plusstunden', value: 'plus_hours', type: 'num', sum: true }, { label: 'Minusstunden', value: 'minus_hours', type: 'num', sum: true },
    { label: '日最高工时', value: 'daily_max', type: 'num' },
  ];

  const canEdit = ['admin','hr','mgr'].includes(user?.role);

  const load = () => {
    setLoading(true);
    api('/api/v1/timesheets/zeitkonto-summary', { token }).then(setZK).catch(() => setZK([])).finally(() => setLoading(false));
  };
  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const openLogs = (id) => {
    setSel(id);
    setLogs([]); // Detail logs are derived from timesheets (see 工时管理 for individual records)
  };

  const addLog = async () => {
    showToast(t('zk.use_timesheet_page'), 'warn');
    setAddModal(false);
  };

  const confirmFz = async () => {
    if (!fzHours || +fzHours <= 0) { showToast(t('zk.fz_err'), 'err'); return; }
    showToast(t('zk.fz_recorded'));
    setFzModal(null); load();
  };

  // the verdict comes from the server (系统设置 zeitkonto_max_positive / _negative, § 3 ArbZG) — the same one 工资月 uses
  const getStatus = (z) => {
    if (z.zk_status === 'arbzg' || z.zk_status === 'over') return { c: 'var(--rd)', label: '违规' };
    if (z.zk_status === 'warn') return { c: 'var(--og)', label: '⚠ 预警' };
    if (z.zk_status === 'minus') return { c: 'var(--pp)', label: '⚠ 亏时' };
    return { c: 'var(--gn)', label: '✓ 合规' };
  };

  const alerts = zk.filter(z => ['arbzg', 'over', 'warn'].includes(z.zk_status));
  const limits = zk[0] || {};
  const selRow = zk.find(z => z.employee_id === sel);

  // 流程块：每一步的数字来自时间账户汇总（本年已入账工时 vs 合同工时），不是另外存的状态
  const nStatus = s => zk.filter(z => z.zk_status === s).length;
  const noContract = zk.filter(z => z.needs_contract_review).length;   // the server flags people without contract hours (salaried staff are not flagged)
  const worked = zk.filter(z => z.total_hours > 0).length;
  const nArbzg = nStatus('arbzg'), nOver = nStatus('over'), nWarn = nStatus('warn'), nMinus = nStatus('minus');
  const steps = [
    { label: '排班', sub: zk.length ? `${zk.length} 名自有员工` : '没有自有员工', state: zk.length ? 'done' : 'cur', onClick: () => navigate('/site-dispatch'),
      help: '排班在「现场派工」做：按仓库和日期把人排到班次 / 作业任务上。这里看的是排班执行之后每个人的时间账户（Zeitkonto）。' },
    { label: '发布', sub: noContract ? `${noContract} 人没有合同工时` : '合同工时齐全', n: noContract, state: noContract ? 'bad' : zk.length ? 'done' : 'todo', onClick: () => navigate('/employees'),
      help: '发布前每个人的合同里要有每周工时和每周工作天数（「员工」→ 打开该员工 → 合同），否则账户算不出应出勤、Plus / Minus 都不准。排好后在「现场派工」发布，工人手机上就能看到。' },
    { label: '执行', sub: worked ? `${worked} 人本年有已入账工时` : '还没有已入账工时', n: nArbzg, state: nArbzg ? 'bad' : worked ? 'done' : 'todo', onClick: () => navigate('/timesheets'),
      help: '工人打卡 → 「工时记录」审批到「已过账」，账户才会变。红色「违规」行是某天超过 10 小时（§ 3 ArbZG）：到「工时记录」点「ArbZG 检查」处理，并和组长说清楚不能再排。' },
    { label: 'Zeitkonto 结转', sub: nOver + nWarn + nMinus ? `超上限 ${nOver} · 预警 ${nWarn} · 亏时 ${nMinus}` : '都在上下限之内', n: nOver + nWarn + nMinus, state: nOver ? 'bad' : nWarn + nMinus ? 'cur' : zk.length ? 'done' : 'todo',
      help: '超上限 / 预警的行点该行「安排补休」填补休小时，12 个月内必须结清；亏时的核对排班和合同工时。固定月薪员工的余额由「工资月」锁定时自动记账，不用手工填。' },
  ];

  return (
    <div>
      {!loading && (
        <ProcessGuide title="排班 / 时间账户的流程" page="排班 / Zeitkonto" path="/schedules" token={token} steps={steps} jamAt={5}
          facts={{ 自有员工: zk.length, 超上限: nOver, 预警: nWarn, 亏时: nMinus, ArbZG违规: nArbzg, 没有合同工时: noContract }}
          warnings={alerts.slice(0, 8).map(z => `${z.employee_name}：${z.zk_label}`)} />
      )}
      {alerts.length > 0 && (
        <div style={{ marginBottom: 12 }}>
          {alerts.map((z, i) => (
            <div key={i} className={`alert ${z.zk_status === 'arbzg' || z.zk_status === 'over' ? 'alert-rd' : 'alert-og'}`}>
              <b>{z.employee_name}</b>:{' '}
              {z.zk_label}{z.zk_status === 'over' || z.zk_status === 'warn' ? `（+${z.plus_hours}h）` : z.zk_status === 'arbzg' ? `（最高 ${z.daily_max}h/日）` : ''}
            </div>
          ))}
        </div>
      )}

      <div style={{ display:'flex',justifyContent:'space-between',alignItems:'center',marginBottom:10 }}>
        <div className="tm" style={{ fontSize:10 }}>§ 3 ArbZG：{limits.daily_hard_limit ?? 10}h/日上限 · 时间账户上限 +{limits.limit_plus ?? '…'}h / 下限 {limits.limit_minus ?? '…'}h（系统设置）· 固定月薪员工的余额来自「工资月」的记账</div>
        {canEdit && <button className="b bga" onClick={() => setAddModal(true)}>{t('zk.add')}</button>}
      </div>

      <ListToolbar lt={lt} title="时间账户 Zeitkonto" columns={COLS} token={token} />
      {loading ? <Loading /> : (
        <div className="tw"><div className="ts"><table>
          <thead><tr>
            <th>{t('zk.col_emp')}</th><th>{t('zk.col_wh')}</th><th>{t('zk.col_grade')}</th>
            <th>Plusstunden</th><th>Minusstunden</th><th>日最高工时</th>
            <th>{t('zk.col_status')}</th><th></th>
          </tr></thead>
          <tbody>{lt.rows.map(z => {
            const s = getStatus(z);
            return (
              <tr key={z.employee_id} onClick={() => openLogs(z.employee_id)}
                style={{ cursor:'pointer', background: sel===z.employee_id?'#4f6ef710':'' }}>
                <td className="fw6">{z.employee_name}<br/><span className="mn tm">{z.employee_id}</span></td>
                <td>{z.warehouse_code}</td>
                <td style={{ color:'var(--pp)' }}>{z.grade}</td>
                <td style={{ color: z.plus_hours>150?'var(--rd)':z.plus_hours>80?'var(--og)':'var(--gn)', fontVariantNumeric:'tabular-nums',fontWeight:500 }}>+{z.plus_hours}h</td>
                <td style={{ color: z.minus_hours>0?'var(--pp)':'var(--tx3)', fontVariantNumeric:'tabular-nums' }}>-{z.minus_hours}h</td>
                <td style={{ color: z.daily_max>10?'var(--rd)':z.daily_max>9?'var(--og)':'var(--tx)', fontVariantNumeric:'tabular-nums' }}>{z.daily_max||'—'}h</td>
                <td><span className="bg" style={{ background:s.c+'22',color:s.c,border:`1px solid ${s.c}44` }}>{s.label}</span></td>
                <td>
                  {['warn', 'over'].includes(z.zk_status) && canEdit && (
                    <button className="b bgo" style={{ fontSize:9 }}
                      onClick={e => { e.stopPropagation(); setFzModal({ id:z.employee_id, plusHours:z.plus_hours }); setFzHours(''); }}>
                      {t('zk.arrange_rest')}
                    </button>
                  )}
                </td>
              </tr>
            );
          })}</tbody>
        </table></div></div>
      )}

      {sel && selRow && (
        <div className="cd" style={{ marginTop:12 }}>
          <div className="ct-t">{selRow.employee_name} — Zeitkonto 明细</div>
          <div className="g4" style={{ marginBottom:12 }}>
            {[
              ['Plusstunden', '+'+selRow.plus_hours+'h', 'var(--gn)'],
              ['Minusstunden', '-'+selRow.minus_hours+'h', 'var(--pp)'],
              ['日最高', selRow.daily_max+'h', selRow.daily_max>10?'var(--rd)':'var(--tx)'],
              ['超10h天数', (selRow.over10_days||0)+'天', selRow.over10_days>0?'var(--rd)':'var(--tx3)'],
            ].map(([label, val, color]) => (
              <div key={label} style={{ padding:12,background:'var(--bg3)',borderRadius:8,border:'1px solid var(--bd)' }}>
                <div className="sl">{label}</div>
                <div className="sv" style={{ color,fontSize:18 }}>{val}</div>
              </div>
            ))}
          </div>
          {selRow.zk_status === 'over' && <div className="alert alert-rd">违规：{selRow.zk_label}（上限 +{selRow.limit_plus}h，系统设置）。须立即安排补休，§ 2 Abs. 2 MiLoG 要求 12 个月内结清。</div>}
          {selRow.zk_status === 'warn' && <div className="alert alert-og">⚠ 预警：{selRow.zk_label}，须主动安排 Freizeitausgleich，不可等员工申请。</div>}
          {selRow.zk_status === 'minus' && <div className="alert alert-og">⚠ 亏时：{selRow.zk_label}，请核对排班和合同工时。</div>}
          {selRow.zk_status === 'arbzg' && <div className="alert alert-rd">{selRow.zk_label}：日工时最高 {selRow.daily_max}h，雇主须主动阻止，违规罚款最高 €30,000。</div>}
          <div className="tw"><table>
            <thead><tr><th>日期</th><th>类型</th><th>工时</th><th>原因</th><th>录入人</th></tr></thead>
            <tbody>{logs.map((l, i) => (
              <tr key={i}>
                <td>{l.log_date}</td>
                <td style={{ color: l.entry_type==='plus'?'var(--gn)':l.entry_type==='freizeitausgleich'?'var(--pp)':'var(--rd)' }}>
                  {l.entry_type==='plus'?'+ Plusstunden':l.entry_type==='freizeitausgleich'?'↓ Freizeitausgleich':'- Minusstunden'}
                </td>
                <td className="mn">{l.hours}h</td>
                <td>{l.reason}</td>
                <td className="tm">{l.approved_by}</td>
              </tr>
            ))}
            {logs.length === 0 && <tr><td colSpan={5} style={{ textAlign:'center',color:'var(--tx3)',padding:16 }}>暂无手动记录</td></tr>}
            </tbody>
          </table></div>
        </div>
      )}

      {addModal && (
        <Modal title={t('zk.add_title')} onClose={() => setAddModal(false)}
          footer={<>
            <button className="b bgh" onClick={() => setAddModal(false)}>{t('c.cancel')}</button>
            <button className="b bga" onClick={addLog}>{t('c.save')}</button>
          </>}
        >
          <div className="fr">
            <div className="fg"><label className="fl">{t('zk.f_emp')}</label>
              <select className="fsl" value={form.employee_id} onChange={e => setForm({...form,employee_id:e.target.value})}>
                <option value="">—选择—</option>
                {zk.map(z => <option key={z.employee_id} value={z.employee_id}>{z.employee_name}（{z.employee_id}）</option>)}
              </select></div>
            <div className="fg"><label className="fl">{t('zk.f_date')}</label>
              <input className="fi" type="date" value={form.log_date} onChange={e => setForm({...form,log_date:e.target.value})} /></div>
            <div className="fg"><label className="fl">{t('zk.f_type')}</label>
              <select className="fsl" value={form.entry_type} onChange={e => setForm({...form,entry_type:e.target.value})}>
                <option value="plus">+ Plusstunden（加班）</option>
                <option value="minus">- Minusstunden（短时）</option>
              </select></div>
            <div className="fg"><label className="fl">{t('zk.f_hrs')}</label>
              <input className="fi" type="number" step="0.5" value={form.hours} onChange={e => setForm({...form,hours:e.target.value})} /></div>
            <div className="fg ful"><label className="fl">{t('zk.f_reason')}</label>
              <input className="fi" value={form.reason} onChange={e => setForm({...form,reason:e.target.value})} /></div>
          </div>
        </Modal>
      )}

      {fzModal && (
        <Modal title={t('zk.fz_title')} onClose={() => setFzModal(null)}
          footer={<>
            <button className="b bgh" onClick={() => setFzModal(null)}>{t('c.cancel')}</button>
            <button className="b bgo" onClick={confirmFz}>{t('zk.fz_btn')}</button>
          </>}
        >
          <div style={{ marginBottom:14,fontSize:12,color:'var(--tx2)' }}>
            为员工 <b>{fzModal.id}</b> {t('zk.fz_title')}（{t('zk.fz_desc').replace('{{h}}', fzModal.plusHours)}）
          </div>
          <div className="fg">
            <label className="fl">{t('zk.fz_hours')}</label>
            <input className="fi" type="number" step="0.5" min="0.5" value={fzHours}
              onChange={e => setFzHours(e.target.value)} autoFocus />
          </div>
        </Modal>
      )}
    </div>
  );
}
