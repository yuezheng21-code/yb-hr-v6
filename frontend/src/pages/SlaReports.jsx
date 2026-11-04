import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';
import { openFile, saveFile } from './PersonnelFile.jsx';

const A = '/api/v1/sla';
const pct = (v, d = 1) => (v == null ? '—' : `${(v * 100).toFixed(d)}%`);
const num = v => (v == null ? '—' : Number(v).toLocaleString('de-DE', { maximumFractionDigits: 1 }));
const eur = v => (v == null ? '—' : `${Number(v).toLocaleString('de-DE', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} €`);
const wmsActual = v => (v.actual == null ? '—' : v.unit === 'pct' ? pct(v.actual) : `${Number(v.actual).toLocaleString('de-DE', { maximumFractionDigits: 2 })} / 万件`);
const wmsTarget = v => (v.target == null ? '未设' : v.unit === 'pct' ? `≥ ${pct(v.target)}` : `≤ ${Number(v.target).toLocaleString('de-DE', { maximumFractionDigits: 2 })} / 万件`);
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
  const navigate = useNavigate();
  const [meta, setMeta] = useState(null);
  const [period, setPeriod] = useState(prevMonth());
  const [billing, setBilling] = useState(false);
  const [billed, setBilled] = useState(null);   // the shortfall draft just created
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
  useEffect(() => { if (sel) { setReport(null); setBilled(null); loadReport(sel); } }, [sel]); // eslint-disable-line react-hooks/exhaustive-deps
  const billShortfall = async () => {
    const s = report.shortfall;
    if (!report.has_data && !window.confirm('这个月没有任何任务 / 作业记录。确认甲方真的没有来货（不是现场漏录）后再生成补差账单。继续？')) return;
    if (!window.confirm(`生成补差账单草稿：差 ${num(s.shortfall)} ${s.unit} × ${eur(s.price)} = ${eur(s.amount)}（净额）给 ${report.customer?.name}？\n草稿不会发给客户，财务核对后在「财务中心 › 甲方账单」开具。`)) return;
    setBilling(true);
    try {
      const r = await api(`${A}/reports/shortfall-invoice`, { method: 'POST', token, body: {
        year: y, month: m, warehouse_code: report.warehouse.code, client: report.client === '' ? '__none__' : (report.client || null) } });
      setBilled(r);
      toast(`补差账单草稿 #${r.id} 已生成（净额 ${eur(r.net)}）`, 'ok');
      loadReport(sel);
    } catch (e) { toast(e.message, 'err'); } finally { setBilling(false); }
  };

  if (!meta || !ov) return <Loading />;
  const rows = ov.rows.filter(r => (!wh || r.warehouse_code === wh) && (!client || (client === '__none__' ? r.client === '' : r.client === client)));
  const noData = ov.rows.filter(r => !r.has_data);
  const steps = [
    { label: '数据齐全', sub: `${ov.with_data} / ${ov.rows.length} 个仓库有记录`, state: ov.rows.length === 0 ? 'bad' : ov.with_data ? 'done' : 'bad',
      help: '月报用的全是系统里已有的数据：「现场派工」完成的任务（准时率）、「作业记录」的数量和错误数（错误率）、打卡（工时）、问题监控和质量事件；对接了 WMS 的仓库还有 WMS 每天推送的仓内指标（收货准确率、当日发出率、账实相符率、货损）。哪个仓库没数据，先去把上月的任务 / 作业记录补齐，再回来。没对接 WMS 的仓库：在「客户仓 WMS」点「生成对接码」，粘到 WMS 的「系统设置 › 对接 HR 系统」。' },
    { label: '生成', sub: report ? `${report.warehouse.code} ${report.period}` : '点一行就生成', state: report ? 'done' : ov.with_data ? 'cur' : 'todo',
      help: '在下面的表里点一行（仓库 / 客户），右边立刻生成这个月的报告，不用别的操作。目标值来自「客户合同与工作包」里该工作包的 SLA 目标。' },
    { label: '核对（未达标项）', sub: ov.unmet ? `${ov.unmet} 个未达标` : '没有未达标', state: !report ? 'todo' : report.met === false ? 'cur' : 'done',
      help: '红色的是未达标项。先看「超时任务」和「等待 / 暂停」：客户原因（等货、等车）按 SLA 排除事项不算我们的；作业记录有错先去「作业记录」改，再回来重新生成。' },
    { label: '发给甲方', sub: ov.sent ? `已发 ${ov.sent}` : '还没发', state: report?.sent ? 'done' : report ? 'cur' : 'todo',
      help: '点「发给甲方」：收件人默认是客户登记的邮箱，可以改；写一句备注（比如复盘会时间）；系统生成 PDF、从运营 / 财务邮箱发出。SLA 附件约定每月 5 日前发。' },
    { label: '存档', state: report?.sent ? 'done' : 'todo',
      help: '发送成功后，邮件和 PDF 自动记在「邮件与信函 › 已发送」并关联到这个客户，这里显示「已发送」；不用再手工存档。' },
    { label: '验收 / 异议期（开票依据）', sub: report ? `${report.deemed_werktage} 个 Werktage` : '按合同', state: report?.sent ? 'cur' : 'todo',
      help: '承揽 / 服务的账单只认交付证明：从系统发出的月报自动登记发送日期；在系统外发的（邮件、纸质、甲方门户），财务在下面「交付证明」手工登记发送日期。承揽：月报上写「Abnahme verlangt」，甲方收到后 N 个 Werktage（周一到周六，不含现场所在州的法定节假日；N 是合同字段，默认 5）没有写明缺陷拒绝验收就视为验收，账单草稿才会生成这些行；甲方明确认可当天就能开；有异议的先处理、发更正版。服务：服务证明发出当天就能开票，月报上写明异议期（同一个 N）；甲方有异议照样登记，不挡开票，异议成立的开票前改行、开票后开贷记单。期限的日期只写在从系统发出的那一份（邮件正文和附件 PDF，当天就登记交付证明）：承揽写「Abnahme verlangt — Frist bis（日期）」，服务写「Einwandfrist bis（日期）」；下载的 PDF / Markdown 不知道哪天发出，不写日期，只写「innerhalb von N Werktagen … nach Zugang」（收到后 N 个 Werktage），手工发出后在下面「交付证明」登记实际发送日期。只影响开票，工资不等甲方。' },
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
          <thead><tr><th>仓库</th><th>客户</th><th>完成任务</th><th>准时率</th><th>错误率</th><th>完成量</th><th>工时 作业 / 打卡</th><th>WMS / 补差</th><th>结果</th><th>发送</th></tr></thead>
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
                <td>{r.wms_has_data ? <span className="mj-tag ok">WMS</span> : <span className="mj-tag">无 WMS</span>}{' '}
                  {r.shortfall_state === 'short' ? <span className="mj-tag warn">补差 {eur(r.shortfall_amount)}</span> : r.shortfall_state === 'no_price' ? <span className="mj-tag bad">缺单价</span> : r.shortfall_state === 'no_volume' ? <span className="mj-tag bad">作业量待核对</span> : null}</td>
                <td>{!r.has_data ? <span className="mj-tag">没数据</span> : r.met == null ? <span className="mj-tag">未设目标</span> : r.met ? <span className="mj-tag ok">达标</span> : <span className="mj-tag bad">{r.unmet_count} 项未达标</span>}</td>
                <td>{r.sent ? <span className="mj-tag ok">已发送</span> : <span className="mj-tag">未发</span>}</td>
              </tr>
            );
          })}</tbody>
        </table>
        {!rows.length && <div className="tm">这个月没有仓库 / 客户的记录。先在「现场派工」和「作业记录」把上月数据补齐。</div>}
        <div className="tm" style={{ marginTop: 8 }}>点一行查看明细、下载 PDF 或发给甲方。准时率 = 有时限任务里准时完成的比例；错误率 = 作业记录错误数 ÷ 作业量；「补差」= 没达到工作包最低承诺量时按单价算出的补差金额（只是提示，财务点按钮才生成账单草稿）。</div>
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
            {/* with a minimum volume: the package's own volume in its unit (the number the shortfall uses), else the report's quantity */}
            <div className={report.kpis.volume_state === 'bad' || report.kpis.volume_problem ? 'warn' : ''}><span>完成量</span>
              <b>{!report.package.min_monthly_volume ? num(report.kpis.qty) : report.kpis.volume_problem ? '无法计算' : num(report.kpis.volume_actual)}</b>
              <span className="mz-muted">{report.package.min_monthly_volume ? `工作包合计 · 最低承诺 ${num(report.package.min_monthly_volume)} ${report.package.min_volume_unit || ''}` : '最低承诺 未设'}</span></div>
            <div className={report.kpis.utilization != null && report.kpis.utilization < 0.75 ? 'warn' : ''}><span>工时利用率{report.labour_input_hidden ? '（仅内部）' : ''}</span><b>{pct(report.kpis.utilization)}</b><span className="mz-muted">作业 {num(report.kpis.job_hours)} / 打卡 {num(report.kpis.clock_hours)} h{report.labour_input_hidden ? ' · 承揽 / 服务：发给甲方的 PDF 不含工时' : ''}</span></div>
            <div className={['short', 'no_price', 'no_volume'].includes(report.shortfall.state) ? 'warn' : ''}><span>最低承诺量补差</span>
              <b>{report.shortfall.state === 'short' ? eur(report.shortfall.amount) : report.shortfall.state === 'no_price' ? '缺单价' : report.shortfall.state === 'no_volume' ? '作业量待核对' : report.shortfall.state === 'ok' ? '无需补差' : '—'}</b>
              <span className="mz-muted">{['short', 'no_price'].includes(report.shortfall.state) ? `差 ${num(report.shortfall.shortfall)} ${report.shortfall.unit}` : report.shortfall.min ? `承诺 ${num(report.shortfall.min)} ${report.shortfall.unit}` : '未设最低承诺量'}</span></div>
          </div>

          <div className="ws-grid">
            <section className="mz-card ws-card">
              <h3>指标对照（合同目标）</h3>
              <table className="ws-t"><thead><tr><th>指标</th><th>实际 / 目标</th><th>结果</th></tr></thead>
                <tbody>{report.verdict.map(v => <tr key={v.kpi}><td>{v.label}<div className="mz-muted" style={{ fontSize: 11 }}>{v.label_de}</div></td><td>{v.text}</td><td>{v.kpi === 'volume' && report.kpis.volume_problem ? <span className="mj-tag bad">无法判定</span> : <StateTag state={v.state} />}</td></tr>)}</tbody></table>
              {!report.has_data && <div className="tm">这个月没有任务 / 作业记录，无法判定。</div>}
            </section>
            <section className="mz-card ws-card">
              <h3>原因线索</h3>
              <div className="tm"><b>等待 / 暂停</b>（客户原因可按排除事项说明）</div>
              {report.kpis.pauses.length ? <ul style={{ margin: '4px 0 10px', paddingLeft: 18 }}>{report.kpis.pauses.map(p => <li key={p.reason}>{p.label}：{p.count} 次 · {p.minutes} 分钟</li>)}</ul> : <div className="mz-muted" style={{ marginBottom: 10 }}>没有暂停记录</div>}
              <div className="tm"><b>问题监控</b> {report.kpis.issues.total} 个</div>
              {report.kpis.issues.by_category.length > 0 && <ul style={{ margin: '4px 0 10px', paddingLeft: 18 }}>{report.kpis.issues.by_category.map(c => <li key={c.category}>{c.label}：{c.count}</li>)}</ul>}
              <div className="tm"><b>质量事件</b> {report.kpis.quality_events.count} 件 · <span title="客户向公司收的罚款 / 扣款，由公司承担，不扣员工工资">客户扣款（公司承担）</span> {num(report.kpis.quality_events.customer_chargebacks ?? report.kpis.quality_events.deductions)} €</div>
              {report.kpis.quality_events.by_type.length > 0 && <ul style={{ margin: '4px 0 10px', paddingLeft: 18 }}>{report.kpis.quality_events.by_type.map(c => <li key={c.type}>{c.label}：{c.count}</li>)}</ul>}
              {report.kpis.late_jobs.length > 0 && <><div className="tm"><b>超时任务</b></div><ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>{report.kpis.late_jobs.map(j => <li key={j.job_no}>{j.job_no} {j.title}{j.reference_no ? ` · ${j.reference_no}` : ''}：超时 {j.late_minutes} 分钟</li>)}</ul></>}
            </section>
          </div>

          <div className="ws-grid">
            <section className="mz-card ws-card">
              <h3>WMS 仓内指标</h3>
              {report.wms.has_data ? <>
                <table className="ws-t"><thead><tr><th>指标</th><th>依据（本月合计）</th><th>实际</th><th>目标</th><th>结果</th></tr></thead>
                  <tbody>{report.wms.kpis.map(v => <tr key={v.kpi}><td>{v.label}<div className="mz-muted" style={{ fontSize: 11 }}>{v.label_de}</div></td><td>{v.basis}</td><td>{wmsActual(v)}</td><td>{wmsTarget(v)}</td><td><StateTag state={v.state} /></td></tr>)}</tbody></table>
                <div className="tm" style={{ marginTop: 6 }}>{report.wms.text}。月度值 = 每天的分子相加 ÷ 分母相加（不是把每天的比率取平均）。目标在「客户合同与工作包 › 工作包」的 WMS 目标里填。</div>
                <div className="tm"><b>WMS 异常</b> {report.wms.exceptions.opened} 个{report.wms.exceptions.by_category.length > 0 && '：' + report.wms.exceptions.by_category.map(c => `${c.label} ${c.count}`).join('、')}</div>
                <div className="tm">货损按这些 WMS 异常类别计：{report.wms.damage_categories.join(', ') || '—'}。收货差异里也有供应商少发 / 多发和运输破损，不一定是我方原因：核对后在发给甲方的备注里按 SLA 排除事项说明。</div>
              </> : <div className="tm">{report.wms.text}。{report.client === '' ? '「未标客户」的任务没有对应的 WMS 客户编码。' : '怎么接：在「客户仓 WMS」给这个仓库点「生成对接码」，粘到 WMS 的「系统设置 › 对接 HR 系统」，点「连接」；之后 WMS 每隔几分钟推送昨天和今天的数据。按客户的报告要求 HR 任务上的客户名和 WMS 的客户编码一致，否则只在整仓报告里显示合计。'}</div>}
            </section>
            <section className="mz-card ws-card">
              <h3>最低承诺量补差（Mindermengenausgleich）</h3>
              <div style={{ marginBottom: 6 }}>{report.shortfall.state === 'short' ? <span className="mj-tag warn">需补差</span> : report.shortfall.state === 'no_price' ? <span className="mj-tag bad">缺单价</span> : report.shortfall.state === 'no_volume' ? <span className="mj-tag bad">作业量待核对 · 不算补差</span> : report.shortfall.state === 'ok' ? <span className="mj-tag ok">达到承诺量</span> : <span className="mj-tag">不计算</span>} {report.shortfall.text}</div>
              {report.shortfall.notes.length > 0 && <ul style={{ margin: '4px 0 8px', paddingLeft: 18 }}>{report.shortfall.notes.map(n => <li key={n} className="tm">{n}</li>)}</ul>}
              {report.shortfall.unlinked_jobs?.length > 0 && <div style={{ margin: '6px 0 8px' }}>
                <div className="tm"><b>挡住补差的任务（原因见每行）</b>：在「现场派工」打开任务点「更正」选那天有效的所属工作包，或取消挂接、按客户和日期自动归属（要有现场派工权限）；原因是「当天没有有效的工作包」的，先在「客户合同与工作包」核对工作包的生效日期。改好后重新打开这份月报。</div>
                <table className="ws-t"><thead><tr><th>任务</th><th>日期</th><th>完成量</th><th>现挂工作包</th><th>原因</th><th /></tr></thead>
                  <tbody>{report.shortfall.unlinked_jobs.map(j => <tr key={j.id}>
                    <td>{j.job_no} {j.title}{j.source === 'wms' && <span className="mj-tag" style={{ marginLeft: 4 }}>WMS</span>}</td><td>{j.day || '—'}</td><td>{num(j.done_qty)} {j.unit}</td>
                    <td>{j.package_no ? <span className="mj-tag bad">{j.package_no} · 那天不生效</span> : '—'}</td>
                    <td>{j.reason_text || '—'}</td>
                    <td><button className="mz-btn mz-btn-s" onClick={() => navigate(`/site-dispatch?warehouse=${encodeURIComponent(j.warehouse_code)}`, { state: { fixJob: j } })}>去「现场派工」挂工作包</button></td>
                  </tr>)}</tbody></table>
                {report.shortfall.unlinked_total > report.shortfall.unlinked_jobs.length && <div className="tm">还有 {report.shortfall.unlinked_total - report.shortfall.unlinked_jobs.length} 条没有列出（只列前 {report.shortfall.unlinked_jobs.length} 条）：先改好这些，重新打开这份月报会列出下一批。</div>}
              </div>}
              {report.shortfall.state === 'no_price' && <div className="tm">怎么办：打开「客户合同与工作包」→「③ 仓库工作包」→ 这个工作包（{report.package.package_no || '—'}）那一行点「价格」→ 在「新价格（从某日起）」录一条：价格类型选「客户单价（应收）」，计价方式和承诺量单位「{report.shortfall.unit || '—'}」对上（按小时的承诺量选「每小时」，柜选「每柜」，其他选「每件」并把计件单位填「{report.shortfall.unit || '箱'}」），生效日不晚于本月第一天，保存后重新打开这份月报。只对某个作业的单价不算。财务、管理员、人事、经理都可以录价格。</div>}
              {(report.shortfall.cancel_notice_days != null || report.shortfall.cancel_fee_pct != null) && <div className="tm">合同约定的取消条款：提前 {report.shortfall.cancel_notice_days ?? '—'} 天取消，否则收承诺量的 {report.shortfall.cancel_fee_pct ?? '—'}%。<b>只是列出合同事实，系统不会自动算、也不会自动收取消费</b>；发生取消时由财务按合同手工开票。</div>}
              {report.shortfall.state === 'short' && <div className="ab" style={{ gap: 8, flexWrap: 'wrap', marginTop: 10, alignItems: 'center' }}>
                {report.shortfall.invoice || billed
                  ? <><span className="mj-tag ok">已生成补差账单{(report.shortfall.invoice?.invoice_no) ? ` ${report.shortfall.invoice.invoice_no}` : ` 草稿 #${report.shortfall.invoice?.id || billed.id}`}</span>
                    <button className="mz-btn mz-btn-s" onClick={() => navigate('/finance?tab=invoices')}>去「财务中心 › 甲方账单」查看</button></>
                  : <button className="mz-btn mz-btn-p" disabled={billing || !meta.can_bill || !report.month_complete || !report.customer}
                      title={!meta.can_bill ? '只有财务或管理员可以生成补差账单' : !report.month_complete ? '这个月还没结束，月底后再生成' : !report.customer ? '这个仓库没有关联甲方' : ''}
                      onClick={billShortfall}>{billing ? '生成中…' : '生成补差账单草稿'}</button>}
                {!report.shortfall.invoice && !billed && <span className="tm">{!meta.can_bill ? '只有财务或管理员可以生成；请把这份报告转给财务。' : !report.month_complete ? '这个月还没结束，月底后再生成。' : '只生成草稿，不发给客户；财务核对后在「财务中心 › 甲方账单」开具。'}</span>}
              </div>}
            </section>
          </div>

          <section className="mz-card ws-card">
            <h3>每日</h3>
            <table className="ws-t"><thead><tr><th>日期</th><th>完成任务</th><th>准时率</th><th>完成量</th><th>作业量</th><th>错误</th><th>作业工时</th><th>打卡工时</th></tr></thead>
              <tbody>{report.days.map(d => <tr key={d.day}><td>{d.day}</td><td>{d.jobs_done}</td><td>{pct(d.on_time_rate)}</td><td>{num(d.qty)}</td><td>{num(d.op_qty)}</td><td>{num(d.error_qty)}</td><td>{num(d.job_hours)}</td><td>{num(d.clock_hours)}</td></tr>)}</tbody></table>
            {!report.days.length && <div className="tm">没有数据</div>}
            <div className="tm" style={{ marginTop: 6 }}>自动生成 {de(report.generated_at)} · {report.deadline_text_zh || `甲方收到后 ${report.deemed_werktage} 个 Werktage（周一到周六，不含法定节假日）内无异议视为认可`}（合同字段；日期按今天发出算）。
              {report.labour_input_hidden && ' 承揽 / 服务：发给甲方的 PDF 和 Markdown 不含作业工时、打卡工时和每日工时列。'}</div>
          </section>
        </div>
      )}

      <DeliveryProofs token={token} toast={toast} y={y} m={m} report={report} />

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

const PROOF_KINDS = { sla_report: 'SLA 月报', leistungsnachweis: 'Leistungsnachweis（交付证明）', abnahmeprotokoll: 'Abnahmeprotokoll（验收记录）', service_proof: '服务证明' };
const PROOF_STATE = { waiting: ['等期限', ''], deemed: ['视为认可', 'ok'], accepted: ['甲方已认可', 'ok'], objected: ['甲方有异议', 'bad'], withdrawn: ['已作废', ''],
  sent: ['已发出 · 可开票', 'ok'] };   // sent = 服务合同：发出即可开票（异议也照常开，走更正 / 贷记单）
const MODEL_LABEL = { aueg: '派遣', werkvertrag: '承揽', dienstvertrag: '服务' };
const monthBounds = (y, m) => [`${y}-${String(m).padStart(2, '0')}-01`, new Date(Date.UTC(y, m, 0)).toISOString().slice(0, 10)];
const todayIso = () => { const t = new Date(); return `${ym(t)}-${String(t.getDate()).padStart(2, '0')}`; };

/** 交付证明（阶段 0.8 计费闸门）：财务登记哪天把月度交付证明 / SLA 月报发给了甲方、甲方认可或异议；
 * 承揽的账单草稿只生成「雇主已确认 + 交付证明已发 + N 个 Werktage 无异议（或明确认可）」的行；
 * 服务：「雇主已确认 + 服务证明已发」即可，异议登记后不挡开票（议题 4）。 */
function DeliveryProofs({ token, toast, y, m, report }) {
  const [from, to] = monthBounds(y, m);
  const [data, setData] = useState(null);
  const [form, setForm] = useState(null);
  const load = () => api(`${A}/delivery-proofs?date_from=${from}&date_to=${to}`, { token }).then(setData).catch(e => toast(e.message, 'err'));
  useEffect(() => { setData(null); load(); }, [y, m, report?.sent?.id]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!data) return null;
  const contracts = data.contracts.filter(c => c.delivery_model !== 'aueg');
  const newForm = () => setForm({ customer_contract_id: contracts[0]?.id || '', warehouse_code: report?.warehouse?.code || '', period_from: from, period_to: to,
    kind: 'leistungsnachweis', sent_on: todayIso(), received_on: '', document_ref: '', recipient: '' });
  const save = async () => {
    try {
      await api(`${A}/delivery-proofs`, { method: 'POST', token, body: { ...form, customer_contract_id: Number(form.customer_contract_id),
        warehouse_code: form.warehouse_code || null, received_on: form.received_on || null, document_ref: form.document_ref || null, recipient: form.recipient || null } });
      toast('已登记发送日期', 'ok'); setForm(null); load();
    } catch (e) { toast(e.message, 'err'); }
  };
  const decide = async (p, decision) => {
    const note = decision === 'object' ? window.prompt('甲方异议的内容（必填）') : decision === 'withdraw' ? window.prompt('作废原因（例如：发错了 / 已被更正版取代）') : '';
    if (decision === 'object' && !note) return;
    if (decision === 'withdraw' && note === null) return;
    const on = decision === 'withdraw' ? null : (window.prompt(decision === 'accept' ? '甲方认可的日期（YYYY-MM-DD，不能是将来）' : '甲方提异议的日期（YYYY-MM-DD，不能是将来）', todayIso()) || null);
    if (on && on > todayIso()) { toast('日期不能是将来的日期：请在甲方实际认可 / 提异议的那天或之后登记', 'err'); return; }
    try { await api(`${A}/delivery-proofs/${p.id}/decision`, { method: 'POST', token, body: { decision, on, note: note || null } }); load(); }
    catch (e) { toast(e.message, 'err'); }
  };
  const setDays = async c => {
    const v = window.prompt(`合同 ${c.contract_no} 的「${c.delivery_model === 'dienstvertrag' ? '异议期' : '验收期限'} Werktage」（1–30，默认 5）`, String(c.deemed_acceptance_werktage));
    if (!v) return;
    try { await api(`${A}/contracts/${c.id}/deemed-werktage`, { method: 'PUT', token, body: { deemed_acceptance_werktage: Number(v) } }); toast('已保存', 'ok'); load(); }
    catch (e) { toast(e.message, 'err'); }
  };
  return (
    <div className="mz-card ws-card">
      <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
        <h3 style={{ margin: 0 }}>交付证明 · 视为认可（承揽 / 服务的开票依据）</h3>
        {data.can_record && <button className="mz-btn mz-btn-s" disabled={!contracts.length} onClick={newForm}>登记发送日期</button>}
      </div>
      <div className="tm" style={{ margin: '6px 0 10px' }}>从这里发出的 SLA 月报自动登记；在系统外发的由财务登记。期限从甲方收到的第二天起数（周一到周六，不含法定节假日）：承揽是验收期限（到期没有写明缺陷的拒绝就视为验收），服务是异议期（服务证明发出就能开票，异议登记后走更正或贷记单，不挡开票）。只影响开票，工资不等甲方。派遣的工时由甲方在「三方核验」逐人确认，不用登记。
        同一范围（工作包 / 仓库 / 整份合同）以最新一条为准，有工作包级的证明时按工作包级；整份合同的新证明盖不过工作包的异议——是更正版就把有异议的那条作废，或发同一范围的更正版。供应商对账 / 结算和项目毛利里的承揽 / 服务行也按这里的认可算。</div>
      <table className="ws-t"><thead><tr><th>合同</th><th>仓库 / 工作包</th><th>期间</th><th>类型</th><th>发出 / 收到</th><th>期限</th><th>状态</th><th /></tr></thead>
        <tbody>{data.items.map(p => {
          const [label, tone] = PROOF_STATE[p.state] || [p.state, ''];
          return <tr key={p.id}>
            <td>{p.contract_no}<div className="mz-muted" style={{ fontSize: 11 }}>{p.customer_name} · {MODEL_LABEL[p.delivery_model] || p.delivery_model}</div></td>
            <td>{p.warehouse_code || '全部'}{p.package_no ? ` · ${p.package_no}` : ''}</td>
            <td>{p.period_from} – {p.period_to}</td>
            <td>{p.kind_label}{p.source === 'sla_mail' && <span className="mj-tag" style={{ marginLeft: 4 }}>系统发出</span>}</td>
            <td>{p.sent_on}{p.received_on ? ` / ${p.received_on}` : ''}</td>
            <td>{p.deemed_werktage} 个 Werktage · {p.deadline_kind === 'objection' ? `异议期到 ${p.deadline_until}` : `验收期限到 ${p.deadline_until}`}</td>
            <td><span className={`mj-tag ${tone}`}>{label}</span><div className="mz-muted" style={{ fontSize: 11 }}>{p.state_text}</div></td>
            <td>{data.can_record && p.status !== 'withdrawn' && <span className="ab" style={{ gap: 4 }}>
              {p.status !== 'accepted' && <button className="mz-btn mz-btn-s" onClick={() => decide(p, 'accept')}>甲方认可</button>}
              {p.status !== 'objected' && <button className="mz-btn mz-btn-s" onClick={() => decide(p, 'object')}>甲方异议</button>}
              <button className="mz-btn mz-btn-s" onClick={() => decide(p, 'withdraw')}>作废</button></span>}</td>
          </tr>;
        })}</tbody></table>
      {!data.items.length && <div className="tm">这个月还没有登记交付证明：承揽 / 服务的账单草稿不会生成这个月的行。</div>}
      {data.can_record && contracts.length > 0 && <div className="tm" style={{ marginTop: 8 }}>合同的视为认可期限：{contracts.map(c => (
        <button key={c.id} className="mz-btn mz-btn-s" style={{ marginLeft: 6 }} onClick={() => setDays(c)}>{c.contract_no} · {c.deemed_acceptance_werktage} 个 Werktage</button>))}</div>}
      {form && <Modal title="登记交付证明的发送日期" onClose={() => setForm(null)}
        footer={<><span className="mz-grow" /><button className="mz-btn" onClick={() => setForm(null)}>取消</button><button className="mz-btn mz-btn-p" disabled={!form.customer_contract_id || !form.sent_on} onClick={save}>登记</button></>}>
        <div className="cb-form">
          <label className="cb-wide">合同（承揽 / 服务）<select className="mz-select" value={form.customer_contract_id} onChange={e => setForm({ ...form, customer_contract_id: e.target.value })}>
            {contracts.map(c => <option key={c.id} value={c.id}>{c.contract_no} · {c.customer_name} · {MODEL_LABEL[c.delivery_model]}</option>)}</select></label>
          <label>仓库（空 = 合同的所有仓）<input className="mz-input" value={form.warehouse_code} onChange={e => setForm({ ...form, warehouse_code: e.target.value.toUpperCase() })} /></label>
          <label>类型<select className="mz-select" value={form.kind} onChange={e => setForm({ ...form, kind: e.target.value })}>{Object.entries(PROOF_KINDS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
          <label>期间从<input type="date" className="mz-input" value={form.period_from} onChange={e => setForm({ ...form, period_from: e.target.value })} /></label>
          <label>期间到<input type="date" className="mz-input" value={form.period_to} onChange={e => setForm({ ...form, period_to: e.target.value })} /></label>
          <label>发送日期<input type="date" className="mz-input" value={form.sent_on} max={todayIso()} onChange={e => setForm({ ...form, sent_on: e.target.value })} /></label>
          <label>签认人收到日期（空 = 发送日期）<input type="date" className="mz-input" value={form.received_on} min={form.sent_on || undefined} max={todayIso()} onChange={e => setForm({ ...form, received_on: e.target.value })} /></label>
          <label className="cb-wide">文件 / 编号<input className="mz-input" value={form.document_ref} onChange={e => setForm({ ...form, document_ref: e.target.value })} placeholder="Leistungsnachweis 10/2026" /></label>
          <label className="cb-wide">收件人<input className="mz-input" value={form.recipient} onChange={e => setForm({ ...form, recipient: e.target.value })} /></label>
        </div>
      </Modal>}
    </div>
  );
}
