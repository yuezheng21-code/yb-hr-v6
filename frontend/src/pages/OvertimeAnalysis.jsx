import { useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';

const RANGES = [[4, '近 4 周'], [13, '近 13 周'], [26, '近 26 周']];
const isoDay = date => `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
const share = value => `${Math.round((value || 0) * 100)}%`;
const CAUSE_TONE = { design: 'var(--rd, #c0392b)', short_staffed: 'var(--og, #b26a00)', volume: 'var(--og, #b26a00)', none: 'var(--tx3)' };
// what each cause calls for (docs: 到点必须下班、缺口用临时工补)
const GUIDE = [
  ['班次本身排得长', '这个仓库超过四成的人天都在 9 小时以上：不是偶然，是班排长了。把班次改成 8 小时，或固定加一个 4–5 小时的接力班。'],
  ['多数是人手少的日子', '超时的那些天，到岗的人比平时同一个星期几少：缺勤或没排够。要有随叫随到的替岗人员。'],
  ['多数是活多或货来晚的日子', '人到齐了还是超时：活多了或货来晚了。中午就看进度提前叫人，并用这张表跟客户谈截止时间和加急费。'],
];

function Bar({ value, tone }) {
  return <div className="mz-bar" style={{ width: 90, display: 'inline-block', verticalAlign: 'middle', marginInlineEnd: 8 }}><div style={{ width: share(Math.min(1, value || 0)), background: tone }} /></div>;
}

function Counts({ row, compact }) {
  return <>
    <td>{row.person_days}</td><td>{row.over8}</td><td>{row.over9}</td>
    <td style={row.over10 ? { color: 'var(--rd, #c0392b)', fontWeight: 600 } : undefined}>{row.over10}</td>
    <td><Bar value={row.over9_share} tone={row.over9_share >= 0.4 ? 'var(--rd, #c0392b)' : undefined} />{share(row.over9_share)}</td>
    {compact ? null : <td>{row.excess_hours} h</td>}
  </>;
}

const HEAD = <><th>人天</th><th>超过 8 小时</th><th>超过 9 小时</th><th>超过 10 小时</th><th>超过 9 小时的占比</th></>;

/** 超时分析 (owner, 2026-11-18): where long days come from — sites, weekdays, customers, people — before deciding what to
 *  change. Read-only, from the recorded working time (services/overtime_analysis). */
export default function OvertimeAnalysis({ token }) {
  const toast = useToast();
  const [weeks, setWeeks] = useState(13);
  const [data, setData] = useState(null);
  useEffect(() => {
    const to = new Date();
    const from = new Date(to);
    from.setDate(to.getDate() - weeks * 7);
    setData(null);
    api(`/api/v1/timesheets/overtime-analysis?date_from=${isoDay(from)}&date_to=${isoDay(to)}`, { token })
      .then(setData).catch(e => { toast(e.message, 'err'); setData({ total: { person_days: 0 }, by_warehouse: [], by_weekday: [], by_customer: [], by_week: [], people: [] }); });
  }, [weeks, token]); // eslint-disable-line react-hooks/exhaustive-deps

  const total = data?.total;
  return (
    <div className="mz ws">
      <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', marginBottom: 14, flexWrap: 'wrap', gap: 10 }}>
        <div>
          <h2 style={{ margin: 0 }}>超时分析</h2>
          <div className="tm" style={{ marginTop: 6, maxWidth: 760 }}>超时是哪来的：哪些仓库、星期几、哪个客户的活、哪些人。按每人每天的工时记录算（一个人一天在几个仓库的工时加在一起；被驳回的不算）。只看不改。</div>
        </div>
        <div className="ab" style={{ gap: 8 }}>
          {RANGES.map(([n, label]) => <button key={n} className={`mz-btn mz-btn-s${weeks === n ? ' mz-btn-p' : ''}`} onClick={() => setWeeks(n)}>{label}</button>)}
        </div>
      </div>

      {!data ? <Loading /> : !total.person_days ? <div className="mz-empty">这段时间没有工时记录。</div> : <>
        <div className="lb-kpis ws-kpis">
          <div><span>人天</span><b>{total.person_days}</b></div>
          <div><span>超过 8 小时</span><b>{total.over8}</b></div>
          <div className={total.over9 ? 'warn' : ''}><span>超过 9 小时</span><b>{total.over9}</b></div>
          <div className={total.over10 ? 'bad' : ''}><span>超过 10 小时（法定上限）</span><b>{total.over10}</b></div>
          <div><span>超出 8 小时的部分，要补休</span><b>{total.excess_hours} h</b></div>
        </div>

        <div className="ws-grid">
          <section className="mz-card ws-card" style={{ gridColumn: '1 / -1' }}>
            <h3>各仓库</h3>
            <div style={{ overflowX: 'auto' }}><table className="ws-t">
              <thead><tr><th>仓库</th>{HEAD}<th>超出 8 小时的部分</th><th>主要原因（粗略判断）</th></tr></thead>
              <tbody>{data.by_warehouse.map(row => (
                <tr key={row.warehouse_code}>
                  <td><b><bdi>{row.warehouse_code}</bdi></b></td><Counts row={row} />
                  <td><span className="mz-tag" style={{ color: CAUSE_TONE[row.cause] }}>{row.cause_label}</span>
                    {row.days_long > 0 && <span className="mz-muted" style={{ marginInlineStart: 8 }}>{`超时 ${row.days_long} 天：人少 ${row.days_short_staffed} 天，人齐 ${row.days_full_staffed} 天`}</span>}</td>
                </tr>
              ))}</tbody>
            </table></div>
          </section>

          <section className="mz-card ws-card">
            <h3>星期几</h3>
            <table className="ws-t"><thead><tr><th>星期</th>{HEAD}</tr></thead>
              <tbody>{data.by_weekday.map(row => <tr key={row.weekday}><td>{row.label}</td><Counts row={row} compact /></tr>)}</tbody></table>
          </section>

          <section className="mz-card ws-card">
            <h3>哪个客户的活</h3>
            <table className="ws-t"><thead><tr><th>客户</th>{HEAD}</tr></thead>
              <tbody>{data.by_customer.map(row => <tr key={row.customer}><td>{row.customer === '未归属客户' ? '未归属客户' : <bdi>{row.customer}</bdi>}</td><Counts row={row} compact /></tr>)}</tbody></table>
            <div className="vz-note" style={{ marginTop: 8 }}>按工时记录上的工作包算；没有工作包的，仓库只服务一个客户时算给这个客户。</div>
          </section>

          <section className="mz-card ws-card">
            <h3>每周</h3>
            <table className="ws-t"><thead><tr><th>周</th>{HEAD}</tr></thead>
              <tbody>{data.by_week.map(row => <tr key={row.week}><td><bdi>{row.week}</bdi></td><Counts row={row} compact /></tr>)}</tbody></table>
          </section>

          <section className="mz-card ws-card">
            <h3>原因和对应的做法</h3>
            {GUIDE.map(([title, text]) => <div key={title} style={{ marginBottom: 10 }}><b>{title}</b><div className="mz-muted" style={{ marginTop: 2, whiteSpace: 'normal' }}>{text}</div></div>)}
            <div className="vz-note">原因是按数据粗略判断的，只作参考：超时那天到岗人数低于这个仓库同一个星期几平时人数的 85%，算「人少」。</div>
          </section>

          <section className="mz-card ws-card" style={{ gridColumn: '1 / -1' }}>
            <h3>超过 9 小时最多的人</h3>
            {data.people.length === 0 ? <div className="mz-muted">没有人超过 9 小时。</div> : (
              <div style={{ overflowX: 'auto' }}><table className="ws-t">
                <thead><tr><th>姓名</th><th>工号</th><th>仓库</th><th>上班天数</th><th>超过 9 小时的天数</th><th>超过 10 小时的天数</th><th>最长的一天</th><th>平均每周工时</th></tr></thead>
                <tbody>{data.people.map(p => (
                  <tr key={p.employee_id}>
                    <td><b><bdi>{p.name}</bdi></b>{p.source_type === 'supplier' && <span className="mz-tag" style={{ marginInlineStart: 6 }}>供应商</span>}</td>
                    <td><bdi>{p.emp_no}</bdi></td><td><bdi>{p.warehouse_code}</bdi></td><td>{p.days}</td><td>{p.over9}</td>
                    <td style={p.over10 ? { color: 'var(--rd, #c0392b)', fontWeight: 600 } : undefined}>{p.over10}</td>
                    <td>{p.longest} h</td>
                    <td style={p.week_hours > 48 ? { color: 'var(--rd, #c0392b)', fontWeight: 600 } : undefined}>{p.week_hours} h</td>
                  </tr>
                ))}</tbody>
              </table></div>
            )}
            {data.people_more > 0 && <div className="vz-note" style={{ marginTop: 8 }}>{`还有 ${data.people_more} 人超过 9 小时，没有列出。`}</div>}
            <div className="vz-note" style={{ marginTop: 8 }}>平均每周工时按这个人在这段时间里第一天到最后一天上班之间算；法律要求 6 个月平均不超过每周 48 小时（§ 3 ArbZG）。</div>
          </section>
        </div>
      </>}
    </div>
  );
}
