import { useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';
import { openFile, saveFile } from './PersonnelFile.jsx';

const A = '/api/v1/sla';
const pct = (v, d = 1) => (v == null ? '—' : `${(v * 100).toFixed(d)}%`);
const num = v => (v == null ? '—' : Number(v).toLocaleString('de-DE', { maximumFractionDigits: 1 }));
const de = d => (d ? new Date(d).toLocaleString('de-DE', { dateStyle: 'short', timeStyle: 'short' }) : '—');
const ym = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
const prevMonth = () => { const t = new Date(); return ym(new Date(t.getFullYear(), t.getMonth() - 1, 1)); };
const thisMonth = () => ym(new Date());
const clientParam = c => (c == null ? '' : `&client=${encodeURIComponent(c === '' ? '__none__' : c)}`);
const StateTag = ({ state, okText = '达标', badText = '未达标' }) => (
  state === 'ok' ? <span className="mj-tag ok">{okText}</span> : state === 'bad' ? <span className="mj-tag bad">{badText}</span> : <span className="mj-tag">未设目标</span>
);

/** SLA 月报 — the monthly SLA report / Leistungsnachweis per customer warehouse, from the data the system already has;
 * one click sends the PDF to the customer from a department mailbox and records it against the customer. */
export default function SlaReports({ token }) {
  const toast = useToast();
  const [meta, setMeta] = useState(null);
  const [period, setPeriod] = useState(prevMonth());
  const [wh, setWh] = useState('');
  const [client, setClient] = useState('');
  const [ov, setOv] = useState(null);
  const [sel, setSel] = useState(null);       // { warehouse_code, client }
  const [report, setReport] = useState(null);
  const [sendOpen, setSendOpen] = useState(false);
  const [y, m] = period.split('-').map(Number);

  useEffect(() => { api(`${A}/meta`, { token }).then(setMeta).catch(e => toast(e.message, 'err')); }, [token]); // eslint-disable-line react-hooks/exhaustive-deps
  const loadOverview = () => api(`${A}/overview?year=${y}&month=${m}`, { token }).then(setOv).catch(e => toast(e.message, 'err'));
  useEffect(() => { if (y && m) { setOv(null); setSel(null); setReport(null); loadOverview(); } }, [period, token]); // eslint-disable-line react-hooks/exhaustive-deps
  const loadReport = s => api(`${A}/reports?year=${y}&month=${m}&warehouse_code=${s.warehouse_code}${clientParam(s.client)}`, { token }).then(setReport).catch(e => toast(e.message, 'err'));
  useEffect(() => { if (sel) { setReport(null); loadReport(sel); } }, [sel]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!meta || !ov) return <Loading />;
  const rows = ov.rows.filter(r => (!wh || r.warehouse_code === wh) && (!client || (client === '__none__' ? r.client === '' : r.client === client)));
  const noData = ov.rows.filter(r => !r.has_data);
  const steps = [
    { label: '数据齐全', sub: `${ov.with_data} / ${ov.rows.length} 个仓库有记录`, state: ov.rows.length === 0 ? 'bad' : ov.with_data ? 'done' : 'bad',
      help: '月报用的全是系统里已有的数据：「现场派工」完成的任务（准时率）、「作业记录」的数量和错误数（错误率）、打卡（工时）、问题监控和质量事件。哪个仓库没数据，先去把上月的任务 / 作业记录补齐，再回来。' },
    { label: '生成', sub: report ? `${report.warehouse.code} ${report.period}` : '点一行就生成', state: report ? 'done' : ov.with_data ? 'cur' : 'todo',
      help: '在下面的表里点一行（仓库 / 客户），右边立刻生成这个月的报告，不用别的操作。目标值来自「客户合同与工作包」里该工作包的 SLA 目标。' },
    { label: '核对（未达标项）', sub: ov.unmet ? `${ov.unmet} 个未达标` : '没有未达标', state: !report ? 'todo' : report.met === false ? 'cur' : 'done',
      help: '红色的是未达标项。先看「超时任务」和「等待 / 暂停」：客户原因（等货、等车）按 SLA 排除事项不算我们的；作业记录有错先去「作业记录」改，再回来重新生成。' },
    { label: '发给甲方', sub: ov.sent ? `已发 ${ov.sent}` : '还没发', state: report?.sent ? 'done' : report ? 'cur' : 'todo',
      help: '点「发给甲方」：收件人默认是客户登记的邮箱，可以改；写一句备注（比如复盘会时间）；系统生成 PDF、从运营 / 财务邮箱发出。SLA 附件约定每月 5 日前发。' },
    { label: '存档', state: report?.sent ? 'done' : 'todo',
      help: '发送成功后，邮件和 PDF 自动记在「邮件与信函 › 已发送」并关联到这个客户，这里显示「已发送」；不用再手工存档。' },
  ];
  const sendDisabledWhy = !meta.can_send ? '只有运营、财务、人事、行政和管理层可以从系统发邮件' : !meta.accounts.length ? '还没有可用的部门邮箱：请管理员在「邮件与信函 › 邮箱账号」登记' : !report?.customer ? '这个仓库没有关联甲方：先在「客户合同与工作包」把客户和仓库关联' : '';

  return (
    <div className="mz ws">
      <div className="mz-head"><div><div className="mz-title">SLA 月报</div>
        <div className="mz-sub">每个客户仓每月一份 SLA 报告 / Leistungsnachweis：准时率、错误率、作业量对照合同目标，从系统数据自动算出；核对后一键发给甲方。{meta.auto_notice ? '每月 2 日系统会提醒运营生成上月月报。' : ''}</div></div></div>
      <ProcessGuide title="SLA 月报的流程" page="SLA 月报" path="/sla-reports" token={token} steps={steps}
        facts={{ 期间: ov.period, 仓库数: ov.warehouses, 未达标: ov.unmet, 已发送: ov.sent }}
        warnings={noData.map(r => `${r.warehouse_code} ${r.warehouse_name}${r.client ? ' · ' + r.client : ''}：上月没有任务 / 作业记录`)} />

      <div className="mz-card" style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
        <label className="mz-muted" style={{ display: 'flex', gap: 6, alignItems: 'center' }}>月份<input type="month" className="mz-input" value={period} max={thisMonth()} onChange={e => e.target.value && setPeriod(e.target.value)} /></label>
        <select className="mz-select" value={wh} onChange={e => setWh(e.target.value)}><option value="">全部仓库</option>{meta.warehouses.map(w => <option key={w.code} value={w.code}>{w.code} · {w.name}</option>)}</select>
        <select className="mz-select" value={client} onChange={e => setClient(e.target.value)}><option value="">全部客户</option>{meta.clients.map(c => <option key={c} value={c}>{c}</option>)}<option value="__none__">（未标客户）</option></select>
        <span className="mz-grow" />
        <button className="mz-btn mz-btn-s" onClick={loadOverview}>刷新</button>
      </div>

      <div className="mz-card ws-card">
        <h3>{ov.period} · 各仓库</h3>
        <table className="ws-t">
          <thead><tr><th>仓库</th><th>客户</th><th>完成任务</th><th>准时率</th><th>错误率</th><th>完成量</th><th>工时 作业 / 打卡</th><th>结果</th><th>发送</th></tr></thead>
          <tbody>{rows.map(r => {
            const on = sel && sel.warehouse_code === r.warehouse_code && sel.client === r.client;
            return (
              <tr key={`${r.warehouse_code}|${r.client ?? '*'}`} onClick={() => setSel({ warehouse_code: r.warehouse_code, client: r.client })} style={{ cursor: 'pointer', background: on ? 'var(--bg2)' : undefined }}>
                <td><b>{r.warehouse_code}</b> <span className="mz-muted">{r.warehouse_name}</span></td>
                <td>{r.client_label || r.customer?.name || '—'}</td>
                <td>{r.jobs_done}</td>
                <td>{pct(r.on_time_rate)} {r.on_time_state === 'bad' && <span className="mj-tag bad">低</span>}</td>
                <td>{pct(r.error_rate, 2)} {r.error_state === 'bad' && <span className="mj-tag bad">高</span>}</td>
                <td>{num(r.qty)}</td>
                <td>{num(r.job_hours)} / {num(r.clock_hours)} h</td>
                <td>{!r.has_data ? <span className="mj-tag">没数据</span> : r.met == null ? <span className="mj-tag">未设目标</span> : r.met ? <span className="mj-tag ok">达标</span> : <span className="mj-tag bad">{r.unmet_count} 项未达标</span>}</td>
                <td>{r.sent ? <span className="mj-tag ok">已发送</span> : <span className="mj-tag">未发</span>}</td>
              </tr>
            );
          })}</tbody>
        </table>
        {!rows.length && <div className="tm">这个月没有仓库 / 客户的记录。先在「现场派工」和「作业记录」把上月数据补齐。</div>}
        <div className="tm" style={{ marginTop: 8 }}>点一行查看明细、下载 PDF 或发给甲方。准时率 = 有时限任务里准时完成的比例；错误率 = 作业记录错误数 ÷ 作业量。</div>
      </div>

      {sel && !report && <Loading />}
      {report && (
        <div className="mz-card ws-card">
          <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10, marginBottom: 12 }}>
            <div><h3 style={{ margin: 0 }}>{report.period} · {report.warehouse.code} {report.warehouse.name}{report.client_label ? ` · ${report.client_label}` : ''}</h3>
              <div className="tm" style={{ marginTop: 4 }}>甲方：{report.customer ? `${report.customer.name}${report.customer.email ? ' · ' + report.customer.email : '（没登记邮箱）'}` : '未关联'} · 工作包：{report.package.package_no || '未建（目标值为空）'}
                {report.sent && <> · <span className="mj-tag ok">已发送</span> {de(report.sent.sent_at)} → {report.sent.to}（{report.sent.sent_by}）</>}</div></div>
            <div className="ab" style={{ gap: 8, flexWrap: 'wrap' }}>
              <button className="mz-btn mz-btn-s" onClick={() => openFile(`${A}/reports/pdf?year=${y}&month=${m}&warehouse_code=${report.warehouse.code}${clientParam(report.client)}`, token).catch(e => toast(e.message, 'err'))}>预览 PDF</button>
              <button className="mz-btn mz-btn-s" onClick={() => saveFile(`${A}/reports/pdf?year=${y}&month=${m}&warehouse_code=${report.warehouse.code}${clientParam(report.client)}`, token, `SLA_Report_${report.period}_${report.warehouse.code}.pdf`).catch(e => toast(e.message, 'err'))}>下载 PDF</button>
              <button className="mz-btn mz-btn-s" onClick={() => saveFile(`${A}/reports/markdown?year=${y}&month=${m}&warehouse_code=${report.warehouse.code}${clientParam(report.client)}`, token, `SLA_Report_${report.period}_${report.warehouse.code}.md`).catch(e => toast(e.message, 'err'))}>下载 Markdown</button>
              <button className="mz-btn mz-btn-p" disabled={!!sendDisabledWhy} title={sendDisabledWhy} onClick={() => setSendOpen(true)}>{report.sent ? '再发一次' : '发给甲方'}</button>
            </div>
          </div>
          {sendDisabledWhy && <div className="tm" style={{ marginBottom: 10 }}>{sendDisabledWhy}</div>}

          <div className="lb-kpis ws-kpis">
            <div><span>完成任务</span><b>{report.kpis.jobs_done}</b><span className="mz-muted">有时限 {report.kpis.with_limit}</span></div>
            <div className={report.kpis.on_time_state === 'bad' ? 'warn' : ''}><span>准时率</span><b>{pct(report.kpis.on_time_rate)}</b><span className="mz-muted">目标 {report.package.sla_on_time_target != null ? pct(report.package.sla_on_time_target) : '未设'}</span></div>
            <div className={report.kpis.error_state === 'bad' ? 'warn' : ''}><span>错误率</span><b>{pct(report.kpis.error_rate, 2)}</b><span className="mz-muted">目标 ≤ {report.package.sla_error_target != null ? pct(report.package.sla_error_target, 2) : '未设'}</span></div>
            <div className={report.kpis.volume_state === 'bad' ? 'warn' : ''}><span>完成量</span><b>{num(report.kpis.qty)}</b><span className="mz-muted">最低承诺 {report.package.min_monthly_volume != null ? `${num(report.package.min_monthly_volume)} ${report.package.min_volume_unit || ''}` : '未设'}</span></div>
            <div className={report.kpis.utilization != null && report.kpis.utilization < 0.75 ? 'warn' : ''}><span>工时利用率</span><b>{pct(report.kpis.utilization)}</b><span className="mz-muted">作业 {num(report.kpis.job_hours)} / 打卡 {num(report.kpis.clock_hours)} h</span></div>
          </div>

          <div className="ws-grid">
            <section className="mz-card ws-card">
              <h3>指标对照（合同目标）</h3>
              <table className="ws-t"><thead><tr><th>指标</th><th>实际 / 目标</th><th>结果</th></tr></thead>
                <tbody>{report.verdict.map(v => <tr key={v.kpi}><td>{v.label}<div className="mz-muted" style={{ fontSize: 11 }}>{v.label_de}</div></td><td>{v.text}</td><td><StateTag state={v.state} /></td></tr>)}</tbody></table>
              {!report.has_data && <div className="tm">这个月没有任务 / 作业记录，无法判定。</div>}
            </section>
            <section className="mz-card ws-card">
              <h3>原因线索</h3>
              <div className="tm"><b>等待 / 暂停</b>（客户原因可按排除事项说明）</div>
              {report.kpis.pauses.length ? <ul style={{ margin: '4px 0 10px', paddingLeft: 18 }}>{report.kpis.pauses.map(p => <li key={p.reason}>{p.label}：{p.count} 次 · {p.minutes} 分钟</li>)}</ul> : <div className="mz-muted" style={{ marginBottom: 10 }}>没有暂停记录</div>}
              <div className="tm"><b>问题监控</b> {report.kpis.issues.total} 个</div>
              {report.kpis.issues.by_category.length > 0 && <ul style={{ margin: '4px 0 10px', paddingLeft: 18 }}>{report.kpis.issues.by_category.map(c => <li key={c.category}>{c.label}：{c.count}</li>)}</ul>}
              <div className="tm"><b>质量事件</b> {report.kpis.quality_events.count} 件 · 扣款 {num(report.kpis.quality_events.deductions)} €</div>
              {report.kpis.quality_events.by_type.length > 0 && <ul style={{ margin: '4px 0 10px', paddingLeft: 18 }}>{report.kpis.quality_events.by_type.map(c => <li key={c.type}>{c.label}：{c.count}</li>)}</ul>}
              {report.kpis.late_jobs.length > 0 && <><div className="tm"><b>超时任务</b></div><ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>{report.kpis.late_jobs.map(j => <li key={j.job_no}>{j.job_no} {j.title}{j.reference_no ? ` · ${j.reference_no}` : ''}：超时 {j.late_minutes} 分钟</li>)}</ul></>}
            </section>
          </div>

          <section className="mz-card ws-card">
            <h3>每日</h3>
            <table className="ws-t"><thead><tr><th>日期</th><th>完成任务</th><th>准时率</th><th>完成量</th><th>作业量</th><th>错误</th><th>作业工时</th><th>打卡工时</th></tr></thead>
              <tbody>{report.days.map(d => <tr key={d.day}><td>{d.day}</td><td>{d.jobs_done}</td><td>{pct(d.on_time_rate)}</td><td>{num(d.qty)}</td><td>{num(d.op_qty)}</td><td>{num(d.error_qty)}</td><td>{num(d.job_hours)}</td><td>{num(d.clock_hours)}</td></tr>)}</tbody></table>
            {!report.days.length && <div className="tm">没有数据</div>}
            <div className="tm" style={{ marginTop: 6 }}>自动生成 {de(report.generated_at)} · 甲方 10 天内无异议视为认可（SLA 附件）。</div>
          </section>
        </div>
      )}

      {sendOpen && report && <SendModal token={token} meta={meta} report={report} y={y} m={m} toast={toast} onClose={() => setSendOpen(false)}
        onSent={() => { setSendOpen(false); loadOverview(); loadReport(sel); }} />}
    </div>
  );
}

function SendModal({ token, meta, report, y, m, toast, onClose, onSent }) {
  const [v, setV] = useState({ to: report.customer?.email || '', cc: '', account_id: meta.accounts.find(a => a.is_default)?.id || meta.accounts[0]?.id || '', note: '' });
  const [busy, setBusy] = useState(false);
  const set = (k, x) => setV(p => ({ ...p, [k]: x }));
  const send = async () => {
    setBusy(true);
    try {
      const r = await api(`${A}/reports/send`, { method: 'POST', token, body: {
        year: y, month: m, warehouse_code: report.warehouse.code, client: report.client === '' ? '__none__' : (report.client || null),
        to: v.to.split(/[;,]/).map(s => s.trim()).filter(Boolean), cc: v.cc.split(/[;,]/).map(s => s.trim()).filter(Boolean),
        account_id: v.account_id ? Number(v.account_id) : null, note: v.note || null } });
      if (r.status === 'sent') { toast(`已发给 ${r.to}`, 'ok'); onSent(); } else toast(`发送失败：${r.error}`, 'err');
    } catch (e) { toast(e.message, 'err'); } finally { setBusy(false); }
  };
  return (
    <Modal title={`发给甲方 · SLA 月报 ${report.period} · ${report.warehouse.code}`} onClose={onClose}
      footer={<><span className="mz-muted">PDF 自动作为附件；发出后记在「邮件与信函 › 已发送」并关联 {report.customer?.name}。</span><span className="mz-grow" /><button className="mz-btn" onClick={onClose}>取消</button><button className="mz-btn mz-btn-p" disabled={busy || !v.to.trim()} onClick={send}>{busy ? '发送中…' : '发送'}</button></>}>
      <div className="cb-form">
        <label>发件邮箱<select className="mz-select" value={v.account_id} onChange={e => set('account_id', e.target.value)}>{meta.accounts.map(a => <option key={a.id} value={a.id}>{a.name} · {a.address}</option>)}</select></label>
        <label>甲方<span className="mj-tag ok" style={{ alignSelf: 'flex-start' }}>{report.customer?.name}</span></label>
        <label className="cb-wide">收件人（多个用逗号；默认客户登记的邮箱）<input className="mz-input" value={v.to} onChange={e => set('to', e.target.value)} placeholder="name@kunde.de" /></label>
        <label className="cb-wide">抄送<input className="mz-input" value={v.cc} onChange={e => set('cc', e.target.value)} /></label>
        <label className="cb-wide">备注（写进邮件正文，比如复盘会时间、未达标的说明）<textarea className="mz-input as-q" rows="4" value={v.note} onChange={e => set('note', e.target.value)} /></label>
        {report.met === false && <div className="cb-wide tm">这份报告有 {report.unmet_count} 项未达标。发之前确认已经核对过原因；客户原因的等待时间请在备注里说明。</div>}
      </div>
    </Modal>
  );
}
