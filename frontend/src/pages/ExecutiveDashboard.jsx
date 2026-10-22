import { useCallback, useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { Loading } from '../components/Spinner.jsx';
import { useToast } from '../context/ToastContext.jsx';

const BASE = '/api/v1';
const categoryLabel = { news: '业界新闻', trend: '发展趋势', regulation: '法规动态' };
const canManage = role => ['admin', 'ceo', 'chair'].includes(role);

function Metric({ label, value, detail }) {
  return <div className="mz-card" style={{ padding: 15 }}>
    <div className="tm">{label}</div><div className="pt" style={{ fontSize: 25, marginTop: 5 }}>{value}</div>
    {detail && <div className="tm" style={{ marginTop: 5 }}>{detail}</div>}
  </div>;
}

export default function ExecutiveDashboard({ token, user }) {
  const [stats, setStats] = useState(null);
  const [charts, setCharts] = useState(null);
  const [operations, setOperations] = useState(null);
  const [margin, setMargin] = useState(null);
  const [briefings, setBriefings] = useState([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [title, setTitle] = useState('');
  const [category, setCategory] = useState('trend');
  const [sourceUrl, setSourceUrl] = useState('');
  const [publishedOn, setPublishedOn] = useState('');
  const [summary, setSummary] = useState('');
  const [impact, setImpact] = useState('');
  const toast = useToast();

  const load = useCallback(async () => {
    setLoading(true);
    const today = new Date().toISOString().slice(0, 10);
    const monthStart = today.slice(0, 8) + '01';
    const [s, c, m, b, o] = await Promise.all([
      api(BASE + '/dashboard/stats', { token }).catch(() => null),
      api(BASE + '/dashboard/charts', { token }).catch(() => null),
      ['admin', 'fin', 'ceo', 'chair'].includes(user?.role)
        ? api(BASE + '/dashboard/margin-analysis?months=6', { token }).catch(() => null)
        : Promise.resolve(null),
      api(BASE + '/executive/briefings', { token }).catch(() => []),
      api(BASE + '/ops/performance?date_from=' + monthStart + '&date_to=' + today + '&group_by=warehouse&confirmed_only=true', { token }).catch(() => null),
    ]);
    setStats(s); setCharts(c); setMargin(m); setBriefings(Array.isArray(b) ? b : []); setOperations(o);
    setLoading(false);
  }, [token, user?.role]);

  useEffect(() => { load(); const timer = window.setInterval(load, 60000); return () => window.clearInterval(timer); }, [load]);

  const submit = async event => {
    event.preventDefault();
    setSaving(true);
    try {
      await api(BASE + '/executive/briefings', { method: 'POST', token, body: {
        title, category, source_url: sourceUrl, published_on: publishedOn || null,
        summary, business_impact: impact || null,
      }});
      setTitle(''); setSourceUrl(''); setPublishedOn(''); setSummary(''); setImpact('');
      toast('已加入董事会简报', 'ok');
      await load();
    } catch (error) { toast(error.message, 'err'); }
    finally { setSaving(false); }
  };

  const archive = async id => {
    try {
      await api(BASE + '/executive/briefings/' + id + '/archive', { method: 'POST', token });
      await load();
    } catch (error) { toast(error.message, 'err'); }
  };

  if (loading && !stats) return <Loading />;
  const warehouses = charts?.warehouse_distribution || [];
  const businesses = charts?.biz_line_distribution || [];
  const lastMargin = margin?.by_period?.at?.(-1);

  return <div className="mz">
    <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', marginBottom: 14, flexWrap: 'wrap' }}>
      <div><h2 style={{ margin: 0 }}>集团经营看板</h2>
        <div className="tm" style={{ marginTop: 6 }}>董事长 / CEO 查看集团规模、财务表现和仓库运营；运营总监查看运营口径。</div></div>
      <button className="mz-btn mz-btn-s" onClick={load}>刷新</button>
    </div>

    {!stats && <div className="mz-card" style={{ padding: 14 }}>当前账号没有集团经营指标访问权限。</div>}
    {stats && <div className="mz-grid" style={{ gridTemplateColumns: 'repeat(auto-fit,minmax(170px,1fr))', marginBottom: 14 }}>
      <Metric label="在册在岗员工" value={stats.active_employees ?? '—'} detail="当前有效员工" />
      <Metric label="合作供应商" value={stats.total_suppliers ?? '—'} detail="当前看板可见范围" />
      <Metric label="运营仓库" value={stats.total_warehouses ?? '—'} detail="按账号范围统计" />
      <Metric label="本月已批准工时" value={Number(stats.current_month_hours || 0).toLocaleString() + ' h'} detail={stats.month_over_month_change_pct == null ? '当月累计' : '较上月同期 ' + (stats.month_over_month_change_pct > 0 ? '+' : '') + stats.month_over_month_change_pct + '%'} />
      <Metric label="待处理工时单" value={stats.pending_timesheets ?? '—'} detail="工时审批队列" />
      {lastMargin && <Metric label="本期经营利润" value={'€' + Number(lastMargin.profit || 0).toLocaleString()} detail={'利润率 ' + lastMargin.margin + '%'} />}
    </div>}

    <div className="mz-grid" style={{ gridTemplateColumns: 'repeat(auto-fit,minmax(320px,1fr))', marginBottom: 14 }}>
      <section className="mz-card" style={{ padding: 15, gridColumn: '1 / -1' }}>
        <h3 style={{ marginTop: 0 }}>各仓运营实况 · 本月</h3>
        {(() => {
          const opRows = operations?.rows || [];
          const opByWarehouse = new Map(opRows.map(row => [String(row.key), row]));
          const labels = new Set([...warehouses.map(row => String(row.label)), ...opRows.map(row => String(row.key))]);
          const tableRows = [...labels].map(code => ({
            code, approvedHours: warehouses.find(row => String(row.label) === code)?.value ?? null,
            op: opByWarehouse.get(code),
          })).sort((a,b) => (Number(b.op?.qty || 0) - Number(a.op?.qty || 0)));
          return tableRows.length ? <div style={{ overflowX: 'auto' }}><table><thead><tr><th>仓库</th><th>已批准工时</th><th>确认作业量</th><th>作业工时</th><th>UPH</th><th>人效</th><th>质量分</th><th>差错率</th></tr></thead>
            <tbody>{tableRows.map(row => <tr key={row.code}><td><strong>{row.code}</strong></td><td>{row.approvedHours == null ? '—' : Number(row.approvedHours).toLocaleString() + ' h'}</td>
              <td>{row.op ? Number(row.op.qty).toLocaleString() : '—'}</td><td>{row.op ? Number(row.op.total_hours).toLocaleString() + ' h' : '—'}</td>
              <td>{row.op?.uph ?? '—'}</td><td>{row.op?.efficiency == null ? '—' : row.op.efficiency + '%'}</td><td>{row.op?.quality_score ?? '—'}</td><td>{row.op?.error_rate == null ? '—' : row.op.error_rate + '%'}</td></tr>)}</tbody>
          </table></div> : <div className="tm">本月暂无已批准工时或已确认作业记录。</div>;
        })()}
      </section>
      <section className="mz-card" style={{ padding: 15 }}>
        <h3 style={{ marginTop: 0 }}>业务线人效时数</h3>
        {businesses.length ? <div style={{ display: 'grid', gap: 9 }}>
          {businesses.map(row => <div key={row.label} className="ab" style={{ justifyContent: 'space-between', borderBottom: '1px solid var(--bd)', paddingBottom: 7 }}>
            <strong>{row.label || '未分类'}</strong><span>{Number(row.value).toLocaleString()}h</span>
          </div>)}
        </div> : <div className="tm">暂无分类工时。</div>}
      </section>
    </div>

    <section className="mz-card" style={{ padding: 15, marginBottom: 14 }}>
      <h3 style={{ marginTop: 0 }}>财务趋势</h3>
      {margin?.by_period?.length ? <div style={{ overflowX: 'auto' }}><table><thead><tr><th>月份</th><th>利润</th><th>利润率</th><th>收入 / 成本数据</th></tr></thead>
        <tbody>{margin.by_period.map(row => <tr key={row.period}><td>{row.period}</td><td>€{Number(row.profit).toLocaleString()}</td><td>{row.margin}%</td><td>{row.has_data ? '已核算' : '数据待补'}</td></tr>)}</tbody></table></div>
        : <div className="tm">{['admin', 'fin', 'ceo', 'chair'].includes(user?.role) ? '暂无可汇总的结算数据。' : '财务汇总仅对董事会授权角色开放。'}</div>}
    </section>

    <section className="mz-card" style={{ padding: 15, marginBottom: 14 }}>
      <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center' }}><h3 style={{ margin: 0 }}>业界新闻与发展趋势</h3><span className="tm">由管理层维护摘要与来源，便于董事会复核</span></div>
      {canManage(user?.role) && <form onSubmit={submit} style={{ display: 'grid', gap: 8, margin: '12px 0', padding: 12, border: '1px solid var(--bd)', borderRadius: 12 }}>
        <div className="ab" style={{ flexWrap: 'wrap' }}>
          <select value={category} onChange={e => setCategory(e.target.value)}><option value="news">业界新闻</option><option value="trend">发展趋势</option><option value="regulation">法规动态</option></select>
          <input type="date" value={publishedOn} onChange={e => setPublishedOn(e.target.value)} />
          <input placeholder="来源链接（https://…）" type="url" value={sourceUrl} onChange={e => setSourceUrl(e.target.value)} required style={{ flex: 1, minWidth: 240 }} />
        </div>
        <input placeholder="标题" value={title} onChange={e => setTitle(e.target.value)} maxLength={180} minLength={3} required />
        <textarea placeholder="新闻摘要 / 趋势描述" value={summary} onChange={e => setSummary(e.target.value)} minLength={10} maxLength={10000} required style={{ minHeight: 72 }} />
        <textarea placeholder="对业务、成本、合规或人员计划的影响" value={impact} onChange={e => setImpact(e.target.value)} maxLength={3000} style={{ minHeight: 54 }} />
        <button className="mz-btn mz-btn-primary mz-btn-s" disabled={saving}>{saving ? '保存中…' : '加入简报'}</button>
      </form>}
      <div style={{ display: 'grid', gap: 10, marginTop: 12 }}>
        {briefings.map(row => <article key={row.id} style={{ borderTop: '1px solid var(--bd)', padding: '12px 0' }}>
          <div className="ab" style={{ justifyContent: 'space-between', flexWrap: 'wrap' }}><div><span className="mz-badge">{categoryLabel[row.category] || row.category}</span> <strong style={{ marginLeft: 6 }}>{row.title}</strong></div><span className="tm">{row.published_on || row.created_at?.slice(0,10)}</span></div>
          <p style={{ whiteSpace: 'pre-wrap' }}>{row.summary}</p>
          {row.business_impact && <div style={{ padding: 10, background: 'var(--bg2)', borderRadius: 8 }}><strong>经营影响：</strong>{row.business_impact}</div>}
          <div className="ab" style={{ marginTop: 8, justifyContent: 'space-between' }}><a href={row.source_url} target="_blank" rel="noopener noreferrer">查看来源 ↗</a><span className="tm">{row.created_by}</span>{canManage(user?.role) && <button type="button" className="mz-btn mz-btn-s" onClick={() => archive(row.id)}>归档</button>}</div>
        </article>)}
        {!briefings.length && <div className="tm">尚无简报。董事会或管理员可录入带来源链接的动态和趋势。</div>}
      </div>
    </section>
  </div>;
}
