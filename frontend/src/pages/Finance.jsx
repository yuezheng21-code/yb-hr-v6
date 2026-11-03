import { useState, useEffect } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { api } from '../services/api.js';
import ProcessGuide from '../components/ProcessGuide.jsx';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { openFile, saveFile } from './PersonnelFile.jsx';
import { useListTools, ListToolbar } from '../components/ListTools.jsx';
import FinanceDocuments from './FinanceDocuments.jsx';
import SfnReport from './SfnReport.jsx';
import PayrollMonth from './PayrollMonth.jsx';
import MailHistory from '../components/MailHistory.jsx';

const F = '/api/v1/finance';
const eur = (v) => (v == null ? '—' : `€${Number(v).toLocaleString('de-DE', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);
const lastMonth = () => { const d = new Date(); d.setDate(0); return d.toISOString().slice(0, 7); };
const monthRange = (p) => { const [y, m] = p.split('-').map(Number); return [`${p}-01`, new Date(Date.UTC(y, m, 0)).toISOString().slice(0, 10)]; };
const STAT = [['lst', 'Lohnsteuer 工资税'], ['soli', 'Soli 团结税'], ['kist', 'Kirchensteuer 教会税'], ['kv', 'KV 医保（员工）'], ['rv', 'RV 养老（员工）'], ['av', 'AV 失业（员工）'], ['pv', 'PV 护理（员工）']];
const INV_STATUS = { draft: ['草稿', 'var(--tx3)'], issued: ['已开具', 'var(--ac)'], paid: ['已收款', 'var(--gn)'], cancelled: ['已作废', 'var(--rd)'] };

const TABS = [
  ['payroll', '工资月 / Zeitkonto', ['admin', 'fin', 'hr']],
  ['payslips', '工资条', ['admin', 'fin', 'hr']],
  ['sfn', '免税补贴 §3b', ['admin', 'fin', 'hr']],
  ['suppliers', '供应商结算单', ['admin', 'fin', 'hr', 'sup']],
  ['invoices', '甲方账单', ['admin', 'fin']],
  ['documents', '费用与票据', ['admin', 'fin']],
  ['customers', '客户', ['admin', 'fin']],
  ['datev', 'DATEV / 税务', ['admin', 'fin', 'hr']],
];

function Tag({ color, children }) {
  return <span className="mz-tag"><span className="mz-dot" style={{ background: color }} />{children}</span>;
}
function Drawer({ title, sub, width = 560, onClose, footer, children }) {
  return (
    <div className="mz-drawer-bg" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="mz-drawer" style={{ width }}>
        <div className="mz-drawer-h">
          <div><div style={{ fontSize: 15, fontWeight: 600 }}>{title}</div>{sub && <div className="mz-muted" style={{ marginTop: 2 }}>{sub}</div>}</div>
          <button className="mz-link" style={{ fontSize: 18 }} onClick={onClose}>×</button>
        </div>
        <div className="mz-drawer-b">{children}</div>
        {footer && <div className="mz-drawer-f">{footer}</div>}
      </div>
    </div>
  );
}

export default function Finance({ token, user }) {
  const tabs = TABS.filter(([, , roles]) => roles.includes(user?.role));
  // ?tab=payroll|payslips|… so flow steps on other pages can jump straight to a tab
  const [params, setParams] = useSearchParams();
  const wanted = params.get('tab');
  const tab = tabs.some(([k]) => k === wanted) ? wanted : tabs[0]?.[0];
  const setTab = k => setParams(k === tabs[0]?.[0] ? {} : { tab: k });
  if (!tabs.length) return <div className="mz-empty">无权访问财务中心</div>;
  return (
    <div className="mz">
      <div className="mz-head">
        <div><div className="mz-title">财务中心</div>
          <div className="mz-sub">工资条 · 供应商结算单 · 甲方账单（含 XRechnung 电子发票）· DATEV 与增值税对接</div></div>
      </div>
      <div className="tb">{tabs.map(([k, l]) => <button key={k} className={`tbn ${tab === k ? 'on' : ''}`} onClick={() => setTab(k)}>{l}</button>)}</div>
      {tab === 'payslips' && <Payslips token={token} user={user} />}
      {tab === 'payroll' && <PayrollMonth token={token} user={user} />}
      {tab === 'sfn' && <SfnReport token={token} />}
      {tab === 'suppliers' && <SupplierStatements token={token} user={user} />}
      {tab === 'invoices' && <Invoices token={token} user={user} />}
      {tab === 'documents' && <FinanceDocuments token={token} user={user} />}
      {tab === 'customers' && <Customers token={token} user={user} />}
      {tab === 'datev' && <Datev token={token} user={user} />}
    </div>
  );
}

/** 导入税/社保扣款 CSV — each GmbH is its own DATEV Mandant and PNRs repeat between companies: with several companies
 *  the file is imported for one company and only its employees are matched; a PNR that is still ambiguous is not applied.
 *  The companies offered are those of the month's DATEV check: the active ones and 已停用 ones that still have payroll that month. */
function StatutoryImport({ token, period, showToast, onDone }) {
  const [check, setCheck] = useState(null);   // null = still loading
  const [entityId, setEntityId] = useState('');
  useEffect(() => { setCheck(null); api(`${F}/datev/check?period=${period}`, { token }).then(setCheck).catch(() => setCheck({})); }, [period]); // eslint-disable-line react-hooks/exhaustive-deps
  const choices = (check?.blocks || []).filter(b => b.entity).map(b => b.entity);
  const multi = !!check?.multi_entity;
  // one active company: it is preselected (a closed one with payroll this month can still be picked)
  const chosen = choices.some(e => String(e.id) === entityId) ? entityId : (!multi && choices.length ? String(choices[0].id) : '');
  const label = e => (e ? `${e.short_name || e.name}${e.status !== 'active' ? '（已停用）' : ''}` : '');
  const chosenLabel = label(choices.find(e => String(e.id) === chosen));
  const importCsv = async (file) => {
    const fd = new FormData(); fd.append('file', file);
    const q = new URLSearchParams({ period, ...(chosen ? { entity_id: chosen } : {}) });
    const res = await fetch(`${F}/payslips/import-statutory?${q}`, { method: 'POST', headers: { Authorization: 'Bearer ' + token }, body: fd, credentials: 'same-origin' });
    const r = await res.json().catch(() => ({}));
    if (!res.ok) { showToast(r.detail || '导入失败', 'err'); return; }
    const ambiguous = r.ambiguous || [];
    const other = r.other_company || [];
    const msg = `已导入 ${r.matched} 人${r.unmatched?.length ? `；未匹配：${r.unmatched.join(', ')}` : ''}${r.skipped_issued ? `；已签发未改动 ${r.skipped_issued} 张` : ''}`
      + (other.length ? `；其中 ${other.join(', ')} 是别的公司的员工，没有导入（这份 CSV 可能不是「${chosenLabel || '所选公司'}」的：请在左边选对公司再导入）` : '')
      + (ambiguous.length ? `；人员编号重复或和工号对不上、没有导入：${ambiguous.join(', ')}（同一个 PNR 对应多名员工，或 CSV 里的 PNR 和工号不是同一个人——到「工资月 › 薪资方式」核对 DATEV PNR，或在 CSV 里只用工号 emp_no）` : '');
    showToast(msg, ambiguous.length || r.unmatched?.length ? 'err' : undefined); onDone();
  };
  const pick = e => {
    if (check === null) { e.preventDefault(); showToast('正在读取本月有哪些公司，请稍等一下再点', 'err'); return; }
    if (multi && !chosen) { e.preventDefault(); showToast('先选公司：每家公司在 DATEV 是单独的 Mandant，人员编号会重复。请选这份工资核算结果是哪家公司的', 'err'); }
  };
  return (
    <>
      {choices.length > 1 && <select className="mz-select" value={chosen} onChange={e => setEntityId(e.target.value)} title="这份 CSV 是哪家公司的工资核算结果（每家公司一个 DATEV Mandant；已停用的公司只在本月还有工资时出现）"
        style={{ width: 200, ...(!chosen ? { borderColor: 'var(--bad)' } : {}) }}>
        {multi && <option value="">导入哪家公司？</option>}{choices.map(e => <option key={e.id} value={e.id}>{label(e)}</option>)}</select>}
      <label className="mz-btn" style={{ cursor: 'pointer' }} onClick={pick}>导入税/社保扣款 CSV{choices.length > 1 && chosenLabel ? `（${chosenLabel}）` : ''}
        <input type="file" accept=".csv,.txt" style={{ display: 'none' }} onChange={e => { if (e.target.files[0]) importCsv(e.target.files[0]); e.target.value = ''; }} /></label>
    </>
  );
}

// ─────────────────────────────────────────────────────────────────────
function Payslips({ token, user }) {
  const showToast = useToast();
  const [period, setPeriod] = useState(lastMonth());
  const [list, setList] = useState(null);
  const [sel, setSel] = useState(null);
  const [checked, setChecked] = useState([]);
  const [entities, setEntities] = useState([]);   // the employer company of each payslip (one payslip per employment relationship)
  const load = () => api(`${F}/payslips?period=${period}`, { token }).then(l => { setList(l); setChecked([]); }).catch(e => showToast(e.message, 'err'));
  const lt = useListTools(list || [], { warehouse: 'warehouse_code' }, token);
  const company = id => { const x = entities.find(en => en.id === id); return x ? (x.short_name || x.name) : (id ? `公司 #${id}` : '未指定公司'); };
  const showCompany = entities.length > 0;
  const COLS = [
    { label: '工资条号', value: 'slip_no' }, { label: '工号', value: 'emp_no' }, { label: '姓名', value: 'emp_name' },
    ...(showCompany ? [{ label: '雇主公司', value: s => company(s.entity_id) }] : []), { label: '仓库', value: 'warehouse_code' },
    { label: 'DATEV PNR', value: s => s.employee?.datev_pnr }, { label: '天数', value: 'work_days', type: 'int' }, { label: '工时', value: 'total_hours', type: 'num', sum: true },
    { label: '税前', value: 'gross', type: 'money', sum: true }, { label: '税/社保', value: 'statutory_total', type: 'money', sum: true },
    { label: '其他扣款', value: s => (s.other_deductions || []).reduce((a, o) => a + o.amount, 0), type: 'money', sum: true },
    { label: '实发', value: 'payout', type: 'money', sum: true }, { label: '状态', value: s => (s.status === 'issued' ? '已签发' : '草稿') },
  ];
  useEffect(() => { load(); }, [period]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { api('/api/v1/group/entities', { token }).then(setEntities).catch(() => setEntities([])); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const generate = async () => {
    try {
      const r = await api(`${F}/payslips/generate`, { method: 'POST', body: { period }, token });
      // employer changes, removed drafts, an old database that keeps one payslip per person: say so, never silently
      const notes = (r.notes || []).filter(n => /雇主公司|劳动关系|PostgreSQL/.test(n));
      showToast(`新建 ${r.created}，更新 ${r.updated}，已签发未改动 ${r.skipped_issued}${r.unverified_timesheets ? `；${r.unverified_timesheets} 条计件 / 卸柜行还没有我方数量确认，这次不发；可在「工资月」页做截止日确认` : ''}`
        + (r.worker_disputed?.length ? `；${r.worker_disputed.length} 条工人有异议的工时按雇主记录照发（「工资月 › 工资闸门」里列出）` : '')
        + (notes.length ? `。${notes.join('；')}` : ''), notes.some(n => /PostgreSQL|对不上/.test(n)) ? 'err' : undefined);
      load();
    }
    catch (e) { showToast(e.message, 'err'); }
  };
  const issue = async (ids) => {
    if (!ids.length) return;
    if (!window.confirm(`签发 ${ids.length} 张工资条？签发后锁定，PDF 存入员工档案，工人可在「我的工资条」查看。`)) return;
    try { const r = await api(`${F}/payslips/issue`, { method: 'POST', body: { ids }, token }); showToast(`已签发 ${r.issued} 张`); load(); }
    catch (e) { showToast(e.message, 'err'); }
  };
  if (!list) return <Loading />;
  const drafts = list.filter(s => s.status === 'draft');
  const sum = (k) => lt.rows.reduce((a, s) => a + (s[k] || 0), 0);
  return (
    <>
      <div className="mz-card" style={{ padding: 12 }}>
        <div className="mz-actions" style={{ flexWrap: 'wrap' }}>
          <input className="mz-input" type="month" value={period} onChange={e => setPeriod(e.target.value)} style={{ width: 150 }} />
          <button className="mz-btn mz-btn-p" onClick={generate}>从已入账工时生成</button>
          <StatutoryImport token={token} period={period} showToast={showToast} onDone={load} />
          <button className="mz-btn" disabled={!checked.length} onClick={() => issue(checked)}>签发所选 {checked.length || ''}</button>
          <button className="mz-btn" disabled={!drafts.length} onClick={() => issue(drafts.map(s => s.id))}>全部签发 {drafts.length || ''}</button>
        </div>
        <div className="mz-hint" style={{ marginTop: 8 }}>
          工资条按本月「已入账」的自有员工工时汇总。税与社保（Lohnsteuer、KV/RV/AV/PV）请以工资核算软件（DATEV 等）的计算结果为准：在明细里录入，或导入 CSV（列：emp_no 或 pnr，lst, soli, kist, kv, rv, av, pv）。未录入时工资条按税前金额出具并注明。
        </div>
      </div>
      <div className="mz-grid mz-g4">
        {[['人数', lt.rows.length], ['税前合计', eur(sum('gross'))], ['法定扣款', eur(sum('statutory_total'))], ['实发合计', eur(sum('payout'))]].map(([l, v]) => (
          <div key={l} className="mz-card"><div className="mz-kpi-l">{l}</div><div className="mz-kpi-v" style={{ fontSize: 22 }}>{v}</div></div>
        ))}
      </div>
      <ListToolbar lt={lt} title={`工资条 ${period}`} columns={COLS} token={token} subtitle={`工资月份 ${period}`}
        bundle={{ label: '打包下载工资条 PDF', disabled: !lt.rows.length, url: () => `${F}/payslips/zip?period=${period}&ids=${lt.rows.map(s => s.id).join(',')}` }} />
      <div className="mz-card" style={{ padding: 0 }}>
        {!list.length ? <div className="mz-empty">本月还没有工资条。先在「工时记录」完成审批入账，再点「从已入账工时生成」。</div> : (
          <div className="mz-scroll"><table className="mz-table">
            <thead><tr>
              <th style={{ width: 28 }}><input type="checkbox" checked={checked.length === drafts.length && drafts.length > 0} onChange={e => setChecked(e.target.checked ? drafts.map(s => s.id) : [])} /></th>
              <th>员工</th><th style={{ textAlign: 'right' }}>工时</th><th style={{ textAlign: 'right' }}>税前</th><th style={{ textAlign: 'right' }}>税/社保</th>
              <th style={{ textAlign: 'right' }}>其他扣款</th><th style={{ textAlign: 'right' }}>实发</th><th>状态</th><th /></tr></thead>
            <tbody>{lt.rows.map(s => {
              const other = (s.other_deductions || []).reduce((a, o) => a + o.amount, 0);
              return (
                <tr key={s.id}>
                  <td><input type="checkbox" disabled={s.status !== 'draft'} checked={checked.includes(s.id)} onChange={e => setChecked(e.target.checked ? [...checked, s.id] : checked.filter(x => x !== s.id))} /></td>
                  <td><div style={{ fontWeight: 500 }}>{s.emp_name}</div><div className="mz-muted">{s.emp_no}{s.employee?.datev_pnr ? ` · PNR ${s.employee.datev_pnr}` : ''}
                    {showCompany && <span title="这张工资条的雇主公司（抬头、LODAS Mandant）：月中换公司的员工每家公司一张"> · {company(s.entity_id)}</span>}</div></td>
                  <td className="mz-num" style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>{s.total_hours} h · {s.work_days} 天</td>
                  <td className="mz-num" style={{ textAlign: 'right' }}>{eur(s.gross)}</td>
                  <td className="mz-num" style={{ textAlign: 'right', color: s.statutory_source === 'none' ? 'var(--og)' : undefined }}>{s.statutory_source === 'none' ? '未录入' : eur(s.statutory_total)}</td>
                  <td className="mz-num" style={{ textAlign: 'right' }}>{other ? eur(other) : '—'}</td>
                  <td className="mz-num" style={{ textAlign: 'right', fontWeight: 600 }}>{eur(s.payout)}</td>
                  <td><Tag color={s.status === 'issued' ? 'var(--gn)' : 'var(--tx3)'}>{s.status === 'issued' ? '已签发' : '草稿'}</Tag></td>
                  <td style={{ whiteSpace: 'nowrap', textAlign: 'right' }}>
                    <button className="mz-btn mz-btn-s" onClick={() => openFile(`${F}/payslips/${s.id}/pdf`, token).catch(e => showToast(e.message, 'err'))}>PDF</button>{' '}
                    <button className="mz-btn mz-btn-s" onClick={() => setSel(s)}>{s.status === 'draft' ? '编辑' : '查看'}</button>
                  </td>
                </tr>
              );
            })}</tbody>
          </table></div>
        )}
      </div>
      {sel && <SlipDrawer slip={sel} token={token} user={user} onClose={() => setSel(null)} onSaved={() => { setSel(null); load(); }} />}
    </>
  );
}

function SlipDrawer({ slip, token, user, onClose, onSaved }) {
  const showToast = useToast();
  const [stat, setStat] = useState(slip.statutory || {});
  const [other, setOther] = useState(slip.other_deductions || []);
  const [notes, setNotes] = useState(slip.notes || '');
  const ro = slip.status !== 'draft';
  const gross = slip.gross;
  const statSum = STAT.reduce((a, [k]) => a + (Number(stat[k]) || 0), 0);
  const otherSum = other.reduce((a, o) => a + (Number(o.amount) || 0), 0);
  const save = async () => {
    try {
      await api(`${F}/payslips/${slip.id}`, { method: 'PUT', token, body: {
        statutory: Object.fromEntries(STAT.map(([k]) => [k, Number(stat[k]) || 0])),
        other_deductions: other.map(o => ({ ...o, amount: Number(o.amount) || 0 })), notes } });
      showToast('已保存'); onSaved();
    } catch (e) { showToast(e.message, 'err'); }
  };
  const revoke = async () => {
    if (!window.confirm('撤回签发？档案中的 PDF 将被移除，工资条回到草稿。')) return;
    try { await api(`${F}/payslips/${slip.id}/revoke`, { method: 'POST', token }); showToast('已撤回'); onSaved(); } catch (e) { showToast(e.message, 'err'); }
  };
  return (
    <Drawer title={`工资条 ${slip.period} · ${slip.emp_name}`} sub={`${slip.slip_no} · ${slip.emp_no}`} onClose={onClose}
      footer={<>
        {ro && user.role === 'admin' && <button className="mz-btn mz-btn-d" style={{ marginRight: 'auto' }} onClick={revoke}>撤回签发</button>}
        <button className="mz-btn" onClick={() => openFile(`${F}/payslips/${slip.id}/pdf`, token).catch(e => showToast(e.message, 'err'))}>预览 PDF</button>
        {!ro && <button className="mz-btn mz-btn-p" onClick={save}>保存</button>}
      </>}>
      <div>
        <div className="mz-section">收入（来自工时记录）</div>
        {slip.earnings.map((e, i) => (
          <div key={i} className="mz-row" style={{ padding: '6px 0' }}>
            <span className="mz-grow">{e.label}</span>
            <span className="mz-muted mz-num">{e.qty != null ? `${e.qty} ${e.unit}` : ''}{e.rate ? ` × €${e.rate}` : ''}</span>
            <span className="mz-num" style={{ width: 90, textAlign: 'right' }}>{eur(e.amount)}</span>
          </div>
        ))}
        <div className="mz-row" style={{ padding: '6px 0', fontWeight: 600 }}><span className="mz-grow">税前合计 Gesamtbrutto</span><span className="mz-num">{eur(gross)}</span></div>
      </div>
      <div>
        <div className="mz-section">法定扣款（员工部分，按工资核算结果录入）</div>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10, marginTop: 8 }}>
          {STAT.map(([k, l]) => (
            <div key={k} className="mz-field"><label>{l}</label>
              <input className="mz-input" type="number" step="0.01" min="0" disabled={ro} value={stat[k] ?? ''} onChange={e => setStat({ ...stat, [k]: e.target.value })} /></div>
          ))}
        </div>
      </div>
      <div>
        <div className="mz-section">其他扣款 / 预支</div>
        {other.map((o, i) => (
          <div key={i} style={{ display: 'flex', gap: 8, marginTop: 8 }}>
            <input className="mz-input mz-grow" disabled={ro || o.auto} value={o.label} onChange={e => setOther(other.map((x, j) => (j === i ? { ...x, label: e.target.value } : x)))} />
            <input className="mz-input" style={{ width: 110 }} type="number" step="0.01" disabled={ro || o.auto} value={o.amount} onChange={e => setOther(other.map((x, j) => (j === i ? { ...x, amount: e.target.value } : x)))} />
            {!ro && !o.auto && <button className="mz-btn mz-btn-s" onClick={() => setOther(other.filter((_, j) => j !== i))}>×</button>}
          </div>
        ))}
        {!ro && <button className="mz-btn mz-btn-s" style={{ marginTop: 8 }} onClick={() => setOther([...other, { label: 'Vorschuss 预支', amount: '' }])}>+ 添加扣款</button>}
      </div>
      <div className="mz-field"><label>备注（显示在工资条上）</label><input className="mz-input" disabled={ro} value={notes} onChange={e => setNotes(e.target.value)} /></div>
      <div className="mz-card" style={{ background: 'var(--bg3)' }}>
        <div className="mz-row" style={{ padding: '3px 0' }}><span className="mz-grow">税前</span><span className="mz-num">{eur(gross)}</span></div>
        <div className="mz-row" style={{ padding: '3px 0' }}><span className="mz-grow">− 税/社保</span><span className="mz-num">{eur(statSum)}</span></div>
        <div className="mz-row" style={{ padding: '3px 0' }}><span className="mz-grow">= 税后</span><span className="mz-num">{eur(gross - statSum)}</span></div>
        <div className="mz-row" style={{ padding: '3px 0' }}><span className="mz-grow">− 其他扣款</span><span className="mz-num">{eur(otherSum)}</span></div>
        <div className="mz-row" style={{ padding: '3px 0', fontWeight: 700 }}><span className="mz-grow">实发 Auszahlung</span><span className="mz-num">{eur(gross - statSum - otherSum)}</span></div>
      </div>
    </Drawer>
  );
}

// ─────────────────────────────────────────────────────────────────────
function SupplierStatements({ token, user }) {
  const showToast = useToast();
  const [period, setPeriod] = useState(lastMonth());
  const [list, setList] = useState(null);
  const [detail, setDetail] = useState(null);
  const canGen = ['admin', 'fin', 'hr'].includes(user.role);
  const load = () => api(`${F}/supplier-statements?period=${period}`, { token }).then(setList).catch(e => showToast(e.message, 'err'));
  const lt = useListTools(list || [], { supplier: 'supplier_id' }, token);
  const COLS = [
    { label: '结算单', value: 'settle_no' }, { label: '供应商', value: 'supplier_name' }, { label: '人数', value: 'employee_count', type: 'int', sum: true },
    { label: '工时', value: 'total_hours', type: 'num', sum: true }, { label: '净额', value: 'net', type: 'money', sum: true },
    { label: '增值税', value: 'vat', type: 'money', sum: true }, { label: '含税', value: 'gross', type: 'money', sum: true },
    { label: '发票号', value: 'invoice_no' }, { label: '发票日期', value: 'invoice_date', type: 'date' }, { label: '状态', value: 'status' },
  ];
  useEffect(() => { load(); }, [period]); // eslint-disable-line react-hooks/exhaustive-deps
  const generate = async () => {
    try { const r = await api('/api/v1/settlements/supplier/generate', { method: 'POST', body: { period }, token }); showToast(`已生成 ${r.generated} 个供应商结算`); load(); }
    catch (e) { showToast(e.message, 'err'); }
  };
  const open = async (s) => {
    try { setDetail({ s, d: await api(`${F}/supplier-statements/${s.id}`, { token }) }); } catch (e) { showToast(e.message, 'err'); }
  };
  if (!list) return <Loading />;
  return (
    <>
      <div className="mz-card" style={{ padding: 12 }}>
        <div className="mz-actions">
          <input className="mz-input" type="month" value={period} onChange={e => setPeriod(e.target.value)} style={{ width: 150 }} />
          {canGen && <button className="mz-btn mz-btn-p" onClick={generate}>按已入账工时生成 / 更新</button>}
        </div>
        <div className="mz-hint" style={{ marginTop: 8 }}>结算单（Leistungsabrechnung）列出供应商每位人员的天数、工时和金额，供应商据此开票；供应商账号登录后可下载自己的结算单。发票号与付款在「月度结算」中登记。</div>
      </div>
      <ListToolbar lt={lt} title={`供应商结算 ${period}`} columns={COLS} token={token} subtitle={`结算月份 ${period}`}
        bundle={{ label: '打包下载结算单 PDF', disabled: !lt.rows.length, url: () => `${F}/supplier-statements/zip?period=${period}${lt.sup && lt.sup !== '__own' ? `&supplier_id=${lt.sup}` : ''}` }} />
      <div className="mz-card" style={{ padding: 0 }}>
        {!list.length ? <div className="mz-empty">本月暂无供应商结算</div> : (
          <div className="mz-scroll"><table className="mz-table">
            <thead><tr><th>结算单</th><th>供应商</th><th style={{ textAlign: 'right' }}>人数</th><th style={{ textAlign: 'right' }}>工时</th>
              <th style={{ textAlign: 'right' }}>净额</th><th style={{ textAlign: 'right' }}>含税</th><th>状态</th><th /></tr></thead>
            <tbody>{lt.rows.map(s => (
              <tr key={s.id}>
                <td className="mz-num mz-muted">{s.settle_no}</td><td style={{ fontWeight: 500 }}>{s.supplier_name}</td>
                <td className="mz-num" style={{ textAlign: 'right' }}>{s.employee_count}</td><td className="mz-num" style={{ textAlign: 'right' }}>{s.total_hours}</td>
                <td className="mz-num" style={{ textAlign: 'right' }}>{eur(s.net)}</td><td className="mz-num" style={{ textAlign: 'right' }}>{eur(s.gross)}</td>
                <td><Tag color={s.status === 'paid' ? 'var(--gn)' : s.status === 'invoiced' ? 'var(--ac)' : 'var(--tx3)'}>{{ draft: '待开票', invoiced: '已开票', paid: '已付款' }[s.status] || s.status}</Tag>{s.invoice_no && <div className="mz-muted">{s.invoice_no}</div>}</td>
                <td style={{ whiteSpace: 'nowrap', textAlign: 'right' }}>
                  <button className="mz-btn mz-btn-s" onClick={() => open(s)}>明细</button>{' '}
                  <button className="mz-btn mz-btn-s" onClick={() => openFile(`${F}/supplier-statements/${s.id}/pdf`, token).catch(e => showToast(e.message, 'err'))}>PDF</button>{' '}
                  <button className="mz-btn mz-btn-s" onClick={() => saveFile(`${F}/supplier-statements/${s.id}/csv`, token, `Leistungsnachweis_${s.settle_no}.csv`).catch(e => showToast(e.message, 'err'))}>工时 CSV</button>
                </td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </div>
      {detail && (
        <Drawer title={detail.d.supplier_name} sub={`${detail.d.settle_no} · ${detail.d.period}`} onClose={() => setDetail(null)}>
          {detail.d.workers.map(w => (
            <div key={w.emp_no} className="mz-row" style={{ padding: '7px 0' }}>
              <span className="mz-grow"><span style={{ fontWeight: 500 }}>{w.name}</span> <span className="mz-muted">{w.emp_no}</span></span>
              <span className="mz-muted mz-num">{w.days} 天 · {w.hours} h</span>
              <span className="mz-num" style={{ width: 90, textAlign: 'right' }}>{eur(w.amount)}</span>
            </div>
          ))}
        </Drawer>
      )}
    </>
  );
}

// ─────────────────────────────────────────────────────────────────────
function Invoices({ token, user }) {
  const showToast = useToast();
  const navigate = useNavigate();
  const [list, setList] = useState(null);
  const [customers, setCustomers] = useState([]);
  const [filter, setFilter] = useState('');
  const [newForm, setNewForm] = useState(null);
  const [customerQuery, setCustomerQuery] = useState('');
  const [customerLookup, setCustomerLookup] = useState(null);
  const [lookupBusy, setLookupBusy] = useState(false);
  const [manualCustomer, setManualCustomer] = useState(null);
  const [savingCustomer, setSavingCustomer] = useState(false);
  const [edit, setEdit] = useState(null);
  const [entities, setEntities] = useState([]);
  const entityName = id => entities.find(e => e.id === id)?.short_name || entities.find(e => e.id === id)?.name || '';
  const canWrite = ['admin', 'fin'].includes(user.role);
  const load = () => api(`${F}/invoices`, { token }).then(setList).catch(e => showToast(e.message, 'err'));
  const lt = useListTools(list || [], { date: i => i.issue_date || (i.created_at || '').slice(0, 10) }, token);
  const COLS = [
    { label: '发票号', value: i => i.invoice_no || `草稿 #${i.id}` }, { label: '开票公司', value: i => entityName(i.entity_id) }, { label: '类型', value: i => (i.kind === 'storno' ? '红字发票' : ({ service_invoice: '服务账单', standard_invoice: '非出口账单', export_invoice: '出口账单', proforma: '形式发票', advance_invoice: '预付款账单', final_invoice: '结算账单' }[i.document_type] || '账单')) },
    { label: '客户', value: 'customer_name' }, { label: 'USt-IdNr.', value: 'customer_vat_id' },
    { label: '服务期间从', value: 'period_from', type: 'date' }, { label: '至', value: 'period_to', type: 'date' },
    { label: '开票日期', value: 'issue_date', type: 'date' }, { label: '到期', value: 'due_date', type: 'date' },
    { label: '净额', value: 'net', type: 'money', sum: true }, { label: '增值税', value: 'vat', type: 'money', sum: true }, { label: '含税', value: 'gross', type: 'money', sum: true },
    { label: '状态', value: i => (i.document_type === 'proforma' && i.status === 'issued' ? '形式发票已签发' : i.overdue ? '逾期' : INV_STATUS[i.status][0]) }, { label: '收款日期', value: 'paid_at', type: 'date' }, { label: '收款金额', value: 'paid_amount', type: 'money', sum: true },
  ];
  useEffect(() => { load(); api(`${F}/customers`, { token }).then(setCustomers).catch(() => {}); api('/api/v1/group/entities', { token }).then(setEntities).catch(() => {}); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Qonto-style company picker: show local matches immediately and debounce registry enrichment while typing.
  useEffect(() => {
    const q = customerQuery.trim();
    if (!newForm || newForm.customer_id || manualCustomer || q.length < 3) {
      setLookupBusy(false);
      if (q.length < 3 || newForm?.customer_id) setCustomerLookup(null);
      return undefined;
    }
    let active = true;
    const timer = setTimeout(() => {
      setLookupBusy(true);
      api(`${F}/customers/lookup?q=${encodeURIComponent(q)}`, { token })
        .then(result => { if (active) setCustomerLookup(result); })
        .catch(() => {})
        .finally(() => { if (active) setLookupBusy(false); });
    }, 450);
    return () => { active = false; clearTimeout(timer); };
  }, [customerQuery, Boolean(newForm), newForm?.customer_id, Boolean(manualCustomer), token]); // eslint-disable-line react-hooks/exhaustive-deps

  const lookupCustomer = async () => {
    const q = customerQuery.trim();
    if (q.length < 2) { showToast('请输入至少 2 个字符的公司名称', 'err'); return; }
    setLookupBusy(true);
    try { setCustomerLookup(await api(`${F}/customers/lookup?q=${encodeURIComponent(q)}`, { token })); }
    catch (e) { showToast(e.message, 'err'); }
    finally { setLookupBusy(false); }
  };
  const chooseCustomer = (c) => {
    setCustomerQuery(c.name);
    setCustomerLookup(null);
    setNewForm(prev => ({ ...prev, customer_id: c.id, tax_treatment: c.reverse_charge ? 'reverse_charge' : prev.tax_treatment }));
    setManualCustomer(null);
  };
  const saveInlineCustomer = async () => {
    if (!manualCustomer?.name?.trim()) { showToast('请填写公司法定名称', 'err'); return; }
    setSavingCustomer(true);
    try {
      const body = {
        ...manualCustomer, name: manualCustomer.name.trim(),
        address: manualCustomer.address?.trim() || null, country: (manualCustomer.country || 'DE').toUpperCase(),
        vat_id: manualCustomer.vat_id?.trim() || null, email: manualCustomer.email?.trim() || null,
        phone: manualCustomer.phone?.trim() || null, company_number: manualCustomer.company_number?.trim() || null,
        legal_form: manualCustomer.legal_form?.trim() || null, registry_source: manualCustomer.registry_source || null,
        payment_days: manualCustomer.payment_days === '' || manualCustomer.payment_days == null ? null : Number(manualCustomer.payment_days),
        contact: null, reverse_charge: false, buyer_reference: null, warehouse_codes: [], datev_account: null, is_active: true, notes: null,
      };
      const c = await api(`${F}/customers`, { method: 'POST', token, body });
      setCustomers(prev => [...prev, c]);
      chooseCustomer(c);
      showToast('客户档案已建立并选入账单');
    } catch (e) { showToast(e.message, 'err'); }
    finally { setSavingCustomer(false); }
  };
  const createDraft = async () => {
    if (!newForm?.customer_id) { showToast('请先选择或建立客户档案', 'err'); return; }
    try {
      const payload = { ...newForm, entity_id: newForm.entity_id ? Number(newForm.entity_id) : null, service_date: newForm.service_date || null, delivery_country: newForm.delivery_country || null, export_reference: newForm.export_reference || null, purchase_order: newForm.purchase_order || null, tax_explanation: newForm.tax_explanation || null };
      const r = await api(`${F}/invoices/draft`, { method: 'POST', token, body: payload });
      setNewForm(null); load(); setEdit({ ...r });
    } catch (e) { showToast(e.message, 'err'); }
  };
  const openInv = async (i) => { try { setEdit(await api(`${F}/invoices/${i.id}`, { token })); } catch (e) { showToast(e.message, 'err'); } };
  if (!list) return <Loading />;
  const shown = lt.rows.filter(i => !filter || (filter === 'overdue' ? i.overdue : i.status === filter));
  const open = list.filter(i => i.status === 'issued' && i.kind === 'invoice' && i.document_type !== 'proforma');
  const [pf, pt] = monthRange(lastMonth());
  const drafts = list.filter(i => i.status === 'draft'), overdue = list.filter(i => i.overdue), paid = list.filter(i => i.status === 'paid');
  const steps = [
    { label: '草稿', sub: drafts.length ? `${drafts.length} 张` : '没有', state: drafts.length ? 'cur' : 'done', help: '「新建账单」按客户和月份从已入账工时 / 柜量生成草稿，选开票公司；草稿可以改行项目。', onClick: () => setFilter('draft') },
    { label: '开具', sub: `${list.filter(i => i.invoice_no).length} 张已开具`, state: list.some(i => i.invoice_no) ? 'done' : 'todo', help: '打开草稿 › 开具：生成正式发票号、PDF 和 XRechnung，之后不能改，只能红字冲销重开。' },
    { label: '发送客户', state: open.length || paid.length ? 'done' : 'todo', help: '把 PDF 或 XRechnung（客户要求电子发票时）发给客户，或「打包下载发票 PDF」。' },
    { label: '待收款', sub: open.length ? `${open.length} 张 · ${eur(open.reduce((a, i) => a + i.gross, 0))}` : '没有', n: open.length, state: open.length ? 'cur' : 'done', help: '到期日前后看银行到账；收到款项打开发票登记收款日期和金额。', onClick: () => setFilter('issued') },
    { label: '逾期催收', sub: overdue.length ? `${overdue.length} 张逾期` : '无', state: overdue.length ? 'bad' : 'done', help: '逾期的先电话，再用「行政流转 › 客户催款通知」发书面催款；回款长期拖延考虑保理或信用保险（见指导书）。', onClick: () => setFilter('overdue') },
    { label: '已收款', sub: paid.length ? `${paid.length} 张` : '', state: paid.length ? 'done' : 'todo', help: '收款登记后发票进入已收款；DATEV 导出时随记账凭证给税务师。' },
  ];
  return (
    <>
      <ProcessGuide title="甲方账单的流程" page="甲方账单" path="/finance?tab=invoices" token={token} steps={steps} jamAt={8}
        facts={{ 草稿: drafts.length, 待收款: open.length, 待收款金额: open.reduce((a, i) => a + i.gross, 0), 逾期: overdue.length, 已收款: paid.length }}
        warnings={overdue.slice(0, 8).map(i => `${i.invoice_no} ${i.customer_name} 逾期（到期 ${i.due_date}）`)} />
      <div className="mz-grid mz-g4">
        <div className="mz-card"><div className="mz-kpi-l">待收款</div><div className="mz-kpi-v" style={{ fontSize: 22 }}>{eur(open.reduce((a, i) => a + i.gross, 0))}</div><div className="mz-kpi-n">{open.length} 张</div></div>
        <div className="mz-card"><div className="mz-kpi-l">已逾期</div><div className="mz-kpi-v" style={{ fontSize: 22, color: list.some(i => i.overdue) ? 'var(--rd)' : undefined }}>{eur(list.filter(i => i.overdue).reduce((a, i) => a + i.gross, 0))}</div><div className="mz-kpi-n">{list.filter(i => i.overdue).length} 张</div></div>
        <div className="mz-card"><div className="mz-kpi-l">草稿</div><div className="mz-kpi-v" style={{ fontSize: 22 }}>{list.filter(i => i.status === 'draft').length}</div><div className="mz-kpi-n">未开具</div></div>
        <div className="mz-card"><div className="mz-kpi-l">已收款（全部）</div><div className="mz-kpi-v" style={{ fontSize: 22 }}>{eur(list.filter(i => i.status === 'paid').reduce((a, i) => a + i.paid_amount, 0))}</div></div>
      </div>
      <div className="mz-card" style={{ padding: 12 }}>
        <div className="mz-actions" style={{ justifyContent: 'space-between', flexWrap: 'wrap' }}>
          <div className="mz-seg">
            {[['', '全部'], ['draft', '草稿'], ['issued', '待收款'], ['overdue', '逾期'], ['paid', '已收款'], ['cancelled', '已作废']].map(([k, l]) => (
              <button key={k} className={filter === k ? 'on' : ''} onClick={() => setFilter(k)}>{l}</button>
            ))}
          </div>
          {canWrite && <button className="mz-btn mz-btn-p" onClick={() => {
            setCustomerQuery(''); setCustomerLookup(null); setManualCustomer(null);
            setNewForm({ customer_id: null, entity_id: '', period_from: pf, period_to: pt, include: { hours: true, containers: true, operations: false }, document_type: 'service_invoice', supply_type: 'service', tax_treatment: 'domestic_standard', tax_explanation: '', delivery_country: '', export_reference: '', purchase_order: '', service_date: null });
          }}>新建账单</button>}
        </div>
      </div>
      <ListToolbar lt={{ ...lt, rows: shown }} title="甲方账单" columns={COLS} token={token} dateLabel="开票日期"
        bundle={{ label: '打包下载发票 PDF', disabled: !shown.some(i => i.invoice_no), title: '仅已开具的发票',
          url: () => `${F}/invoices/zip?ids=${shown.filter(i => i.invoice_no).map(i => i.id).join(',')}` }} />
      <div className="mz-card" style={{ padding: 0 }}>
        {!shown.length ? <div className="mz-empty">{customers.length ? '暂无账单' : '先在「客户」页添加甲方并关联仓库，再按月生成账单。'}</div> : (
          <div className="mz-scroll"><table className="mz-table">
            <thead><tr><th>发票号</th><th>客户</th><th>服务期间</th><th>开票 / 到期</th><th style={{ textAlign: 'right' }}>净额</th><th style={{ textAlign: 'right' }}>含税</th><th>状态</th><th /></tr></thead>
            <tbody>{shown.map(i => (
              <tr key={i.id} style={{ cursor: 'pointer' }} onClick={() => openInv(i)}>
                <td className="mz-num">{i.invoice_no || <span className="mz-muted">草稿 #{i.id}</span>}{i.kind === 'storno' && <div className="mz-muted">红字发票</div>}</td>
                <td style={{ fontWeight: 500 }}>{i.customer_name}</td>
                <td className="mz-num mz-muted">{i.period_from} → {i.period_to}</td>
                <td className="mz-num">{i.issue_date || '—'}<div className="mz-muted" style={{ color: i.overdue ? 'var(--rd)' : undefined }}>{i.due_date ? `到期 ${i.due_date}` : ''}</div></td>
                <td className="mz-num" style={{ textAlign: 'right' }}>{eur(i.net)}</td>
                <td className="mz-num" style={{ textAlign: 'right', fontWeight: 600 }}>{eur(i.gross)}</td>
                <td><Tag color={i.document_type === 'proforma' ? 'var(--tx3)' : i.overdue ? 'var(--rd)' : INV_STATUS[i.status][1]}>{i.document_type === 'proforma' && i.status === 'issued' ? '形式发票已签发' : i.overdue ? '逾期' : INV_STATUS[i.status][0]}</Tag></td>
                <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}><button className="mz-btn mz-btn-s" onClick={e => { e.stopPropagation(); openFile(`${F}/invoices/${i.id}/pdf`, token).catch(x => showToast(x.message, 'err')); }}>PDF</button>
                  {i.status === 'issued' && i.invoice_no && <>{' '}<button className="mz-btn mz-btn-s" title="跳到「邮件与信函 › 发邮件」：发票 PDF 和客户邮箱已带上" onClick={e => { e.stopPropagation(); const q = new URLSearchParams({ tab: 'compose', attach: `invoice:${i.id}`, attach_name: `${i.invoice_no}.pdf`, to: customers.find(c => c.id === i.customer_id)?.email || '', subject: `Rechnung ${i.invoice_no}`, related_type: 'invoice', related_id: String(i.id), related_label: i.invoice_no }); navigate(`/mail?${q}`); }}>发邮件</button></>}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </div>

      {newForm && (
        <Drawer title="新建甲方账单" onClose={() => setNewForm(null)} width={460}
          footer={<><button className="mz-btn" onClick={() => { setNewForm(null); setManualCustomer(null); setCustomerLookup(null); }}>取消</button><button className="mz-btn mz-btn-p" disabled={!newForm.customer_id} title={!newForm.customer_id ? '请先选择或建立客户档案' : ''} onClick={createDraft}>生成草稿</button></>}>
          <div className="mz-field"><label>客户公司名称</label>
            <div className="mz-actions">
              <input className="mz-input" value={customerQuery} onChange={e => { setCustomerQuery(e.target.value); setCustomerLookup(null); setNewForm(prev => ({ ...prev, customer_id: null })); }} placeholder="输入法定公司名、公司登记号或 USt-IdNr." />
              <button className="mz-btn" disabled={lookupBusy} onClick={lookupCustomer}>{lookupBusy ? '查找中…' : '查找公司信息'}</button>
            </div>
            {customers.filter(c => c.is_active && customerQuery.trim() && (c.name + ' ' + (c.vat_id || '') + ' ' + (c.company_number || '')).toLowerCase().includes(customerQuery.toLowerCase())).slice(0, 8).map(c =>
              <button key={c.id} type="button" className="mz-row" style={{ width: '100%', border: 0, background: c.id === newForm.customer_id ? 'var(--bg3)' : 'transparent', padding: 8, textAlign: 'left' }}
                onClick={() => chooseCustomer(c)}>
                <span className="mz-grow"><b>{c.name}</b><small className="mz-muted" style={{ display: 'block' }}>{c.address?.replace(/\n/g, ', ')}{c.vat_id ? ' · ' + c.vat_id : ''}</small></span><span className="mz-muted">{c.warehouse_codes.join(', ') || '手工明细'}</span>
              </button>)}
            {customerLookup?.registry?.length > 0 && <div className="mz-card" style={{ padding: 8, marginTop: 6 }}>
              <div className="mz-hint">企业登记匹配（核验后建立客户档案）</div>
              {customerLookup.registry.map((x, i) => <div key={x.company_number || i} className="mz-row" style={{ padding: 8 }}>
                <span className="mz-grow"><b>{x.name}</b><small className="mz-muted" style={{ display: 'block' }}>{x.address || '无登记地址'} · {x.company_number || '无登记号'}{x.legal_form ? ' · ' + x.legal_form : ''}</small></span>
                <button className="mz-btn mz-btn-s" type="button" onClick={() => setManualCustomer({ name: x.name || customerQuery, address: x.address || '', country: x.country || 'DE', vat_id: '', email: '', phone: '', company_number: x.company_number || '', legal_form: x.legal_form || '', registry_source: x.registry_source || '', payment_days: '' })}>核对并建立</button>
              </div>)}
            </div>}
            {customerLookup?.warning && <div className="mz-hint" style={{ color: 'var(--og)' }}>{customerLookup.warning}</div>}
            {customerLookup && !customerLookup.registry_configured && <div className="mz-hint">企业登记服务未配置；可直接手工建立客户档案。登记服务只提供公开登记字段，USt-IdNr.、邮箱、电话和付款期需人工核验填写。</div>}
            <button className="mz-btn mz-btn-s" style={{ marginTop: 8 }} type="button" onClick={() => setManualCustomer({ name: customerQuery.trim(), address: '', country: 'DE', vat_id: '', email: '', phone: '', company_number: '', legal_form: '', registry_source: '', payment_days: '' })}>手工录入新公司</button>
            {manualCustomer && <div className="mz-card" style={{ padding: 10, marginTop: 8 }}>
              <div className="mz-section">确认客户抬头资料</div>
              <div className="mz-field"><label>法定公司名称 *</label><input className="mz-input" value={manualCustomer.name} onChange={e => setManualCustomer({ ...manualCustomer, name: e.target.value })} /></div>
              <div className="mz-field"><label>地址</label><textarea className="mz-input" style={{ height: 58, padding: 8 }} value={manualCustomer.address} onChange={e => setManualCustomer({ ...manualCustomer, address: e.target.value })} /></div>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
                <div className="mz-field"><label>国家代码</label><input className="mz-input" maxLength={2} value={manualCustomer.country} onChange={e => setManualCustomer({ ...manualCustomer, country: e.target.value.toUpperCase() })} /></div>
                <div className="mz-field"><label>USt-IdNr.（人工核验）</label><input className="mz-input" value={manualCustomer.vat_id} onChange={e => setManualCustomer({ ...manualCustomer, vat_id: e.target.value })} /></div>
                <div className="mz-field"><label>邮箱</label><input className="mz-input" type="email" value={manualCustomer.email} onChange={e => setManualCustomer({ ...manualCustomer, email: e.target.value })} /></div>
                <div className="mz-field"><label>电话</label><input className="mz-input" value={manualCustomer.phone} onChange={e => setManualCustomer({ ...manualCustomer, phone: e.target.value })} /></div>
                <div className="mz-field"><label>公司登记号</label><input className="mz-input" value={manualCustomer.company_number} onChange={e => setManualCustomer({ ...manualCustomer, company_number: e.target.value })} /></div>
                <div className="mz-field"><label>法律形式</label><input className="mz-input" value={manualCustomer.legal_form} onChange={e => setManualCustomer({ ...manualCustomer, legal_form: e.target.value })} /></div>
                <div className="mz-field"><label>付款期（天）</label><input className="mz-input" type="number" min="0" max="365" value={manualCustomer.payment_days} onChange={e => setManualCustomer({ ...manualCustomer, payment_days: e.target.value })} /></div>
              </div>
              <div className="mz-actions"><button className="mz-btn mz-btn-p" type="button" disabled={savingCustomer} onClick={saveInlineCustomer}>{savingCustomer ? '保存中…' : '建立客户档案并选择'}</button><button className="mz-btn" type="button" onClick={() => setManualCustomer(null)}>取消</button></div>
            </div>}
            <div className="mz-hint">输入至少 3 个字符后会自动搜索已保存客户和登记来源；选择公司后先核对再保存。登记来源通常只提供法定名称、地址、登记号和法律形式；USt-IdNr.、邮箱、电话、付款期、Leitweg-ID 和仓库关联不能仅凭公司名可靠推断，需人工核验或补录。</div>
          </div>
          <div className="mz-field"><label>票据模板</label>
            {entities.length > 0 && <select className="mz-select" value={newForm.entity_id} onChange={e => setNewForm({ ...newForm, entity_id: e.target.value })} style={{ marginBottom: 6 }}>
              <option value="">开票公司：按客户合同自动</option>{entities.filter(e => e.status === 'active').map(e => <option key={e.id} value={e.id}>开票公司：{e.name}</option>)}</select>}
            <select className="mz-select" value={newForm.document_type} onChange={e => setNewForm({ ...newForm, document_type: e.target.value, tax_treatment: e.target.value === 'proforma' ? 'no_vat' : newForm.tax_treatment })}>
              <option value="service_invoice">服务账单 / Dienstleistungsrechnung</option>
              <option value="standard_invoice">非出口账单 / Rechnung Inland</option>
              <option value="export_invoice">出口/国际账单 / Auslandsrechnung</option>
              <option value="proforma">形式发票 / Proformarechnung</option>
              <option value="advance_invoice">预付款账单 / Anzahlungsrechnung</option>
              <option value="final_invoice">结算账单 / Schlussrechnung</option>
            </select></div>
          <div className="mz-field"><label>交易内容（税务校验）</label><select className="mz-select" value={newForm.supply_type} onChange={e => setNewForm({ ...newForm, supply_type: e.target.value })}>
            <option value="service">服务（仓储、人力、处理等）</option><option value="goods">货物交付</option>
          </select></div>
          <div className="mz-field"><label>税务处理（不依据客户国家自动推断）</label>
            <select className="mz-select" disabled={newForm.document_type === 'proforma'} value={newForm.tax_treatment} onChange={e => setNewForm({ ...newForm, tax_treatment: e.target.value })}>
              <option value="domestic_standard">德国标准税率（系统当前税率）</option>
              <option value="domestic_reduced">德国优惠税率（7%）</option>
              <option value="reverse_charge">反向征收 / § 13b（需人工核验）</option>
              <option value="intra_community_zero">欧盟货物跨境零税率（需人工核验）</option>
              <option value="export_zero">第三国货物出口零税率（需证据）</option>
              <option value="exempt">免税（填写依据）</option>
              <option value="no_vat">不显示增值税（填写原因）</option>
            </select></div>
          {newForm.document_type === 'export_invoice' && <div className="mz-field"><label>交付/目的国家</label><input className="mz-input" maxLength={2} value={newForm.delivery_country || ''} onChange={e => setNewForm({ ...newForm, delivery_country: e.target.value.toUpperCase() })} placeholder="例如 CN" /></div>}
          {['export_zero', 'intra_community_zero', 'exempt', 'no_vat', 'reverse_charge'].includes(newForm.tax_treatment) && newForm.document_type !== 'proforma' && <div className="mz-field"><label>税务依据 / 发票说明</label><textarea className="mz-input" style={{ height: 60, padding: 8 }} value={newForm.tax_explanation || ''} onChange={e => setNewForm({ ...newForm, tax_explanation: e.target.value })} /></div>}
          {newForm.tax_treatment === 'export_zero' && <div className="mz-field"><label>出口或运输证据参考号</label><input className="mz-input" value={newForm.export_reference || ''} onChange={e => setNewForm({ ...newForm, export_reference: e.target.value })} /></div>}
          <div className="mz-field"><label>客户采购订单号（可选）</label><input className="mz-input" value={newForm.purchase_order || ''} onChange={e => setNewForm({ ...newForm, purchase_order: e.target.value })} /></div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
            <div className="mz-field"><label>服务期间从</label><input className="mz-input" type="date" value={newForm.period_from} onChange={e => setNewForm({ ...newForm, period_from: e.target.value })} /></div>
            <div className="mz-field"><label>至</label><input className="mz-input" type="date" value={newForm.period_to} onChange={e => setNewForm({ ...newForm, period_to: e.target.value })} /></div>
          </div>
          <div className="mz-section">计费来源</div>
          {[['hours', '工时（仓库已审批）× 仓库客户时薪'], ['containers', '装卸柜（已审批）× 柜型单价'], ['operations', '计件作业（已确认）× 作业类型客户单价']].map(([k, l]) => (
            <label key={k} className="mz-switch">{l}<input type="checkbox" checked={!!newForm.include[k]} onChange={e => setNewForm({ ...newForm, include: { ...newForm.include, [k]: e.target.checked } })} /></label>
          ))}
          <div className="mz-hint">单价取自「仓库价格配置」与「作业类型」中的客户单价；同一项工作不要同时按工时和计件计费。生成后可逐行修改、增删明细。</div>
        </Drawer>
      )}
      {edit && <InvoiceDrawer key={`${edit.id}-${edit.status}-${edit.updated_at}`} inv={edit} token={token} canWrite={canWrite} entities={entities} customers={customers} onClose={() => setEdit(null)} onChange={(x) => { load(); if (x) setEdit(x); else setEdit(null); }} />}
    </>
  );
}

function InvoiceDrawer({ inv, token, canWrite, entities = [], customers = [], onClose, onChange }) {
  const showToast = useToast();
  // intercompany draft (集团 › 内部结算: group customer, note "Konzernüberlassung…" / "Konzernumlage…"): its issuer is the
  // lender and stays (PUT /entity refuses): the statement finds the invoice by issuer, another one would bill the hours again
  const intercompany = inv.kind === 'invoice' && /^(Konzernüberlassung|Konzernumlage)/.test(inv.notes || '')
    && !!customers.find(c => c.id === inv.customer_id)?.group_entity_id;
  const [lines, setLines] = useState(inv.lines.map(l => ({ ...l })));
  const [notes, setNotes] = useState(inv.notes || '');
  const initialMeta = {
    document_type: inv.document_type || 'service_invoice',
    supply_type: inv.supply_type || 'service',
    tax_treatment: inv.tax_treatment || (inv.reverse_charge ? 'reverse_charge' : 'domestic_standard'),
    tax_explanation: inv.tax_explanation || '', delivery_country: inv.delivery_country || '',
    export_reference: inv.export_reference || '', purchase_order: inv.purchase_order || '',
    service_date: inv.service_date || null,
  };
  const [meta, setMeta] = useState(initialMeta);
  const draft = inv.status === 'draft';
  const net = lines.reduce((a, l) => a + Math.round((Number(l.qty) || 0) * (Number(l.unit_price) || 0) * 100) / 100, 0);
  const taxRate = meta.tax_treatment === 'domestic_reduced' ? 0.07 : (meta.tax_treatment === 'domestic_standard' ? inv.vat_rate : 0);
  const reverseCharge = meta.tax_treatment === 'reverse_charge';
  const vat = reverseCharge ? 0 : Math.round(net * taxRate * 100) / 100;
  const docLabel = ({ service_invoice: '服务账单', standard_invoice: '非出口账单', export_invoice: '出口账单', proforma: '形式发票', advance_invoice: '预付款账单', final_invoice: '结算账单' })[meta.document_type] || '账单';
  const dirty = JSON.stringify(lines) !== JSON.stringify(inv.lines) || notes !== (inv.notes || '') || JSON.stringify(meta) !== JSON.stringify(initialMeta);
  const call = async (path, body, msg) => {
    try { const r = await api(`${F}/invoices/${inv.id}${path}`, { method: 'POST', token, body }); showToast(msg); onChange((r.storno || r.cancelled) ? null : r); }
    catch (e) { showToast(e.message, 'err'); }
  };
  const save = async () => {
    try { const r = await api(`${F}/invoices/${inv.id}`, { method: 'PUT', token, body: { ...meta, service_date: meta.service_date || null, lines, notes } }); showToast('已保存'); onChange(r); }
    catch (e) { showToast(e.message, 'err'); }
  };
  const issue = async () => {
    if (dirty) { showToast('请先保存修改', 'err'); return; }
    if (!window.confirm(meta.document_type === 'proforma' ? '签发形式发票后将分配 PF 编号并锁定；该文件不进入应收和税务导出。确定签发？' : '正式开具后将分配发票号并锁定，纠错需要红字发票。请确认客户、明细、税务类型和证据均已核验。确定开具？')) return;
    call('/issue', {}, meta.document_type === 'proforma' ? '形式发票已签发' : '账单已开具');
  };
  const del = async () => {
    if (!window.confirm('删除此草稿？')) return;
    try { await api(`${F}/invoices/${inv.id}`, { method: 'DELETE', token }); showToast('已删除'); onChange(null); } catch (e) { showToast(e.message, 'err'); }
  };
  // draft only (PUT /entity): the issuer decides letterhead, number series and which advance invoices a final invoice deducts
  const setEntity = async (entityId) => {
    if (!entityId) return;
    if (dirty) { showToast('请先保存修改，再改开票公司（改公司后会按新公司重新计算预付款扣除）', 'err'); return; }
    try { const r = await api(`${F}/invoices/${inv.id}/entity`, { method: 'PUT', token, body: { entity_id: Number(entityId) } }); showToast(meta.document_type === 'final_invoice' ? '开票公司已更改，预付款扣除已按新公司重新计算' : '开票公司已更改'); onChange(r); }
    catch (e) { showToast(e.message, 'err'); }
  };
  const cancel = () => { const r = window.prompt('作废原因（会写在红字发票上）：'); if (r && r.trim().length >= 2) call('/cancel', { reason: r.trim() }, '已作废并生成红字发票'); };
  const paid = () => { const d = window.prompt('收款日期（YYYY-MM-DD）：', new Date().toISOString().slice(0, 10)); if (d) call('/paid', { paid_at: d }, '已登记收款'); };
  const set = (i, k, v) => setLines(lines.map((l, j) => (j === i ? { ...l, [k]: v } : l)));
  return (
    <Drawer width={860} title={inv.invoice_no ? ((inv.kind === 'storno' ? '红字发票' : docLabel) + ' ' + inv.invoice_no) : (docLabel + '草稿 #' + inv.id)}
      sub={inv.customer_name + ' · ' + inv.period_from + ' → ' + inv.period_to + (reverseCharge ? ' · § 13b 反向征收' : '')} onClose={onClose}
      footer={<>
        {draft && canWrite && <button className="mz-btn mz-btn-d" style={{ marginRight: 'auto' }} onClick={del}>删除草稿</button>}
        {!draft && canWrite && inv.kind === 'invoice' && inv.status !== 'cancelled' && <button className="mz-btn mz-btn-d" style={{ marginRight: 'auto' }} onClick={cancel}>{meta.document_type === 'proforma' ? '撤销形式发票' : '作废（红字发票）'}</button>}
        <button className="mz-btn" onClick={() => openFile(`${F}/invoices/${inv.id}/pdf`, token).catch(e => showToast(e.message, 'err'))}>{draft ? '预览 PDF' : 'PDF'}</button>
        {!draft && meta.document_type !== 'proforma' && ['domestic_standard','domestic_reduced','reverse_charge'].includes(meta.tax_treatment) && <button className="mz-btn" onClick={() => saveFile(`${F}/invoices/${inv.id}/xrechnung`, token, `${inv.invoice_no}_xrechnung.xml`).catch(e => showToast(e.message, 'err'))}>XRechnung</button>}
        {!draft && canWrite && inv.status === 'issued' && inv.kind === 'invoice' && meta.document_type !== 'proforma' && <button className="mz-btn mz-btn-p" onClick={paid}>登记收款</button>}
        {draft && canWrite && <button className="mz-btn" disabled={!dirty} onClick={save}>保存</button>}
        {draft && canWrite && <button className="mz-btn mz-btn-p" onClick={issue}>{meta.document_type === 'proforma' ? '签发形式发票' : '开具账单'}</button>}
      </>}>
      {inv.warnings?.length > 0 && <div className="mz-card" style={{ background: 'var(--bg3)', padding: 10 }}>{inv.warnings.map(w => <div key={w} className="mz-hint" style={{ color: 'var(--og)' }}>⚠ {w}</div>)}</div>}
      {draft && <div className="mz-card" style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10, padding: 12 }}>
        {entities.length > 0 && intercompany && <div className="mz-hint" style={{ gridColumn: '1 / -1' }}>开票公司：{entities.find(e => e.id === inv.entity_id)?.name || '—'}（集团内部发票的开票公司由内部结算决定，不能改）</div>}
        {entities.length > 0 && !intercompany && <div className="mz-field" style={{ gridColumn: '1 / -1' }}><label>开票公司（抬头、发票编号、可扣的预付款都跟着公司）</label>
          <select className="mz-select" disabled={!canWrite} value={inv.entity_id || ''} onChange={e => setEntity(e.target.value)}>
            {!inv.entity_id && <option value="">未选择（开具前必须选）</option>}
            {entities.filter(e => e.status === 'active' || e.id === inv.entity_id).map(e => <option key={e.id} value={e.id}>{e.name}{e.status !== 'active' ? '（已停用）' : ''}</option>)}
          </select></div>}
        <div className="mz-field"><label>票据模板</label><select className="mz-select" value={meta.document_type} onChange={e => setMeta({ ...meta, document_type: e.target.value, tax_treatment: e.target.value === 'proforma' ? 'no_vat' : meta.tax_treatment })}>
          <option value="service_invoice">服务账单</option><option value="standard_invoice">非出口账单</option><option value="export_invoice">出口/国际账单</option><option value="proforma">形式发票</option><option value="advance_invoice">预付款账单</option><option value="final_invoice">结算账单</option>
        </select></div>
        <div className="mz-field"><label>交易内容（税务校验）</label><select className="mz-select" value={meta.supply_type} onChange={e => setMeta({ ...meta, supply_type: e.target.value })}>
          <option value="service">服务（仓储、人力、处理等）</option><option value="goods">货物交付</option>
        </select></div>
        <div className="mz-field"><label>税务处理</label><select className="mz-select" disabled={meta.document_type === 'proforma'} value={meta.tax_treatment} onChange={e => setMeta({ ...meta, tax_treatment: e.target.value })}>
          <option value="domestic_standard">德国标准税率</option><option value="domestic_reduced">德国 7%</option><option value="reverse_charge">§ 13b 反向征收</option><option value="intra_community_zero">欧盟货物跨境零税率</option><option value="export_zero">第三国货物出口零税率</option><option value="exempt">免税</option><option value="no_vat">不显示增值税</option>
        </select></div>
        {meta.document_type === 'export_invoice' && <div className="mz-field"><label>交付/目的国家</label><input className="mz-input" maxLength={2} value={meta.delivery_country} onChange={e => setMeta({ ...meta, delivery_country: e.target.value.toUpperCase() })} /></div>}
        {meta.tax_treatment === 'export_zero' && <div className="mz-field"><label>出口/运输证据参考号</label><input className="mz-input" value={meta.export_reference} onChange={e => setMeta({ ...meta, export_reference: e.target.value })} /></div>}
        {['export_zero','intra_community_zero','exempt','no_vat','reverse_charge'].includes(meta.tax_treatment) && meta.document_type !== 'proforma' && <div className="mz-field" style={{ gridColumn: '1 / -1' }}><label>税务依据说明（必填）</label><textarea className="mz-input" style={{ height: 54, padding: 8 }} value={meta.tax_explanation} onChange={e => setMeta({ ...meta, tax_explanation: e.target.value })} /></div>}
        <div className="mz-field"><label>交付/服务日期</label><input className="mz-input" type="date" value={meta.service_date || ''} onChange={e => setMeta({ ...meta, service_date: e.target.value || null })} /></div>
        <div className="mz-field"><label>客户采购订单号</label><input className="mz-input" value={meta.purchase_order} onChange={e => setMeta({ ...meta, purchase_order: e.target.value })} /></div>
        <div className="mz-hint" style={{ gridColumn: '1 / -1' }}>跨境服务、出口免税与反向征收必须按实际交易判断并保存凭证；系统不会仅凭客户所在国家自动设为 0% VAT。</div>
      </div>}
      <div className="mz-scroll"><table className="mz-table">
        <thead><tr><th>服务内容（发票上显示）</th><th style={{ width: 90, textAlign: 'right' }}>数量</th><th style={{ width: 80 }}>单位</th><th style={{ width: 100, textAlign: 'right' }}>单价 €</th><th style={{ width: 100, textAlign: 'right' }}>金额</th>{draft && <th style={{ width: 30 }} />}</tr></thead>
        <tbody>{lines.map((l, i) => (
          <tr key={i}>
            <td>{draft ? <input className="mz-input" style={{ width: '100%' }} value={l.description} onChange={e => set(i, 'description', e.target.value)} /> : l.description}</td>
            <td style={{ textAlign: 'right' }}>{draft ? <input className="mz-input" style={{ width: 80, textAlign: 'right' }} type="number" step="any" value={l.qty} onChange={e => set(i, 'qty', e.target.value)} /> : l.qty}</td>
            <td>{draft ? <input className="mz-input" style={{ width: 70 }} value={l.unit} onChange={e => set(i, 'unit', e.target.value)} /> : l.unit}</td>
            <td style={{ textAlign: 'right' }}>{draft ? <input className="mz-input" style={{ width: 90, textAlign: 'right' }} type="number" step="any" value={l.unit_price} onChange={e => set(i, 'unit_price', e.target.value)} /> : eur(l.unit_price)}</td>
            <td className="mz-num" style={{ textAlign: 'right', color: !Number(l.unit_price) ? 'var(--rd)' : undefined }}>{eur((Number(l.qty) || 0) * (Number(l.unit_price) || 0))}</td>
            {draft && <td><button className="mz-link" onClick={() => setLines(lines.filter((_, j) => j !== i))}>×</button></td>}
          </tr>
        ))}</tbody>
      </table></div>
      {draft && <button className="mz-btn mz-btn-s" style={{ alignSelf: 'flex-start' }} onClick={() => setLines([...lines, { description: '', qty: 1, unit: 'pauschal', unit_price: 0, source: 'manual' }])}>+ 添加明细</button>}
      <div style={{ alignSelf: 'flex-end', minWidth: 260 }}>
        <div className="mz-row" style={{ padding: '3px 0' }}><span className="mz-grow">净额 Summe netto</span><span className="mz-num">{eur(net)}</span></div>
        <div className="mz-row" style={{ padding: '3px 0' }}><span className="mz-grow">{reverseCharge ? 'USt. 0 %（§ 13b）' : `USt. ${Math.round(taxRate * 100)} %`}</span><span className="mz-num">{eur(vat)}</span></div>
        <div className="mz-row" style={{ padding: '3px 0', fontWeight: 700 }}><span className="mz-grow">合计 Rechnungsbetrag</span><span className="mz-num">{eur(net + vat)}</span></div>
        {inv.status !== 'paid' && Number(inv.paid_amount || 0) > 0 && <div className="mz-hint" style={{ color: 'var(--ac)' }}>累计收款 {eur(inv.paid_amount)} · 尚余 {eur(Math.max(0, inv.gross - inv.paid_amount))}</div>}
        {inv.status === 'paid' && <div className="mz-hint" style={{ color: 'var(--gn)' }}>已于 {inv.paid_at} 收款 {eur(inv.paid_amount)}</div>}
      </div>
      <div className="mz-field"><label>发票备注（显示在发票上）</label>
        <textarea className="mz-input" style={{ height: 60, padding: 8 }} disabled={!draft} value={notes} onChange={e => setNotes(e.target.value)} /></div>
    </Drawer>
  );
}

// ─────────────────────────────────────────────────────────────────────
const EMPTY_CUST = { name: '', address: '', country: 'DE', vat_id: '', phone: '', email: '', contact: '', company_number: '', legal_form: '', registry_source: '', payment_days: '', reverse_charge: false, buyer_reference: '', warehouse_codes: [], datev_account: '', is_active: true, notes: '' };

function Customers({ token, user }) {
  const showToast = useToast();
  const [list, setList] = useState(null);
  const [whs, setWhs] = useState([]);
  const [form, setForm] = useState(null);
  const [companyLookup, setCompanyLookup] = useState(null);
  const [lookupLoading, setLookupLoading] = useState(false);
  const canWrite = ['admin', 'fin'].includes(user.role);
  const load = () => api(`${F}/customers`, { token }).then(setList).catch(e => showToast(e.message, 'err'));
  const lt = useListTools(list || [], { warehouse: c => (c.warehouse_codes || [])[0] }, token);
  const COLS = [
    { label: '客户', value: 'name' }, { label: '地址', value: c => (c.address || '').replace(/\n/g, ', ') }, { label: '国家', value: 'country' },
    { label: 'USt-IdNr.', value: 'vat_id' }, { label: '§13b', value: c => (c.reverse_charge ? '是' : '') }, { label: '邮箱', value: 'email' },
    { label: '联系人', value: 'contact' }, { label: '公司登记号', value: 'company_number' }, { label: '仓库', value: c => (c.warehouse_codes || []).join(', ') },
    { label: '付款期(天)', value: 'payment_days', type: 'int' }, { label: 'DATEV 债务人', value: 'debitor' }, { label: '状态', value: c => (c.is_active ? '启用' : '停用') },
  ];
  useEffect(() => { load(); api('/api/v1/warehouses', { token }).then(setWhs).catch(() => {}); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const save = async () => {
    try {
      const body = { ...form, payment_days: form.payment_days === '' || form.payment_days == null ? null : Number(form.payment_days) };
      ['vat_id', 'phone', 'email', 'contact', 'company_number', 'legal_form', 'registry_source', 'buyer_reference', 'datev_account', 'address', 'notes'].forEach(k => { if (!body[k]) body[k] = null; });
      await api(form.id ? `${F}/customers/${form.id}` : `${F}/customers`, { method: form.id ? 'PUT' : 'POST', token, body });
      showToast('已保存'); setForm(null); load();
    } catch (e) { showToast(e.message, 'err'); }
  };
  if (!list) return <Loading />;
  const f = form;
  const set = (k, v) => setForm({ ...form, [k]: v });
  const lookupCompany = async () => {
    if (!f?.name?.trim() || f.name.trim().length < 2) { showToast('请至少输入 2 个字符的公司名称', 'err'); return; }
    setLookupLoading(true);
    try { setCompanyLookup(await api(`${F}/customers/lookup?q=${encodeURIComponent(f.name.trim())}`, { token })); }
    catch (e) { showToast(e.message, 'err'); }
    finally { setLookupLoading(false); }
  };
  return (
    <>
      {canWrite && <div className="mz-actions"><button className="mz-btn mz-btn-p" onClick={() => setForm({ ...EMPTY_CUST })}>添加客户</button></div>}
      <ListToolbar lt={lt} title="客户" columns={COLS} token={token} />
      <div className="mz-card" style={{ padding: 0 }}>
        {!list.length ? <div className="mz-empty">还没有客户。添加甲方（仓库方）的开票信息并关联仓库后，即可按月生成账单。</div> : (
          <div className="mz-scroll"><table className="mz-table">
            <thead><tr><th>客户</th><th>USt-IdNr.</th><th>仓库</th><th>付款期</th><th>DATEV 债务人</th><th /></tr></thead>
            <tbody>{lt.rows.map(c => (
              <tr key={c.id} style={{ opacity: c.is_active ? 1 : 0.5 }}>
                <td><div style={{ fontWeight: 500 }}>{c.name}</div><div className="mz-muted">{(c.address || '').replace(/\n/g, ', ')}</div></td>
                <td className="mz-num">{c.vat_id || '—'}{c.reverse_charge && <div className="mz-muted">§ 13b</div>}</td>
                <td>{c.warehouse_codes.join(', ') || '—'}</td>
                <td>{c.payment_days != null ? `${c.payment_days} 天` : '默认'}</td>
                <td className="mz-num">{c.debitor}</td>
                <td style={{ textAlign: 'right' }}>{canWrite && <button className="mz-btn mz-btn-s" onClick={() => setForm({ ...EMPTY_CUST, ...c, payment_days: c.payment_days ?? '' })}>编辑</button>}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </div>
      {f && (
        <Drawer title={f.id ? '编辑客户' : '添加客户'} width={f.id ? 720 : 560} onClose={() => setForm(null)}
          footer={<><button className="mz-btn" onClick={() => setForm(null)}>取消</button><button className="mz-btn mz-btn-p" onClick={save}>保存</button></>}>
          <div className="mz-field"><label>公司名称（开票抬头）*</label>
            <div className="mz-actions"><input className="mz-input" value={f.name} onChange={e => { set('name', e.target.value); setCompanyLookup(null); }} placeholder="输入法定公司名称" />
              <button className="mz-btn" disabled={lookupLoading} onClick={lookupCompany}>{lookupLoading ? '查找中…' : '查找公司'}</button></div>
            {companyLookup?.customers?.length > 0 && <div className="mz-card" style={{ padding: 8, marginTop: 6 }}><div className="mz-hint">已保存的匹配客户</div>
              {companyLookup.customers.map(x => <button key={x.id} type="button" className="mz-row" style={{ width: '100%', border: 0, background: 'transparent', padding: 6, textAlign: 'left' }}
                onClick={() => { setForm({ ...EMPTY_CUST, ...x, payment_days: x.payment_days ?? '' }); setCompanyLookup(null); }}><span className="mz-grow">{x.name} · {x.vat_id || x.company_number || '无税号'}</span><span>打开档案</span></button>)}</div>}
            {companyLookup?.registry?.length > 0 && <div className="mz-card" style={{ padding: 8, marginTop: 6 }}><div className="mz-hint">企业登记匹配（请核对后使用）</div>
              {companyLookup.registry.map((x, i) => <button key={x.company_number || i} type="button" className="mz-row" style={{ width: '100%', border: 0, background: 'transparent', padding: 6, textAlign: 'left' }}
                onClick={() => { setForm({ ...form, name: x.name || form.name, address: x.address || form.address, country: x.country || 'DE', company_number: x.company_number || '', legal_form: x.legal_form || '', registry_source: x.registry_source || '' }); setCompanyLookup(null); }}>
                <span className="mz-grow"><b>{x.name}</b><small className="mz-muted" style={{ display: 'block' }}>{[x.legal_form, x.company_number, x.address, x.registry_status].filter(Boolean).join(' · ')}</small></span><span>带入</span></button>)}</div>}
            {companyLookup?.warning && <div className="mz-hint" style={{ color: 'var(--og)' }}>{companyLookup.warning}</div>}
            {companyLookup && !companyLookup.registry_configured && !companyLookup.registry?.length && <div className="mz-hint">外部企业登记服务未配置；可手动填写，保存后公司信息可供以后自动带入。</div>}
          </div>
          <div className="mz-field"><label>公司登记号 / HRB (可选)</label><input className="mz-input" value={f.company_number || ''} onChange={e => set('company_number', e.target.value)} /></div>
          <div className="mz-field"><label>法律形式 / Rechtsform</label><input className="mz-input" value={f.legal_form || ''} onChange={e => set('legal_form', e.target.value)} /></div>
          <div className="mz-field"><label>地址（每行一项：街道门牌 / 邮编 城市）*</label>
            <textarea className="mz-input" style={{ height: 64, padding: 8 }} value={f.address || ''} onChange={e => set('address', e.target.value)} placeholder={'Kaltbandstraße 4\n44145 Dortmund'} /></div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
            <div className="mz-field"><label>国家代码</label><input className="mz-input" maxLength={2} value={f.country} onChange={e => set('country', e.target.value.toUpperCase())} /></div>
            <div className="mz-field"><label>USt-IdNr.</label><input className="mz-input" value={f.vat_id || ''} onChange={e => set('vat_id', e.target.value.toUpperCase())} /></div>
            <div className="mz-field"><label>账单邮箱</label><input className="mz-input" value={f.email || ''} onChange={e => set('email', e.target.value)} /></div>
            <div className="mz-field"><label>电话</label><input className="mz-input" value={f.phone || ''} onChange={e => set('phone', e.target.value)} /></div>
            <div className="mz-field"><label>联系人</label><input className="mz-input" value={f.contact || ''} onChange={e => set('contact', e.target.value)} /></div>
            <div className="mz-field"><label>付款期限（天，空=系统默认）</label><input className="mz-input" type="number" value={f.payment_days} onChange={e => set('payment_days', e.target.value)} /></div>
            <div className="mz-field"><label>DATEV 债务人科目（空=自动）</label><input className="mz-input" value={f.datev_account || ''} onChange={e => set('datev_account', e.target.value)} /></div>
          </div>
          <div className="mz-field"><label>客户参考号 / Leitweg-ID（XRechnung，可选）</label><input className="mz-input" value={f.buyer_reference || ''} onChange={e => set('buyer_reference', e.target.value)} /></div>
          <div className="mz-field"><label>关联仓库（账单从这些仓库汇总）</label>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
              {whs.map(w => (
                <button key={w.code} type="button" className={`mz-btn mz-btn-s ${f.warehouse_codes.includes(w.code) ? 'mz-btn-p' : ''}`}
                  onClick={() => set('warehouse_codes', f.warehouse_codes.includes(w.code) ? f.warehouse_codes.filter(x => x !== w.code) : [...f.warehouse_codes, w.code])}>{w.code}</button>
              ))}
            </div></div>
          <label className="mz-switch">欧盟其他国家企业客户：§ 13b 反向征收（0% 增值税）<input type="checkbox" checked={f.reverse_charge} onChange={e => set('reverse_charge', e.target.checked)} /></label>
          <label className="mz-switch">启用<input type="checkbox" checked={f.is_active} onChange={e => set('is_active', e.target.checked)} /></label>
          {f.id && <>
            <div className="mz-section">邮件往来（发给 / 收自这个客户的邮件、发票邮件和信函）</div>
            <MailHistory token={token} type="customer" id={f.id} name={f.name} email={f.email} address={f.address} label={f.name} />
          </>}
        </Drawer>
      )}
    </>
  );
}

// ─────────────────────────────────────────────────────────────────────
function Datev({ token, user }) {
  const showToast = useToast();
  const navigate = useNavigate();
  const [period, setPeriod] = useState(lastMonth());
  // each GmbH is its own DATEV client (Mandant): the chosen company is kept while switching months
  const [entityId, setEntityId] = useState('');
  const [check, setCheck] = useState(null);
  const [ustva, setUstva] = useState(null);
  const [ustvaErr, setUstvaErr] = useState('');
  const [reload, setReload] = useState(0);
  const [got, setGot] = useState({});
  const [pnrIn, setPnrIn] = useState({});   // 0.16: PNR typed per (person, company) of a closed month
  const fin = ['admin', 'fin'].includes(user.role);
  useEffect(() => {
    setCheck(null);
    api(`${F}/datev/check?period=${period}`, { token }).then(c => {
      setCheck(c);
      // the companies of the check blocks: the active ones and 已停用 ones that still have records this month
      const ids = (c.blocks || []).filter(b => b.entity).map(b => String(b.entity.id));
      setEntityId(prev => (ids.includes(prev) ? prev : !c.multi_entity && ids.length ? ids[0] : ''));
    }).catch(e => showToast(e.message, 'err'));
  }, [period, reload]); // eslint-disable-line react-hooks/exhaustive-deps
  // UStVA of the company chosen above (each GmbH files its own, § 18 UStG); no company = the Organschaft's group total,
  // which the server refuses without an Organschaft (400 → shown in the card)
  useEffect(() => {
    if (!fin) return undefined;
    let live = true;
    setUstva(null); setUstvaErr('');
    api(`${F}/tax/ustva?period=${period}${entityId ? `&entity_id=${entityId}` : ''}`, { token })
      .then(u => { if (live) setUstva(u); })
      .catch(e => { if (live) setUstvaErr(e.message); });
    return () => { live = false; };
  }, [period, entityId, reload]); // eslint-disable-line react-hooks/exhaustive-deps
  const multi = !!check?.multi_entity;
  const blocks = check?.blocks || [];
  const block = blocks.find(b => b.entity && String(b.entity.id) === entityId) || (multi ? undefined : blocks[0]);
  const ent = block?.entity;
  // what can be exported: one company per block (a closed GmbH still has its final months: 已停用)
  const choices = blocks.filter(b => b.entity).map(b => b.entity);
  const closedTag = e => (e && e.status !== 'active' ? '（已停用）' : '');
  const ready = !!block;
  const wait = !check ? '检查中…' : '先在上方选公司';
  const q = ent ? `&entity_id=${ent.id}` : '';
  const files = block?.files || {};
  const unassigned = check?.unassigned?.warnings || [];
  const key = k => `${period}|${entityId}|${k}`;
  const dl = (k, path, name) => {
    if (!ready) { showToast('请先在上方「公司」下拉框选择公司：每家公司在 DATEV 是单独的 Mandant，要分别导出', 'err'); return; }
    saveFile(path, token, name).then(() => setGot(g => ({ ...g, [key(k)]: true }))).catch(e => showToast(e.message, 'err'));
  };
  // 0.16 PNR interim rule: closed month, a person whose employer that month is not today's file employer (or who had two):
  // finance confirms the PNR this company's file uses before the month is exported again (the server refuses until then)
  const pnrTodo = b => (b.pnr_confirm || []).filter(x => !x.confirmed);
  const pnrKey = x => `${period}|${x.employee_id}|${x.entity_id}`;
  const confirmPnr = async x => {
    const pnr = String(pnrIn[pnrKey(x)] ?? x.confirmed_pnr ?? x.file_pnr ?? '').trim();
    if (!pnr) { showToast('请填写这家公司这个月用的 DATEV 人员编号（PNR）', 'err'); return; }
    if (!window.confirm(`确认 ${x.name}（${x.emp_no}）在 ${x.entity} ${period} 的 PNR = ${pnr}？\n${x.reason}。\n档案上现在的 PNR：${x.file_pnr || '—'}。拿不准请先问税务师（这家公司账套里这个人的编号）。确认会记审计。`)) return;
    try {
      await api(`${F}/datev/pnr-confirm`, { method: 'POST', token, body: { period, employee_id: x.employee_id, entity_id: x.entity_id, pnr } });
      showToast(`${x.name}：${x.entity} ${period} 的 PNR 已确认为 ${pnr}`, 'ok');
      setReload(v => v + 1);
    } catch (e) { showToast(e.message, 'err'); }
  };
  // what stops a company's export (with the page where it is fixed) and what is only a hint
  const problems = b => [
    ...(pnrTodo(b).length ? [[`已锁定月份重新导出：${pnrTodo(b).length} 人的 PNR 要先由财务确认（当月雇主不是档案上现在的雇主，或当月有两个雇主）：${pnrTodo(b).map(x => `${x.name}（${x.emp_no}）`).join('、')}`, null]] : []),
    ...(b.settings_missing.includes('datev_mandant_nr') ? [[b.entity ? `DATEV Mandantennummer 未填写：到「集团 › 公司资料」点「${b.entity.short_name}」的「编辑」填写（找税务师要这家公司的 Mandantennummer）` : 'DATEV Mandantennummer 未填写：到「系统设置 → 财务 / DATEV」填写', b.entity ? '/group' : '/settings']] : []),
    ...(b.settings_missing.includes('datev_berater_nr') ? [['DATEV Beraternummer 未填写：到「系统设置 → 财务 / DATEV」填写（三家公司共用同一个税务师编号）', '/settings']] : []),
    ...(b.company_missing.length ? [[`公司资料缺：${b.company_missing.join('、')}——到${b.entity ? '「集团 › 公司资料」' : '「系统设置 → 公司」'}补全`, b.entity ? '/group' : '/settings']] : []),
    ...(b.lodas_missing.length ? [['LODAS Lohnart 未配置（至少「工时」）：到「系统设置 → 财务 / DATEV」填写，编号找税务师要', '/settings']] : []),
  ];
  const hintsOf = b => [
    ...(b.unverified_timesheets > 0 ? [`本月有 ${b.unverified_timesheets} 条计件 / 卸柜行还没有我方数量确认，这次不发，工资条与 LODAS 不计入；可在「工资月」页做截止日确认（来源完整的照发、事后复核）。工资不等甲方`] : []),
    ...(b.missing_pnr.length ? [`没有 DATEV 人员编号，LODAS 会跳过（在员工档案 → 个人信息中填写）：${b.missing_pnr.map(m => `${m.name}（${m.emp_no}）`).join('、')}`] : []),
    ...(b.duplicate_pnr?.length ? [`同一家公司里 DATEV 人员编号重复：${b.duplicate_pnr.join('、')}——LODAS 会把两个人的工资算到一起，请在员工档案 → 个人信息里改正`] : []),
    ...(fin && b.bookings.unmapped_revenue_invoices?.length ? [`Buchungsstapel 会被拦下：这些账单的税务处理没有收入科目（系统设置 → 财务 / DATEV）：${b.bookings.unmapped_revenue_invoices.join('、')}`] : []),
    ...(fin && b.bookings.missing_finance_mappings?.length ? [`Buchungsstapel 会被拦下：${b.bookings.missing_finance_mappings.length} 个凭证缺科目 / 税码映射（系统设置 → 财务 / DATEV），例如 ${b.bookings.missing_finance_mappings.slice(0, 3).join('；')}`] : []),
    // e.g. 冲红金额与原发票不符 (stornos of final invoices from before the advance deduction was reversed correctly)
    ...(fin ? (b.warnings || []).map(w => `${w.label}：${w.items.join('、')}。${w.fix}`) : []),
  ];
  const bad = block ? problems(block) : [];
  const gotPay = got[key('lodas')] || got[key('csv')];
  const steps = [
    ...(choices.length > 1 ? [{ label: '选公司', sub: ent ? `${ent.short_name}${closedTag(ent)} · Mandant ${block.mandant || '—'}` : '还没选', state: ent ? 'done' : 'cur', help: '每家公司在 DATEV 是独立客户（Mandant）。在上方「公司」下拉框选一家，下面的下载只导出这家公司的数据；做完一家再换下一家。标「已停用」的公司本月还有工资或账单，也要单独导出交给税务师。' }] : []),
    { label: '补资料', sub: block ? (bad.length ? `缺 ${bad.length} 项` : '齐全') : '', state: !block ? 'todo' : bad.length ? 'bad' : 'done', help: '公司资料、Mandantennummer、Beraternummer、LODAS Lohnart 缺了就导不出来：按下面红字点「去填写」。重新导出已锁定的月份时，当月雇主不是档案上现在的雇主、或当月有两个雇主的人，要先由财务在公司卡片里确认这家公司用的 PNR（留审计），确认前 LODAS / CSV 导不出来。' },
    ...(multi ? [{ label: '未指定公司的记录', sub: unassigned.length ? `${unassigned.reduce((a, w) => a + w.items.length, 0)} 条` : '没有', state: unassigned.length ? 'jam' : 'done', help: '没有指定公司的员工、账单、凭证、现金账不会进入任何一家公司的导出：按下面黄色框里「怎么改」逐条处理。' }] : []),
    ...(fin ? [{ label: '下载 Buchungsstapel', sub: got[key('stapel')] ? '已下载' : '', state: got[key('stapel')] ? 'done' : ready && !bad.length ? 'cur' : 'todo', help: '会计凭证（账单、供应商结算、费用凭证、现金账）；文件头里写的是这家公司的 Mandantennummer。' }] : []),
    { label: '下载 LODAS / CSV', sub: gotPay ? '已下载' : '', state: gotPay ? 'done' : ready && !bad.length ? 'cur' : 'todo', help: '工资录入数据：只含雇主是这家公司的员工。税务师用 LODAS ASCII 导入，或按通用 CSV 录入。' },
    { label: '交给税务师', state: gotPay && (!fin || got[key('stapel')]) ? 'cur' : 'todo', help: '把这家公司的文件发给税务师（文件名里有公司代码，例如 LODAS_RENTAL579_2026-10.txt），写清是哪家公司、哪个月。首次使用请先做一次测试导入。' },
  ];
  return (
    <>
      <ProcessGuide title="DATEV 导出的流程" page="DATEV / 税务" path="/finance?tab=datev" token={token} steps={steps}
        note={multi ? '每家公司单独导出' : undefined}
        facts={{ 月份: period, 公司: ent?.short_name || '未选', Mandant: block?.mandant || '', 员工: block?.payroll_employees ?? 0, 账单: block?.bookings?.invoices ?? 0 }}
        warnings={[...bad.map(p => p[0]), ...unassigned.map(w => `${w.label}：${w.items.length} 条`)]} />
      <div className="mz-card" style={{ padding: 12 }}>
        <div className="mz-actions"><input className="mz-input" type="month" value={period} onChange={e => setPeriod(e.target.value)} style={{ width: 150 }} />
          {choices.length > 0 && (
            <select className="mz-select" value={entityId} onChange={e => setEntityId(e.target.value)} title="每家公司是单独的 DATEV Mandant；已停用的公司只在本月还有记录时出现"
              style={{ width: 260, ...(multi && !entityId ? { borderColor: 'var(--bad)' } : {}) }}>
              {multi && <option value="">请选择公司（必选）</option>}
              {choices.map(e => <option key={e.id} value={e.id}>{e.short_name}{closedTag(e)} · {e.datev_mandant_nr ? `Mandant ${e.datev_mandant_nr}` : '缺 Mandantennummer'}</option>)}
            </select>
          )}
          <button className="mz-btn" onClick={() => setReload(x => x + 1)}>重新检查</button>
          <span className="mz-muted">导出文件交给税务师（Steuerberater）导入 DATEV；科目与 Lohnart 在「系统设置 → 财务 / DATEV」中配置。</span></div>
        {multi && !entityId && <div className="mz-hint" style={{ marginTop: 8, color: 'var(--bad)' }}>三家公司在 DATEV 是三个独立客户（Mandant）：先在左边「公司」下拉框选一家，再下载这家公司的文件；每家公司分别下载、分别交给税务师。</div>}
      </div>
      {blocks.length > 0 && (
        <div className="mz-grid" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))' }}>
          {blocks.map(b => {
            const p = problems(b), h = hintsOf(b);
            const sel = choices.length > 1 && b.entity && String(b.entity.id) === entityId;
            return (
              <div key={b.entity?.id || 'all'} className="mz-card" style={sel ? { outline: '2px solid var(--ac)' } : undefined}>
                <div className="mz-actions" style={{ justifyContent: 'space-between' }}>
                  <div className="mz-card-t">{b.entity ? `${b.entity.short_name}${closedTag(b.entity)}` : '本公司'} · Mandant {b.mandant || '未填写'}</div>
                  {p.length ? <span className="mj-tag bad">缺资料，不能导出</span> : h.length ? <span className="mj-tag warn">可以导出，有提示</span> : <span className="mj-tag ok">可以导出</span>}
                </div>
                <div className="mz-muted" style={{ margin: '4px 0 8px' }}>员工 {b.payroll_employees} 人{fin ? ` · 账单 ${b.bookings.invoices} 张 · 供应商结算 ${b.bookings.supplier_settlements} 笔 · 费用凭证 ${b.bookings.finance_documents} 份 · 现金账 ${b.bookings.cash_entries || 0} 笔` : ''}</div>
                {p.map(([text, to]) => <div key={text} className="mz-hint" style={{ color: 'var(--bad)' }}>{text} {to && <button className="mz-btn mz-btn-s" onClick={() => navigate(to)}>去填写</button>}</div>)}
                {(b.pnr_confirm || []).length > 0 && (
                  <div style={{ margin: '6px 0', padding: 8, borderRadius: 8, background: 'var(--bg3)' }}>
                    <div className="mz-hint" style={{ marginBottom: 6 }}>{check?.pnr_rule}</div>
                    {b.pnr_confirm.map(x => (
                      <div key={pnrKey(x)} className="mz-actions" style={{ marginBottom: 6, alignItems: 'center' }}>
                        <span><b>{x.name}</b> <span className="mz-muted">{x.emp_no}</span> · {x.reason} · 档案 PNR {x.file_pnr || '—'}</span>
                        {x.confirmed ? <span className="mj-tag ok">已确认 PNR {x.confirmed_pnr}（{x.confirmed_by}）</span> : <span className="mj-tag bad">待确认</span>}
                        {fin && <>
                          <input className="mz-input" style={{ width: 110 }} placeholder="PNR" value={pnrIn[pnrKey(x)] ?? x.confirmed_pnr ?? x.file_pnr ?? ''}
                            onChange={e => setPnrIn(v => ({ ...v, [pnrKey(x)]: e.target.value }))} />
                          <button className="mz-btn mz-btn-s" onClick={() => confirmPnr(x)}>{x.confirmed ? '重新确认' : '确认 PNR'}</button>
                        </>}
                      </div>
                    ))}
                    {!fin && pnrTodo(b).length > 0 && <div className="mz-hint">PNR 由财务确认。</div>}
                  </div>
                )}
                {b.entity && b.entity.status !== 'active' && <div className="mz-hint" style={{ color: 'var(--og)' }}>这家公司已停用，但本月还有它的工资或账单：请单独导出（用它自己的 Mandantennummer）交给税务师，不要并到别的公司。</div>}
                {h.map(t => <div key={t} className="mz-hint">{t}</div>)}
                {choices.length > 1 && b.entity && !sel && <button className="mz-btn mz-btn-s" style={{ marginTop: 8 }} onClick={() => setEntityId(String(b.entity.id))}>选这家公司导出</button>}
              </div>
            );
          })}
        </div>
      )}
      {multi && unassigned.length > 0 && (
        <div className="mz-card" style={{ background: 'var(--bg3)' }}>
          <div className="mz-section" style={{ color: 'var(--og)' }}>没有指定公司的记录：不会进入任何一家公司的导出</div>
          {unassigned.map(w => (
            <div key={w.kind} className="mz-hint" style={{ marginBottom: 10 }}>
              <span className="mj-tag warn">{w.label} · {w.items.length}</span>{' '}
              {w.items.slice(0, 15).join('、')}{w.items.length > 15 ? ` 等 ${w.items.length} 条` : ''}
              <div>怎么改：{w.fix}</div>
              {w.kind === 'employees' && <button className="mz-btn mz-btn-s" style={{ marginTop: 4 }} onClick={() => navigate('/finance?tab=payroll')}>去设置雇主公司</button>}
            </div>
          ))}
        </div>
      )}
      <div className="mz-grid mz-g2">
        {fin && (
          <div className="mz-card">
            <div className="mz-card-t">会计凭证 · DATEV Buchungsstapel{ent ? ` · ${ent.short_name}` : ''}</div>
            <div className="mz-hint" style={{ margin: '6px 0 12px' }}>EXTF 格式（CSV），文件头写这家公司的 Mandantennummer。包含本月开具的甲方账单（应收，含红字发票）、已开票的供应商结算（应付）、已登记的费用凭证和现金账。{block && `本月：账单 ${block.bookings.invoices} 张，供应商结算 ${block.bookings.supplier_settlements} 笔${block.bookings.skipped_supplier_drafts ? `（另有 ${block.bookings.skipped_supplier_drafts} 笔未开票未导出）` : ''}`}</div>
            <button className="mz-btn mz-btn-p" disabled={!ready} onClick={() => { const [a, b] = monthRange(period); dl('stapel', `${F}/datev/buchungsstapel?date_from=${a}&date_to=${b}${q}`, files.buchungsstapel || `EXTF_Buchungsstapel_${period}.csv`); }}>{ready ? '下载 Buchungsstapel' : wait}</button>
          </div>
        )}
        <div className="mz-card">
          <div className="mz-card-t">工资录入 · DATEV LODAS / Lohn und Gehalt{ent ? ` · ${ent.short_name}` : ''}</div>
          <div className="mz-hint" style={{ margin: '6px 0 12px' }}>按员工汇总本月已入账的工时、计件/卸柜金额、奖金与扣款{multi ? '，只含雇主是这家公司的员工' : ''}。{block && `涉及 ${block.payroll_employees} 名自有员工。`}税与社保由 DATEV 计算，结果可再导入工资条。</div>
          <div className="mz-actions">
            <button className="mz-btn mz-btn-p" disabled={!ready} onClick={() => dl('lodas', `${F}/datev/lodas?period=${period}${q}`, files.lodas || `LODAS_${period}.txt`)}>{ready ? 'LODAS ASCII' : wait}</button>
            <button className="mz-btn" disabled={!ready} onClick={() => dl('csv', `${F}/datev/lohn-csv?period=${period}${q}`, files.lohn_csv || `Lohnvorerfassung_${period}.csv`)}>通用 CSV</button>
          </div>
        </div>
      </div>
      {fin && (ustva || ustvaErr) && (
        <div className="mz-card">
          <div className="mz-card-t">增值税预申报预估 · UStVA {period}{ustva?.entity ? ` · ${ustva.entity.short_name}${closedTag(ustva.entity)}` : ustva?.scope === 'group' ? ' · 集团合计（Organschaft）' : ''}</div>
          {ustvaErr && (
            <div className="mz-hint" style={{ marginTop: 8, color: 'var(--bad)' }}>
              {ustvaErr}{multi && !entityId ? '：在页面上方「公司」下拉框选一家公司，这里就显示这家公司的 Kennzahlen。每家公司分别看、分别交给税务师。' : ''}
            </div>
          )}
          {ustva && (
            <>
              {ustva.organschaft && multi && ustva.scope !== 'group' && (
                <div className="mz-hint" style={{ marginTop: 8, color: 'var(--og)' }}>
                  已设置增值税 Organschaft：这家公司不单独申报，要申报的是集团合计（Organträger 的申报）。{' '}
                  <button className="mz-btn mz-btn-s" onClick={() => setEntityId('')}>看集团合计</button>
                </div>
              )}
              <div className="mz-scroll" style={{ marginTop: 10 }}><table className="mz-table">
                <thead><tr><th>Kennzahl</th><th>内容</th><th style={{ textAlign: 'right' }}>净额</th><th style={{ textAlign: 'right' }}>税额</th></tr></thead>
                <tbody>
                  {(ustva.kennzahlen || []).map(r => (
                    <tr key={r.kz} style={r.kz === 'Kz 83' ? { fontWeight: 600 } : undefined}>
                      <td style={{ whiteSpace: 'nowrap' }}>{r.kz}</td>
                      <td>{r.label}{r.count ? <span className="mz-muted">（{r.count} 笔）</span> : null}{r.hint ? <div className="mz-muted">{r.hint}</div> : null}</td>
                      <td className="mz-num" style={{ textAlign: 'right' }}>{r.net == null ? '' : eur(r.net)}</td>
                      <td className="mz-num" style={{ textAlign: 'right' }}>{r.tax == null ? '' : eur(r.tax)}</td>
                    </tr>
                  ))}
                </tbody>
              </table></div>
              {ustva.intercompany?.count > 0 && (
                <div className="mz-hint" style={{ marginTop: 8 }}>
                  集团公司之间的账单 / 凭证 {ustva.intercompany.count} 笔（净额 {eur(ustva.intercompany.net)}）：
                  {ustva.intercompany.treatment === 'excluded' ? '没有计入——Organschaft 下是不征税的内部交易（Innenumsätze）。' : '和其他账单一样计税——没有 Organschaft，每家公司是独立的纳税人。'}
                </div>
              )}
              {(ustva.warnings || []).length > 0 && (
                <div style={{ marginTop: 10, padding: 10, borderRadius: 8, background: 'var(--bg3)' }}>
                  {ustva.warnings.map(w => (
                    <div key={w.kind} className="mz-hint" style={{ marginBottom: 8 }}>
                      <span className="mj-tag warn">{w.label}{w.count ? ` · ${w.count} 条` : ''}</span>{' '}
                      {w.net != null && w.count ? `净额 ${eur(w.net)}，${w.tax_label || '税额'} ${eur(w.tax)}。` : ''}
                      {(w.items || []).slice(0, 10).join('、')}{(w.items || []).length > 10 ? ` 等 ${w.count} 条` : ''}
                      <div>怎么办：{w.fix}</div>
                    </div>
                  ))}
                </div>
              )}
              <div className="mz-hint" style={{ marginTop: 10 }}>
                <b>预估值，正式申报以税务师 / ELSTER 为准。</b>{(ustva.note || '').replace('预估值，正式申报以税务师 / ELSTER 为准。', '')} 申报通过 ELSTER 进行，一般由税务师经 DATEV 提交。
              </div>
            </>
          )}
        </div>
      )}
    </>
  );
}

