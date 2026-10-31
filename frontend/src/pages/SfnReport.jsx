import { useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';

const eur = v => `€${Number(v || 0).toLocaleString('de-DE', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const lastMonth = () => { const d = new Date(); d.setDate(0); return d.toISOString().slice(0, 7); };

/** § 3b EStG: which part of the shift bonuses is tax- and contribution-free, what it saves, and where more is possible. */
export default function SfnReport({ token }) {
  const toast = useToast();
  const [period, setPeriod] = useState(lastMonth());
  const [rates, setRates] = useState({ employer_sv_rate: 0.21, employee_sv_rate: 0.21, tax_rate: 0.15 });
  const [data, setData] = useState(null);
  useEffect(() => {
    setData(null);
    const q = new URLSearchParams({ period, ...rates });
    api(`/api/v1/finance/sfn/report?${q}`, { token }).then(setData).catch(e => toast(e.message, 'err'));
  }, [period, rates.employer_sv_rate, rates.employee_sv_rate, rates.tax_rate]); // eslint-disable-line react-hooks/exhaustive-deps

  const t = data?.total;
  return (
    <div className="mz-card">
      <p className="mz-muted" style={{ marginTop: 0, lineHeight: 1.7 }}>
        夜班（20–6 点）、周日、法定节假日的补贴，按 § 3b EStG 在法定比例内免个税；时薪基数 25 € 以内还免社保。
        这里不改任何人的工资，只是把已经发的班次补贴按打卡时间拆成「免税」和「要交税」两部分，工资条和 DATEV 导出自动分开。
        周六补贴、超过法定比例或没有上下班时间的部分照常计税。
      </p>
      <div className="cb-actions" style={{ marginBottom: 12 }}>
        <span className="mz-muted">月份</span>
        <input className="mz-input" type="month" value={period} onChange={e => setPeriod(e.target.value)} style={{ width: 160 }} />
        <span className="mz-grow" />
        <span className="mz-muted">估算用：公司社保</span>
        <input className="mz-input" style={{ width: 70 }} value={rates.employer_sv_rate} onChange={e => setRates(r => ({ ...r, employer_sv_rate: e.target.value }))} />
        <span className="mz-muted">员工社保</span>
        <input className="mz-input" style={{ width: 70 }} value={rates.employee_sv_rate} onChange={e => setRates(r => ({ ...r, employee_sv_rate: e.target.value }))} />
        <span className="mz-muted">个税边际</span>
        <input className="mz-input" style={{ width: 70 }} value={rates.tax_rate} onChange={e => setRates(r => ({ ...r, tax_rate: e.target.value }))} />
      </div>
      {!data ? <Loading /> : <>
        {!data.lodas_ready && t.tax_free > 0 && <div className="mz-warn" style={{ padding: 10, borderRadius: 8, marginBottom: 12 }}>
          系统设置里还没有填 § 3b 的 LODAS 工资项目（lodas_la_sfn_free / lodas_la_sfn_sv）：在填好之前，导出给 DATEV 的补贴仍然全额计税。
          请让税务所在 LODAS 里建好这两个工资项目（steuer- und SV-frei / steuerfrei, SV-pflichtig），把编号填到「系统设置 › DATEV」。
        </div>}
        <div className="mz-stats" style={{ marginBottom: 14 }}>
          <div className="mz-stat"><div className="mz-stat-v">{eur(t.bonus)}</div><div className="mz-stat-l">本月班次补贴</div></div>
          <div className="mz-stat"><div className="mz-stat-v" style={{ color: 'var(--gn)' }}>{eur(t.tax_free)}</div><div className="mz-stat-l">其中免个税（§ 3b）</div></div>
          <div className="mz-stat"><div className="mz-stat-v" style={{ color: 'var(--gn)' }}>{eur(t.sv_free)}</div><div className="mz-stat-l">其中也免社保</div></div>
          <div className="mz-stat"><div className="mz-stat-v">{eur(t.taxable)}</div><div className="mz-stat-l">照常计税</div></div>
          <div className="mz-stat"><div className="mz-stat-v">{eur(data.estimate.employer_sv_saved)}</div><div className="mz-stat-l">公司少交社保（约，全年 {eur(data.estimate.employer_sv_saved_year)}）</div></div>
          <div className="mz-stat"><div className="mz-stat-v">{eur(data.estimate.employee_net_gain)}</div><div className="mz-stat-l">工人多到手（约，全年 {eur(data.estimate.employee_net_gain_year)}）</div></div>
        </div>
        {!!data.hints.length && <div style={{ marginBottom: 14 }}>
          <h4 style={{ margin: '0 0 6px' }}>还可以做什么</h4>
          <ul style={{ margin: 0, paddingLeft: 18, lineHeight: 1.7 }}>{data.hints.map((h, i) => <li key={i}>{h}</li>)}</ul>
        </div>}
        <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
          <thead><tr><th>员工</th><th style={{ textAlign: 'right' }}>夜班 h</th><th style={{ textAlign: 'right' }}>周日 h</th><th style={{ textAlign: 'right' }}>节假日 h</th>
            <th style={{ textAlign: 'right' }}>周六 h</th><th style={{ textAlign: 'right' }}>补贴</th><th style={{ textAlign: 'right' }}>免税</th><th style={{ textAlign: 'right' }}>免社保</th>
            <th style={{ textAlign: 'right' }}>计税</th><th style={{ textAlign: 'right' }}>缺打卡时间</th></tr></thead>
          <tbody>{data.rows.map(r => <tr key={r.employee_id}>
            <td>{r.name} <span className="mz-muted">{r.emp_no}</span></td>
            <td style={{ textAlign: 'right' }}>{r.hours.night}</td><td style={{ textAlign: 'right' }}>{r.hours.sunday}</td>
            <td style={{ textAlign: 'right' }}>{r.hours.holiday}</td><td style={{ textAlign: 'right' }}>{r.hours.saturday}</td>
            <td style={{ textAlign: 'right' }}>{eur(r.bonus)}</td><td style={{ textAlign: 'right', color: 'var(--gn)' }}>{eur(r.tax_free)}</td>
            <td style={{ textAlign: 'right', color: 'var(--gn)' }}>{eur(r.sv_free)}</td><td style={{ textAlign: 'right' }}>{eur(r.taxable)}</td>
            <td style={{ textAlign: 'right', color: r.unproven ? 'var(--rd)' : undefined }}>{r.unproven ? eur(r.unproven) : ''}</td>
          </tr>)}</tbody>
        </table></div>
        {!data.rows.length && <div className="mz-empty">这个月没有已入账的班次补贴</div>}
        <p className="mz-muted" style={{ marginTop: 12 }}>节省金额是按上面的比例粗算，实际以税务所的工资核算为准。只算已入账、三方核验通过的自有员工工时。</p>
      </>}
    </div>
  );
}
