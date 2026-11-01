import { useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';
import { useNavigate } from 'react-router-dom';

const A = '/api/v1/wage-policy';
const eur = v => (v == null ? '—' : `€${Number(v).toLocaleString('de-DE', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);
const de = d => (d ? new Date(d).toLocaleDateString('de-DE') : '—');
const STATUS = { pending: '待审批', requested: '待审批', approved: '已批准', scheduled: '已批准·到期自动执行', executed: '已执行' };

/** 政策变更：最低工资 / 集体合同工资底线上调前，看影响、一键准备调薪审批和书面通知。 */
export default function WagePolicy({ token, user }) {
  const toast = useToast();
  const [meta, setMeta] = useState(null);
  const [sel, setSel] = useState(null);
  const [data, setData] = useState(null);
  const [busy, setBusy] = useState(false);
  const canWrite = ['admin', 'hr'].includes(user?.role);

  useEffect(() => {
    api(`${A}/changes`, { token }).then(m => { setMeta(m); setSel(m.changes[0]?.effective_from || null); }).catch(e => toast(e.message, 'err'));
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const load = () => { if (sel) { setData(null); api(`${A}/impact/${sel}`, { token }).then(setData).catch(e => toast(e.message, 'err')); } };
  useEffect(load, [sel]); // eslint-disable-line react-hooks/exhaustive-deps

  const prepare = async () => {
    if (!window.confirm('为所有受影响的员工创建调薪审批（需要另一位同事批准，生效日自动执行），并在人事档案里生成书面通知 / 补充协议？已经准备过的不会重复。')) return;
    setBusy(true);
    try {
      const r = await api(`${A}/impact/${sel}/prepare`, { method: 'POST', token, body: {} });
      toast(`已创建调薪审批 ${r.approvals} 个，生成通知 ${r.documents} 份${r.skipped.length ? `；${r.skipped.length} 人缺资料未生成` : ''}`, 'ok');
      r.skipped.forEach(x => toast(`${x.name} 缺：${x.missing.join('、')}`, 'err'));
      load();
    } catch (e) { toast(e.message, 'err'); } finally { setBusy(false); }
  };

  const navigate = useNavigate();
  if (!meta) return <Loading />;
  const change = meta.changes.find(c => c.effective_from === sel);
  const pendingApprovals = data ? data.hourly.filter(h => h.approval_id && ['pending', 'requested'].includes(h.approval_status)).length : 0;
  const steps = [
    { label: '登记新规', sub: meta.changes.length ? `${meta.changes.length} 条未来上调` : '还没登记', state: meta.changes.length ? 'done' : 'cur',
      help: '新最低工资或集体合同工资公布后，在「人事管理 › 最低工资规则」加一条（范围 DE_GENERAL；派遣用 AÜG 范围）。之后这里自动出现并开始倒计时提醒。', onClick: () => navigate('/hr-management') },
    { label: '看影响', sub: change ? `${de(change.effective_from)} 生效` : '', state: !meta.changes.length ? 'todo' : data ? 'done' : 'cur', help: '点上面的生效日期：谁的时薪 / 月薪低于新底线、Minijob 会不会超限、客户小时价够不够利润。' },
    { label: '准备审批和通知', sub: data ? (data.open.approvals || data.open.documents ? `还差审批 ${data.open.approvals} · 通知 ${data.open.documents}` : '已准备') : '', state: !data ? 'todo' : data.open.approvals || data.open.documents ? 'cur' : 'done',
      help: '点「一键准备调薪审批和书面通知」：每个受影响的员工生成一条调薪审批和一份书面通知 / 补充协议（人事档案 › 文件）。' },
    { label: '同事审批', sub: pendingApprovals ? `${pendingApprovals} 条待批` : '', state: !data ? 'todo' : pendingApprovals ? 'cur' : data.open.approvals ? 'todo' : 'done', help: '另一位同事在「人事档案 › 审批」批准（四眼原则）。批准后到生效日系统自动改时薪、合同和薪酬记录。' },
    { label: '调客户价格', sub: data?.open.prices ? `${data.open.prices} 个仓库利润不够` : '', state: !data ? 'todo' : data.open.prices ? 'bad' : 'done', help: '利润率低于目标的仓库：按合同调价条款提前书面通知客户（行政流转 › 涨价通知），用表里的建议小时价。' },
    { label: 'Minijob 与设置', sub: data ? `${data.open.minijob} 人 Minijob 超限 · ${data.open.settings} 项设置` : '', state: !data ? 'todo' : data.open.minijob || data.open.settings ? 'cur' : 'done', help: 'Minijob 会超上限的：减少合同工时或转 Midijob；系统设置里报价用的 P1 时薪要改到不低于新最低工资。' },
    { label: '生效日自动执行', sub: change ? `还有 ${change.days_left} 天` : '', state: change && change.days_left <= 0 ? 'done' : 'todo', help: '生效日系统自动执行已批准的调薪，工资月照常出工资。这里只剩复核。' },
  ];
  return (
    <div className="mz">
      <ProcessGuide title="政策变更（最低工资 / 集体合同上调）" page="政策变更" path="/wage-policy" token={token} steps={steps}
        facts={{ 现在最低时薪: meta.current_floor, Minijob上限: meta.current_minijob_limit, ...(data ? { 新最低时薪: data.new_floor, 派遣底线: data.aueg_new_floor, 成本系数: data.cost_factor, 每小时成本: data.cost_per_hour } : {}) }}
        warnings={data ? [data.open.approvals ? `还差 ${data.open.approvals} 条调薪审批` : '', data.open.documents ? `还差 ${data.open.documents} 份书面通知` : '', data.open.minijob ? `${data.open.minijob} 人 Minijob 会超过新上限` : '', data.open.prices ? `${data.open.prices} 个仓库小时价利润率低于目标` : ''].filter(Boolean) : []} />
      <div className="mz-head">
        <div><div className="mz-title">政策变更</div>
          <div className="mz-sub">最低工资或集体合同工资上调前：谁受影响、要签什么、客户价格够不够——一键准备，生效日自动执行</div></div>
      </div>
      <div className="mz-card">
        <div className="mz-stats">
          <div className="mz-stat"><div className="mz-stat-v">{eur(meta.current_floor)}</div><div className="mz-stat-l">现在适用的最低时薪</div></div>
          <div className="mz-stat"><div className="mz-stat-v">{eur(meta.current_minijob_limit)}</div><div className="mz-stat-l">现在的 Minijob 上限</div></div>
          <div className="mz-stat"><div className="mz-stat-v">{meta.changes.length}</div><div className="mz-stat-l">已登记的未来上调</div></div>
        </div>
        <p className="mz-muted" style={{ margin: '12px 0 0', lineHeight: 1.7 }}>
          新政策出来后，只要在「人事管理 › 最低工资规则」登记一条（范围 DE_GENERAL；集体合同工资用自己的范围，并在系统设置 minimum_wage_scopes 里启用），
          这里就会出现，并在生效前 90 / 60 / 30 / 14 / 7 / 1 天给人事、财务和管理员发提醒。
        </p>
        {!!meta.changes.length && <div className="cb-actions" style={{ marginTop: 12 }}>
          {meta.changes.map(c => (
            <button key={c.effective_from} className={`mz-btn${sel === c.effective_from ? ' mz-btn-p' : ''}`} onClick={() => setSel(c.effective_from)}>
              {de(c.effective_from)}：{c.general_change ? `最低工资 ${eur(c.old_floor)} → ${eur(c.new_floor)}` : ''}{c.general_change && c.aueg_change ? '；' : ''}{c.aueg_change ? `派遣 ${eur(c.aueg_old_floor)} → ${eur(c.aueg_new_floor)}` : ''}（还有 {c.days_left} 天）
            </button>
          ))}
        </div>}
      </div>
      {!meta.changes.length && <div className="mz-empty">没有已登记的未来上调</div>}
      {sel && (!data ? <Loading /> : <>
        <div className="mz-card" style={{ marginTop: 14 }}>
          <div className="cb-actions">
            <b>{de(data.effective_from)} 起：法定最低工资 {eur(data.new_floor)}/h{data.aueg_new_floor > data.new_floor ? ` · 派遣期间（GVP）${eur(data.aueg_new_floor)}/h` : ''} · Minijob 上限 {eur(data.old_minijob_limit)} → {eur(data.new_minijob_limit)}</b>
            <span className="mz-grow" />
            {canWrite && <button className="mz-btn mz-btn-p" disabled={busy || (!data.open.approvals && !data.open.documents)} onClick={prepare}>一键准备调薪审批和书面通知</button>}
          </div>
          <ul className="pm-checks" style={{ marginTop: 12 }}>
            <li className={data.open.approvals ? 'bad' : 'ok'}>需要调薪审批：还差 {data.open.approvals} 人（批准后到 {de(data.effective_from)} 自动改员工时薪、合同和薪酬记录）</li>
            <li className={data.open.documents ? 'bad' : 'ok'}>书面通知 / 补充协议（§ 3 NachwG，最晚生效当天交给员工签收）：还差 {data.open.documents} 份</li>
            <li className={data.open.minijob ? 'bad' : 'ok'}>Minijob 会超过新上限：{data.open.minijob} 人</li>
            <li className={data.open.prices ? 'bad' : 'ok'}>客户小时价利润率低于目标 {Math.round(data.target_margin * 100)} %：{data.open.prices} 个仓库</li>
            <li className={data.open.settings ? 'bad' : 'ok'}>系统设置需要更新：{data.open.settings} 项</li>
          </ul>
        </div>
        <Section title="按小时计薪：时薪低于自己适用的新底线" rows={data.hourly} empty="没有人低于新底线"
          note="派遣员工（派到 AÜG 工作包期间）按 GVP 集体合同工资；承揽、服务合同和没有派工的员工只按法定最低工资。依据是「驻场编制」里工作包的交付模式。"
          head={['员工', '依据', '现在时薪', '合同时薪', '新时薪', '调薪审批', '书面通知']}
          cells={r => [<>{r.name} <span className="mz-muted">{r.emp_no}</span></>, r.basis, eur(r.hourly_rate), eur(r.contract_rate), eur(r.new_rate),
            r.approval_id ? STATUS[r.approval_status] || r.approval_status : <span className="mj-tag warn">未创建</span>,
            r.document_id ? '已生成（人事档案）' : <span className="mj-tag warn">未生成</span>]} />
        <Section title="固定月薪：月薪低于 新最低时薪 × 周工时 × 13/3" rows={data.salaried} empty="没有固定月薪员工低于新底线"
          note="月薪在「财务中心 › 工资月 › 薪资方式」里调整，并同步告诉税务师（DATEV 主数据）。书面通知由一键准备生成。"
          head={['员工', '现在月薪', '周工时', '至少', '书面通知']}
          cells={r => [r.name, eur(r.monthly_salary), `${r.weekly_hours} h`, eur(r.minimum_salary), r.document_id ? '已生成' : <span className="mj-tag warn">未生成</span>]} />
        <Section title={`Minijob：按合同工时会超过 ${eur(data.new_minijob_limit)}`} rows={data.minijob} empty="没有 Minijob 会超限"
          note="二选一：减少合同工时到最多可做的小时数（补充协议），或转为正式的 Midijob / 全职合同。"
          head={['员工', '月工时', '新月收入', '新上限', '最多可做']}
          cells={r => [r.name, `${r.monthly_hours} h`, eur(r.monthly_pay), eur(r.limit), `${r.max_hours} h/月`]} />
        <Section title={`客户价格：成本价 = 工资底线 × ${data.cost_factor}（含社保、休假、病假）`} rows={data.prices} empty="所有仓库的小时价利润率都够"
          note="有派遣工作包的仓库按派遣工资底线算成本，其他按法定最低工资。请按客户合同里的调价条款提前通知客户；没有调价条款的，下次续约时加上。"
          head={['仓库', '依据', '成本价', '现在小时价', '利润率', '建议小时价']}
          cells={r => [`${r.warehouse_code} ${r.name}`, r.basis, eur(r.cost), eur(r.price), `${Math.round(r.margin * 100)} %`, eur(r.suggested_price)]} />
        <Section title="计件 / 卸柜结算的员工" rows={data.piece} empty="没有"
          note="单价不变；每月工资低于最低工资时系统自动补差额。请复核单价，否则补差额会越来越多。"
          head={['员工', '结算方式']} cells={r => [r.name, r.settlement_type === 'container' ? '卸柜' : '计件']} />
        <Section title="系统设置" rows={data.settings} empty="没有需要改的设置"
          head={['设置', '现在', '至少']} cells={r => [r.label, eur(r.value), eur(r.required)]} />
      </>)}
    </div>
  );
}

function Section({ title, rows, head, cells, empty, note }) {
  return (
    <div className="mz-card" style={{ marginTop: 14 }}>
      <h4 style={{ margin: '0 0 6px' }}>{title} <span className="mz-muted">（{rows.length}）</span></h4>
      {note && <p className="mz-muted" style={{ margin: '0 0 8px' }}>{note}</p>}
      {!rows.length ? <div className="mz-muted">{empty}</div> : (
        <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
          <thead><tr>{head.map(h => <th key={h}>{h}</th>)}</tr></thead>
          <tbody>{rows.map((r, i) => <tr key={r.employee_id || r.warehouse_code || r.key || i}>{cells(r).map((c, j) => <td key={j}>{c}</td>)}</tr>)}</tbody>
        </table></div>
      )}
    </div>
  );
}
