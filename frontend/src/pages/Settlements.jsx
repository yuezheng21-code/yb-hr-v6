import { useState, useEffect, useRef } from 'react';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { StatusBadge, fmtE } from '../components/StatusBadge.jsx';
import { useListTools, ListToolbar } from '../components/ListTools.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';

import SettlementCheck, { checkUrl, closeText } from '../components/SettlementCheck.jsx';
import { businessToday } from '../i18n/locale.js';

async function monthRows(tab, period, token) {
  const pageSize = 500;
  const rows = [];
  const seen = new Set();
  for (;;) {
    const page = await api(`/api/v1/settlements/${tab}?period=${period}&skip=${rows.length}&limit=${pageSize}`, { token });
    for (const row of page) {
      if (row.period !== period || seen.has(row.id)) throw new Error('结算记录已变化，请刷新后重试');
      seen.add(row.id);
      rows.push(row);
    }
    if (page.length < pageSize) return rows;
  }
}

const TABS = ['employee', 'supplier', 'project'];
// Who may read which list and the totals (routers/settlements.py). The page asks only for what the role may read:
// the totals were requested for everybody, and their refusal threw away the list that had loaded - 人事, a manager
// and a supplier account saw "还没生成" and an empty table whatever was there (patrol 2026-11-20).
export const TAB_ROLES = { employee: ['admin', 'hr', 'fin'], supplier: ['admin', 'hr', 'fin', 'sup'], project: ['admin', 'fin', 'mgr'] };
export const SUMMARY_ROLES = ['admin', 'fin'];

function SettlementTab({ tab, period, token, user, t, showToast }) {
  const { lang } = useLang();
  const [check, setCheck] = useState(null);
  const [failed, setFailed] = useState(false);
  const revision = useRef(0);
  const canCheck = tab !== 'project' && ['admin','hr','fin'].includes(user.role)
    && !user.bound_warehouse && !user.bound_supplier_id && !user.bound_biz_line && !user.bound_zone;
  const [data, setData] = useState([]);
  const [summary, setSummary] = useState(null);
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [notes, setNotes] = useState([]);   // what the last generate run asks to check (r.notes)
  useEffect(() => { setNotes([]); }, [tab, period]);
  const lt = useListTools(data, tab === 'supplier' ? { supplier: 'supplier_id' } : { warehouse: 'warehouse_code' }, token);
  const COLS = {
    employee: [
      { label: '结算号', value: 'settle_no' }, { label: '员工', value: 'emp_name' }, { label: '工号', value: 'emp_no' }, { label: '职级', value: 'grade' },
      { label: '仓库', value: 'warehouse_code' }, { label: '条数', value: 'timesheet_count', type: 'int', sum: true },
      { label: '工时', value: 'total_hours', type: 'num', sum: true }, { label: '基础工资', value: 'base_pay', type: 'money', sum: true },
      { label: '奖金', value: 'bonus_pay', type: 'money', sum: true }, { label: '扣款', value: 'deduction', type: 'money', sum: true },
      { label: 'Brutto', value: 'gross_pay', type: 'money', sum: true }, { label: '综合成本', value: 'total_cost', type: 'money', sum: true },
      { label: '状态', value: 'status' },
    ],
    supplier: [
      { label: '结算号', value: 'settle_no' }, { label: '供应商', value: 'supplier_name' }, { label: '业务线', value: 'biz_line' },
      { label: '员工数', value: 'employee_count', type: 'int', sum: true }, { label: '工时条数', value: 'timesheet_count', type: 'int', sum: true },
      { label: '总工时', value: 'total_hours', type: 'num', sum: true }, { label: '应付', value: 'total_amount', type: 'money', sum: true },
      { label: '发票号', value: 'invoice_no' }, { label: '发票日期', value: 'invoice_date', type: 'date' }, { label: '状态', value: 'status' },
    ],
    project: [
      { label: '结算号', value: 'settle_no' }, { label: '仓库', value: 'warehouse_code' }, { label: '业务线', value: 'biz_line' },
      { label: '客户收入', value: 'client_revenue', type: 'money', sum: true }, { label: '自有成本', value: 'own_labor_cost', type: 'money', sum: true },
      { label: '供应商成本', value: 'supplier_labor_cost', type: 'money', sum: true }, { label: '总成本', value: 'total_labor_cost', type: 'money', sum: true },
      { label: '毛利', value: 'gross_profit', type: 'money', sum: true }, { label: '毛利率%', value: r => (r.gross_margin * 100).toFixed(1), type: 'pct' },
      { label: '状态', value: 'status' },
    ],
  }[tab];

  const canGenerate = tab === 'project'
    ? ['admin', 'fin'].includes(user?.role)
    : ['admin', 'hr', 'fin'].includes(user?.role);
  const canExport = ['admin', 'hr', 'fin'].includes(user?.role);

  const load = async () => {
    const ticket = ++revision.current;
    setLoading(true);
    setFailed(false);
    setSummary(null);
    setCheck(null);
    setData([]);
    try {
      const [rows, summ, report] = await Promise.all([
        monthRows(tab, period, token),
        SUMMARY_ROLES.includes(user?.role) ? api(`/api/v1/settlements/summary?period=${period}`, { token }).catch(() => null) : null,
        canCheck ? api(checkUrl(period, tab), { token }).catch(() => null) : null,
      ]);
      if (ticket !== revision.current) return;
      setData(rows);
      setSummary(summ);
      setCheck(report);
    } catch (e) {
      if (ticket === revision.current) { setFailed(true); showToast(e.message, 'err'); }
    } finally { if (ticket === revision.current) setLoading(false); }
  };

  useEffect(() => {
    load();
    return () => { revision.current++; };
  }, [tab, period, token, canCheck]);

  const generate = async () => {
    setGenerating(true);
    try {
      const endpoint = tab === 'project'
        ? `/api/v1/settlements/project/generate`
        : `/api/v1/settlements/${tab}/generate`;
      const r = await api(endpoint, { method: 'POST', body: { period, overwrite: true }, token });
      showToast(`已生成 ${r.generated} 条结算记录`);
      // e.g. a confirmed settlement from before settlements per employer that has to be corrected first (R-M9)
      setNotes(r.notes || []);
      (r.notes || []).forEach(n => showToast(n, 'err'));
      load();
    } catch (e) { showToast(e.message, 'err'); }
    finally { setGenerating(false); }
  };

  const downloadXlsx = async () => {
    try {
      const url = `/api/v1/settlements/${tab}/export/xlsx?period=${period}`;
      const res = await fetch(url, { headers: { Authorization: `Bearer ${token}` } });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const blob = await res.blob();
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = `${tab}_settlement_${period}.xlsx`;
      a.click();
    } catch (e) { showToast(e.message, 'err'); }
  };

  const approve = async (id, action) => {
    try {
      await api(`/api/v1/settlements/employee/${id}/${action}`, { method: 'PUT', token });
      load();
      showToast(action === 'confirm' ? '已确认' : '已标记付款');
    } catch (e) { showToast(e.message, 'err'); }
  };

  const sumData = summary?.[tab];
  const count = st => data.filter(r => r.status === st).length;
  const sourceState = !check?.total ? 'todo' : check.affected ? 'cur' : 'done';
  const sourceSub = check?.total ? closeText(lang, 'attention') + ' · ' + check.affected : '';
  const steps = loading || failed ? null : tab === 'employee' ? [
    { label: '工时入账', state: sourceState, sub: sourceSub, help: '在工时记录中核对入账状态和计件量。甲方确认不影响自有员工工资核对。' },
    { label: '生成结算单', sub: data.length ? `${data.length} 份` : '还没生成', state: data.length ? 'done' : 'cur', help: '点「生成结算」：按员工、雇主、仓库、业务线和结算类型分组，含基础工资、奖金、扣款、综合成本（社保 / 休假 / 病假 / 管理费按系统设置）。可以重复生成覆盖草稿。' },
    { label: '确认', sub: count('draft') ? `${count('draft')} 份待确认` : '', n: count('draft'), state: count('draft') ? 'cur' : data.length ? 'done' : 'todo', help: '逐份核对后点「确认」。确认后的数据进「工资月」出工资条。' },
    { label: '付款', sub: count('confirmed') ? `${count('confirmed')} 份已确认待付` : count('paid') ? `${count('paid')} 份已付` : '', state: count('confirmed') ? 'cur' : count('paid') ? 'done' : 'todo', help: '工资发出后点「标记付款」，和工资条、银行记录对得上。' },
  ] : tab === 'supplier' ? [
    { label: '供应商工时入账', state: sourceState, sub: sourceSub, help: '外包工人的工时同样在「工时记录」审批入账（来源 = 供应商）。' },
    { label: '生成结算单', sub: data.length ? `${data.length} 份` : '还没生成', state: data.length ? 'done' : 'cur', help: '点「生成结算」：按供应商和业务线分组，列人数、工时、应付金额。' },
    { label: '对账并通知供应商', sub: count('draft') ? `${count('draft')} 份草稿` : '', n: count('draft'), state: count('draft') ? 'cur' : data.length ? 'done' : 'todo', help: '导出 Excel 发给供应商对账；供应商按结算单金额开发票给我们。' },
    { label: '收到发票登记', sub: count('invoiced') ? `${count('invoiced')} 份已收发票` : '', state: count('invoiced') ? 'done' : count('draft') ? 'todo' : 'todo', help: '收到供应商发票后填发票号和日期（可在「费用与票据」录进项发票）。' },
    { label: '付款', sub: count('paid') ? `${count('paid')} 份已付` : '', state: count('paid') ? 'done' : 'todo', help: '付款后标记已付；供应商结算随 DATEV 导出给税务师。' },
  ] : [
    { label: '装卸柜收入', state: 'todo', help: '项目收入仅汇总通过审批及验收核对的装卸柜记录，未包含其他服务收入。' },
    { label: '生成项目结算', sub: data.length ? `${data.length} 份` : '还没生成', state: data.length ? 'done' : 'cur', help: '点「生成结算」：按仓库和业务线计算，装卸柜收入减自有及供应商人工成本。' },
    { label: '看毛利', sub: data.length ? `${data.filter(r => r.gross_margin < 0.15).length} 个仓库毛利率 < 15 %` : '', state: data.some(r => r.gross_margin < 0.15) ? 'bad' : data.length ? 'done' : 'todo', help: '毛利率低的仓库：核对客户小时价是否过低（政策变更页有建议价）、工时是否超出报价。' },
    { label: '确认', sub: count('draft') ? `${count('draft')} 份待确认` : '', state: count('draft') ? 'cur' : data.length ? 'done' : 'todo', help: '财务确认后作为月报数据。' },
  ];

  return (
    <div>
      {steps && <ProcessGuide title={`${period} ${tab === 'employee' ? '员工' : tab === 'supplier' ? '供应商' : '项目'}结算的流程`} page="结算" path="/settlements" token={token} steps={steps} jamAt={15}
        facts={sumData || {}} />}
      {failed && <button className="mz-btn" type="button" onClick={load}>{closeText(lang, 'failed')} · {closeText(lang, 'refresh')}</button>}
      {canCheck && !loading && !failed && <SettlementCheck
        prior={tab === 'employee' && SUMMARY_ROLES.includes(user.role) && period <= businessToday().slice(0,7)}
        snapshot={check} retry={load} token={token} loading={loading} />}
      {tab === 'project' && <p className="tm">项目收入仅包含符合条件的装卸柜收入。其他服务收入未计入，毛利仅供分项分析。</p>}
      {/* Summary cards */}
      {sumData && (
        <div className="sr" style={{ marginBottom: 12 }}>
          {tab === 'employee' && [
            [sumData.count, t('settle.emp_count'), 'var(--cy)'],
            [`${sumData.total_hours}h`, t('settle.hours'), 'var(--pp)'],
            [fmtE(sumData.total_gross), 'Brutto', 'var(--og)'],
            [fmtE(sumData.total_cost), t('settle.total_cost'), 'var(--rd)'],
          ].map(([val, label, color], i) => (
            <div key={i} className="sc">
              <div className="sl">{label}</div>
              <div className="sv" style={{ color }}>{val}</div>
            </div>
          ))}
          {tab === 'supplier' && [
            [sumData.count, t('settle.supplier_count'), 'var(--cy)'],
            [fmtE(sumData.total_amount), t('settle.total_amount'), 'var(--og)'],
          ].map(([val, label, color], i) => (
            <div key={i} className="sc">
              <div className="sl">{label}</div>
              <div className="sv" style={{ color }}>{val}</div>
            </div>
          ))}
          {tab === 'project' && [
            [sumData.count, t('settle.project_count'), 'var(--cy)'],
            [fmtE(sumData.total_revenue), t('settle.revenue'), 'var(--gn)'],
            [fmtE(sumData.total_profit), t('settle.profit'), 'var(--ac)'],
          ].map(([val, label, color], i) => (
            <div key={i} className="sc">
              <div className="sl">{label}</div>
              <div className="sv" style={{ color }}>{val}</div>
            </div>
          ))}
        </div>
      )}

      {/* Actions */}
      <div className="ab">
        <div className="ml" style={{ display: 'flex', gap: 6 }}>
          {canGenerate && (
            <button className="b bga" onClick={generate} disabled={generating || loading || failed}>
              {generating ? '…' : ''}{t('settle.generate')}
            </button>
          )}
          {canExport && data.length > 0 && (
            <button className="b bgh" onClick={downloadXlsx}>↓ 明细 Excel</button>
          )}
        </div>
      </div>
      {notes.length > 0 && (
        <div className="mz-card" style={{ marginBottom: 12, borderLeft: '3px solid var(--og)' }}>
          <div className="fw6" style={{ marginBottom: 6 }}>这次生成要核对的结算（{notes.length}）</div>
          {notes.map((n, i) => <div key={i} className="mz-hint" style={{ marginBottom: 4 }}>{n}</div>)}
        </div>
      )}

      <ListToolbar lt={lt} title={`${{ employee: '员工结算', supplier: '供应商结算', project: '项目结算' }[tab]} ${period}`} columns={COLS} token={token} subtitle={`结算期间 ${period}`} />
      {loading ? <Loading /> : (
        <div className="tw"><div className="ts"><table>
          {tab === 'employee' && (
            <>
              <thead><tr>
                <th>{t('settle.col_emp')}</th><th>工号</th><th>职级</th>
                <th>{t('settle.col_wh')}</th><th>条数</th>
                <th>工时(h)</th><th>基础工资(€)</th>
                <th>Brutto(€)</th><th>综合成本(€)</th>
                <th>{t('c.status')}</th><th></th>
              </tr></thead>
              <tbody>{lt.rows.map(r => (
                <tr key={r.id}>
                  <td className="fw6">{r.emp_name}</td>
                  <td>{r.emp_no}</td><td>{r.grade}</td>
                  <td>{r.warehouse_code}</td>
                  <td>{r.timesheet_count}</td>
                  <td>{r.total_hours}</td>
                  <td>{fmtE(r.base_pay)}</td>
                  <td className="fw6">{fmtE(r.gross_pay)}</td>
                  <td>{fmtE(r.total_cost)}</td>
                  <td><StatusBadge value={r.status} /></td>
                  <td style={{ display: 'flex', gap: 4 }}>
                    {r.status === 'draft' && ['admin','fin'].includes(user?.role) && (
                      <button className="b bga xs" onClick={() => approve(r.id, 'confirm')}>确认</button>
                    )}
                    {r.status === 'confirmed' && ['admin','fin'].includes(user?.role) && (
                      <button className="b bgg xs" onClick={() => approve(r.id, 'mark-paid')}>标记付款</button>
                    )}
                  </td>
                </tr>
              ))}</tbody>
            </>
          )}
          {tab === 'supplier' && (
            <>
              <thead><tr>
                <th>供应商</th><th>业务线</th><th>员工数</th><th>工时条数</th>
                <th>总工时(h)</th><th>应付(€)</th><th>发票号</th><th>状态</th>
              </tr></thead>
              <tbody>{lt.rows.map(r => (
                <tr key={r.id}>
                  <td className="fw6">{r.supplier_name}</td>
                  <td>{r.biz_line}</td>
                  <td>{r.employee_count}</td>
                  <td>{r.timesheet_count}</td>
                  <td>{r.total_hours}</td>
                  <td className="fw6">{fmtE(r.total_amount)}</td>
                  <td>{r.invoice_no || '—'}</td>
                  <td><StatusBadge value={r.status} /></td>
                </tr>
              ))}</tbody>
            </>
          )}
          {tab === 'project' && (
            <>
              <thead><tr>
                <th>仓库</th><th>业务线</th><th>客户收入(€)</th>
                <th>自有成本(€)</th><th>供应商成本(€)</th>
                <th>总成本(€)</th><th>毛利(€)</th><th>毛利率</th><th>状态</th>
              </tr></thead>
              <tbody>{lt.rows.map(r => (
                <tr key={r.id}>
                  <td className="fw6">{r.warehouse_code}</td>
                  <td>{r.biz_line}</td>
                  <td>{fmtE(r.client_revenue)}</td>
                  <td>{fmtE(r.own_labor_cost)}</td>
                  <td>{fmtE(r.supplier_labor_cost)}</td>
                  <td>{fmtE(r.total_labor_cost)}</td>
                  <td className="fw6" style={{ color: r.gross_profit >= 0 ? 'var(--gn)' : 'var(--rd)' }}>
                    {fmtE(r.gross_profit)}
                  </td>
                  <td>{(r.gross_margin * 100).toFixed(1)}%</td>
                  <td><StatusBadge value={r.status} /></td>
                </tr>
              ))}</tbody>
            </>
          )}
        </table></div></div>
      )}
    </div>
  );
}

export default function Settlements({ token, user }) {
  const visibleTabs = TABS.filter(tb => TAB_ROLES[tb].includes(user?.role));
  const [tab, setTab] = useState(visibleTabs[0] || 'employee');   // a supplier account starts on its own list, a manager on 项目毛利
  const [month, setMonth] = useState(businessToday().slice(0, 7));
  const { t } = useLang();
  const showToast = useToast();

  const tabLabels = {
    employee: t('settle.tab_employee'),
    supplier: t('settle.tab_supplier'),
    project: t('settle.tab_project'),
  };

  return (
    <div>
      <div className="ab">
        <div style={{ display: 'flex', gap: 6 }}>
          {visibleTabs.map(tb => (
            <button key={tb} className={`fb ${tab === tb ? 'on' : ''}`} onClick={() => setTab(tb)}>
              {tabLabels[tb]}
            </button>
          ))}
        </div>
        <div className="ml">
          <input type="month" className="fs" value={month} onChange={e => setMonth(e.target.value)} />
        </div>
      </div>
      {month && visibleTabs.includes(tab) && <SettlementTab
        key={`${user.id}-${user.role}-${tab}-${month}`}
        tab={tab}
        period={month}
        token={token}
        user={user}
        t={t}
        showToast={showToast}
      />}
    </div>
  );
}
