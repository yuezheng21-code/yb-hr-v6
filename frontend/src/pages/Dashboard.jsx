import { useCallback, useState } from 'react';
import { Navigate } from 'react-router-dom';
import { usePolling } from '../context/PageTabContext.jsx';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { formatMoney, formatNumber } from '../i18n/locale.js';
import { Loading } from '../components/Spinner.jsx';
import { StatCard, Chart } from '../components/common/index.js';

const MARGIN_ANALYSIS_MONTHS = 3;
const TIER_COLORS = { bronze: '#b4783c', silver: '#9a9aa6', gold: 'var(--og)', platinum: 'var(--ac)' };
const TIER_LABELS = { bronze: '铜级', silver: '银级', gold: '金级', platinum: '白金级' };

export default function Dashboard({ token, user }) {
  const [stats, setStats] = useState(null);
  const [charts, setCharts] = useState(null);
  const [margin, setMargin] = useState(null);
  const [referralSummary, setReferralSummary] = useState(null);
  const [commissionSummary, setCommissionSummary] = useState(null);
  const [dispatchSummary, setDispatchSummary] = useState(null);
  const [loading, setLoading] = useState(true);
  const [refused, setRefused] = useState(false);

  const refresh = useCallback(() => {
    const role = user?.role;
    const canFinance = ['admin', 'fin', 'ceo', 'chair'].includes(role);
    const canReferral = ['admin', 'hr', 'fin'].includes(role);
    const canCommission = ['admin', 'fin'].includes(role);
    const canDispatch = ['admin', 'hr', 'fin'].includes(role);
    const load = () => Promise.all([
      api('/api/v1/dashboard/stats', { token }).catch(e => { if (e?.status === 403) setRefused(true); return null; }),
      api('/api/v1/dashboard/charts', { token }).catch(() => null),
      canFinance ? api('/api/v1/dashboard/margin-analysis?months=' + MARGIN_ANALYSIS_MONTHS, { token }).catch(() => null) : Promise.resolve(null),
      canReferral ? api('/api/v1/dashboard/referral-summary', { token }).catch(() => null) : Promise.resolve(null),
      canCommission ? api('/api/v1/dashboard/commission-summary', { token }).catch(() => null) : Promise.resolve(null),
      canDispatch ? api('/api/v1/dashboard/dispatch-summary', { token }).catch(() => null) : Promise.resolve(null),
    ]).then(([s, c, m, r, com, dis]) => {
      setStats(s); setCharts(c); setMargin(m); setReferralSummary(r);
      setCommissionSummary(com); setDispatchSummary(dis);
    }).finally(() => setLoading(false));
    return load();
  }, [token, user?.role]);
  usePolling(refresh, 60000);

  if (loading) return <Loading />;
  // '/' is where the logo and every unknown address lead. A role without this board gets its start page instead of
  // an empty one; a board that did not load says so instead of showing nothing (patrol 2026-11-20: 行政 saw a blank page).
  if (refused) return <Navigate to="/apps" replace />;
  if (!stats && !charts) return <NotLoaded onRetry={() => { setLoading(true); refresh(); }} />;
  return <DashboardView {...{ stats, charts, margin, referralSummary, commissionSummary, dispatchSummary, user }} />;
}

function NotLoaded({ onRetry }) {
  const { ui } = useLang();
  return (
    <div className="loading" role="alert" style={{ flexDirection: 'column', textAlign: 'center' }}>
      <b style={{ color: 'var(--tx)' }}>{ui('这个页面没有加载出来')}</b>
      <span>{ui('可能是网络断了，或者服务器暂时出错。刷新后再试。')}</span>
      <button type="button" className="mz-btn" onClick={onRetry}>{ui('重试')}</button>
    </div>
  );
}

export function DashboardView({ stats, charts, margin, referralSummary, commissionSummary, dispatchSummary, user }) {
  const { t, ui, lang } = useLang();
  const whMax = Math.max(1, ...(charts?.warehouse_distribution || []).map(w => w.value));
  const count = value => formatNumber(value ?? 0, lang);
  const hours = value => `${formatNumber(value ?? 0, lang, { maximumFractionDigits: 1 })}h`;
  const rate = value => `${formatNumber(value ?? 0, lang, { maximumFractionDigits: 1 })}%`;
  const change = stats?.month_over_month_change_pct;
  const changeText = change == null ? ui('当月已批准工时') : ui('与上月相比 {change}', {
    change: `${formatNumber(change, lang, { maximumFractionDigits: 1, signDisplay: 'exceptZero' })}%`,
  });

  return (
    <div className="mz">
      {stats && (
        <div className="mz-grid" style={{ gridTemplateColumns: 'repeat(auto-fill, minmax(180px, 1fr))' }}>
          <StatCard label={t('dash.employees')} value={count(stats.active_employees)} />
          <StatCard label={t('dash.pending_ts')} value={count(stats.pending_timesheets)} color={stats.pending_timesheets ? 'var(--og)' : undefined} />
          <StatCard label={t('dash.total_hours')} value={hours(stats.current_month_hours)} sub={changeText} />
          <StatCard label={t('nav.suppliers')} value={count(stats.total_suppliers)} />
          <StatCard label={t('nav.warehouse_rates')} value={count(stats.total_warehouses)} />
        </div>
      )}

      {charts && (
        <div className="mz-grid mz-g2">
          <Card title={ui('近 6 月已批准工时趋势')}><Chart data={charts.monthly_hours} labelKey="label" valueKey="value" height={120} /></Card>
          {['admin', 'fin', 'ceo', 'chair'].includes(user?.role) && <Card title={ui('近 6 月工时金额趋势')}><Chart data={charts.monthly_amount} labelKey="label" valueKey="value" height={120} /></Card>}
        </div>
      )}

      <div className="mz-grid mz-g2">
        {charts?.warehouse_distribution?.length > 0 && (
          <Card title={ui('本月仓库工时分布')}>
            {charts.warehouse_distribution.map((wh, i) => (
              <div key={i} style={{ marginBottom: 12 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12, marginBottom: 6 }}>
                  <span dir="auto">{wh.label}</span><span className="mz-muted mz-num"><bdi>{hours(wh.value)}</bdi></span>
                </div>
                <div className="mz-bar"><div style={{ width: `${wh.value / whMax * 100}%` }} /></div>
              </div>
            ))}
          </Card>
        )}

        {['admin', 'fin'].includes(user?.role) && (margin?.has_data ? (
          <Card title={ui('毛利分析（近 {count} 月）', { count: count(MARGIN_ANALYSIS_MONTHS) })}>
            {margin.by_period.map((p, i) => (
              <div key={i} className="mz-row" style={{ fontSize: 12 }}>
                <span className="mz-muted" style={{ width: 80 }}><bdi>{p.period}</bdi></span>
                <span className="mz-grow mz-num"><bdi>{formatMoney(p.revenue, lang)}</bdi></span>
                <span className="mz-num" style={{ color: p.profit >= 0 ? 'var(--gn)' : 'var(--rd)' }}>
                  <bdi>{formatMoney(p.profit, lang)} · {rate(p.margin)}</bdi>
                </span>
              </div>
            ))}
          </Card>
        ) : (
          <Card title={ui('毛利分析')}>
            <div className="mz-empty">{ui('暂无已结算数据。完成月度结算后这里会显示收入、利润与毛利率。')}</div>
          </Card>
        ))}
      </div>

      {charts?.biz_line_distribution?.length > 0 && (
        <Card title={ui('业务线分布（当月）')}>
          <div className="mz-stats">
            {charts.biz_line_distribution.map((b, i) => (
              <div key={i} className="mz-stat"><div className="mz-stat-v"><bdi>{hours(b.value)}</bdi></div><div className="mz-stat-l" dir="auto">{b.label}</div></div>
            ))}
          </div>
        </Card>
      )}

      {(referralSummary || commissionSummary) && (
        <div className="mz-grid mz-g2">
          {referralSummary && (
            <Card title={ui('员工推荐奖励')}>
              <div className="mz-stats" style={{ marginBottom: 16 }}>
                {[[ui('总推荐'), referralSummary.total], [ui('进行中'), referralSummary.active], [ui('已完成'), referralSummary.completed], [ui('本月新增'), referralSummary.this_month]]
                  .map(([label, value]) => <div key={label} className="mz-stat"><div className="mz-stat-v"><bdi>{count(value)}</bdi></div><div className="mz-stat-l">{label}</div></div>)}
              </div>
              <PaidPending paid={referralSummary.total_paid} pending={referralSummary.total_pending} />
            </Card>
          )}
          {commissionSummary && (
            <Card title={ui('合作伙伴返佣')}>
              <div className="mz-stats" style={{ marginBottom: 16 }}>
                {[[ui('总协议'), commissionSummary.total], [ui('生效中'), commissionSummary.active]]
                  .map(([label, value]) => <div key={label} className="mz-stat"><div className="mz-stat-v"><bdi>{count(value)}</bdi></div><div className="mz-stat-l">{label}</div></div>)}
              </div>
              <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', marginBottom: 14 }}>
                {Object.entries(commissionSummary.tier_breakdown || {}).filter(([, value]) => value > 0).map(([tier, value]) => (
                  <span key={tier} className="mz-tag"><span className="mz-dot" style={{ background: TIER_COLORS[tier] || 'var(--tx3)' }} />
                    {ui(TIER_LABELS[tier] || tier)} × <bdi>{count(value)}</bdi></span>
                ))}
              </div>
              <PaidPending paid={commissionSummary.total_paid} pending={commissionSummary.total_pending} />
            </Card>
          )}
        </div>
      )}

      {dispatchSummary && (
        <Card title={ui('用工需求与人才储备')}>
          <div className="mz-grid mz-g2">
            <div>
              <div className="mz-muted" style={{ marginBottom: 10 }}>{ui('需求状态')}</div>
              <div className="mz-stats" style={{ marginBottom: 12 }}>
                {[['open', '招募中'], ['recruiting', '招聘中'], ['filled', '已满员'], ['closed', '已关闭']].map(([key, label]) => (
                  <div key={key} className="mz-stat"><div className="mz-stat-v"><bdi>{count(dispatchSummary.demand_by_status?.[key])}</bdi></div><div className="mz-stat-l">{ui(label)}</div></div>
                ))}
              </div>
              <div className="mz-muted" style={{ display: 'flex', gap: 16, flexWrap: 'wrap' }}>
                <span>{ui('需求人数')} <bdi><b style={{ color: 'var(--tx)' }}>{count(dispatchSummary.open_headcount)}</b></bdi></span>
                <span>{ui('已匹配')} <bdi><b style={{ color: 'var(--tx)' }}>{count(dispatchSummary.matched_count)}</b></bdi></span>
                <span>{ui('填满率')} <bdi><b style={{ color: dispatchSummary.fill_rate >= 80 ? 'var(--gn)' : 'var(--og)' }}>{rate(dispatchSummary.fill_rate)}</b></bdi></span>
              </div>
            </div>
            <div>
              <div className="mz-muted" style={{ marginBottom: 10 }}>{ui('人才储备（共 {count} 人）', { count: count(dispatchSummary.talent_total) })}</div>
              <div className="mz-stats">
                {[['available', '待联系'], ['contacted', '已联系'], ['interviewing', '面试中'], ['hired', '已录用']].map(([key, label]) => (
                  <div key={key} className="mz-stat"><div className="mz-stat-v"><bdi>{count(dispatchSummary.talent_by_status?.[key])}</bdi></div><div className="mz-stat-l">{ui(label)}</div></div>
                ))}
              </div>
            </div>
          </div>
        </Card>
      )}
    </div>
  );
}

function Card({ title, children }) {
  return <div className="mz-card"><div className="mz-card-h"><div className="mz-card-t">{title}</div></div>{children}</div>;
}

function PaidPending({ paid, pending }) {
  const { ui, lang } = useLang();
  return (
    <div className="mz-muted" style={{ display: 'flex', justifyContent: 'space-between' }}>
      <span>{ui('已付')} <bdi><b className="mz-num" style={{ color: 'var(--tx)' }}>{formatMoney(paid, lang)}</b></bdi></span>
      <span>{ui('待付')} <bdi><b className="mz-num" style={{ color: 'var(--og)' }}>{formatMoney(pending, lang)}</b></bdi></span>
    </div>
  );
}
