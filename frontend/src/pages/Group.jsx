import { useEffect, useMemo, useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import { saveFile } from './PersonnelFile.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';
import { useNavigate, useSearchParams } from 'react-router-dom';

const A = '/api/v1/group';
const eur = v => (v == null ? '—' : `€${Number(v).toLocaleString('de-DE', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);
const de = d => (d ? new Date(d).toLocaleDateString('de-DE') : '—');
const lastMonth = () => { const d = new Date(); d.setDate(0); return d.toISOString().slice(0, 7); };

/** 集团：三家公司各自的抬头 / 许可 / 编号序列；公司之间的派遣工时和共享服务按月结算；集团和客户合同模板。 */
export default function Group({ token, user }) {
  const toast = useToast();
  const [meta, setMeta] = useState(null);
  const [params, setParams] = useSearchParams();
  const wanted = params.get('tab');
  const tab = ['entities', 'intercompany', 'templates'].includes(wanted) ? wanted : 'entities';
  const setTab = k => setParams(k === 'entities' ? {} : { tab: k });
  useEffect(() => { api(`${A}/meta`, { token }).then(setMeta).catch(e => toast(e.message, 'err')); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  if (!meta) return <Loading />;
  return (
    <div className="mz">
      <div className="mz-head"><div><div className="mz-title">集团</div>
        <div className="mz-sub">Yuan Bo（承揽）· Rental 579（派遣、租车）· CDW Projekt（售后服务、学徒）——每家公司自己的抬头、税号、发票序列和许可；公司之间按成本加成结算</div></div></div>
      <div className="tb">{[['entities', '公司'], ['intercompany', '内部结算'], ['templates', '合同模板']].map(([k, l]) =>
        <button key={k} className={`tbn ${tab === k ? 'on' : ''}`} onClick={() => setTab(k)}>{l}</button>)}</div>
      {tab === 'entities' && <Entities token={token} meta={meta} user={user} toast={toast} onTab={setTab} />}
      {tab === 'intercompany' && <Intercompany token={token} meta={meta} toast={toast} />}
      {tab === 'templates' && <Templates token={token} toast={toast} />}
    </div>
  );
}

function Entities({ token, meta, user, toast, onTab }) {
  const [rows, setRows] = useState(null);
  const [edit, setEdit] = useState(null);
  const navigate = useNavigate();
  const load = () => api(`${A}/entities`, { token }).then(setRows).catch(e => toast(e.message, 'err'));
  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  if (!rows) return <Loading />;
  const isAdmin = user?.role === 'admin';
  const active = rows.filter(e => e.status === 'active');
  const missingOf = e => e.missing_fields || [];   // computed by the server (name, address, register, GF, St.-Nr./USt-IdNr., IBAN)
  const incomplete = active.filter(e => missingOf(e).length || !e.datev_mandant_nr);
  const multi = active.length > 1;   // several companies: nothing is borrowed from 系统设置 → an empty field stays empty on paper
  const noPermit = active.filter(e => e.roles.includes('aueg') && !e.aueg_permit_valid);
  const staffed = active.reduce((a, e) => a + (e.employees || 0), 0), contracts = active.reduce((a, e) => a + (e.contracts || 0), 0);
  const holding = meta.group_structure === 'holding';
  const hasHolding = active.some(e => e.roles.includes('holding'));
  const steps = [
    { label: holding ? '控股结构' : '姐妹公司（无集团主体）', sub: holding ? (hasHolding ? '已登记控股公司' : '还没登记控股公司') : `${active.length} 家独立 GmbH`, state: holding && !hasHolding ? 'bad' : 'done',
      help: holding ? '控股公司持有三家股权：在这里「新增公司」勾选角色 holding，并请税务师评估税务集团（合规项 GROUP_ORGANSCHAFT）。' : '「集团」只是品牌：对外签字、开票、合同一律用具体 GmbH；三家靠书面协议 + 月度结算 + 发票往来。什么时候值得设控股见知识库《集团没有法律主体：怎么处理》。', onClick: () => navigate('/research?doc=group_no_entity') },
    { label: '公司资料', sub: incomplete.length ? `${incomplete.length} 家缺资料` : `${active.length} 家齐全`, state: incomplete.length ? 'bad' : 'done', help: '点「编辑」补全地址、商业登记、USt-IdNr.、银行、发票前缀、DATEV 客户号——发票、工资条、凭证的抬头和编号都用它。红字就是缺的。' },
    { label: '派遣许可', sub: noPermit.length ? `${noPermit.map(e => e.short_name || e.code).join('、')} 缺许可` : '有效', state: noPermit.length ? 'bad' : 'done', help: '做派遣的公司（Rental 579）登记派遣许可号和有效期；没有有效许可，系统不让它签派遣合同、出借员工。' },
    { label: '员工归属', sub: staffed ? `${staffed} 人已归属` : '还没有', state: staffed ? 'done' : 'cur', help: '在「财务中心 › 工资月 › 薪资方式」给每个员工选雇主公司；没有雇主公司的员工不进内部结算和按公司拆分的导出。', onClick: () => navigate('/finance?tab=payroll') },
    { label: '客户合同选签约公司', sub: contracts ? `${contracts} 份` : '', state: contracts ? 'done' : 'cur', help: '「客户合同与工作包」里每份合同选签约公司；系统拒绝不匹配的模式（Yuan Bo 不能签派遣，没许可不能签派遣）。', onClick: () => navigate('/delivery-setup') },
    { label: '月度内部结算', state: 'todo', help: '每月在「内部结算」页看集团内派遣和共享服务费，一键生成内部发票，再到甲方账单开具。', onClick: () => onTab && onTab('intercompany') },
  ];
  return (
    <>
      <ProcessGuide title="集团公司设置的流程" page="集团 › 公司" path="/group" token={token} steps={steps}
        facts={{ 公司数: active.length, 在职员工已归属: staffed, 客户合同: contracts }}
        warnings={[...incomplete.map(e => `${e.name} 资料不全：${[...missingOf(e), ...(e.datev_mandant_nr ? [] : ['DATEV 客户号'])].join('、')}`), ...noPermit.map(e => `${e.name} 缺派遣许可`)]} />
      <div className="cb-boxes">{rows.map(e => (
        <div key={e.id} className={`cb-box${e.status !== 'active' ? ' off' : ''}`} style={{ cursor: 'default' }}>
          <div className="cb-box-h"><b>{e.name}</b><span className="mz-muted">{e.code}</span></div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, margin: '6px 0' }}>{e.role_labels.map(l => <span key={l} className="mj-tag">{l}</span>)}</div>
          {e.status === 'active' && missingOf(e).length > 0 && <div style={{ margin: '0 0 6px' }}>
            <span className="mj-tag bad" style={{ whiteSpace: 'normal' }} title={multi ? '有多家公司时，系统不会用「系统设置」里的公司资料补空格（那可能是另一家公司的）：这些空着的地方在发票、工资条、信函上就是空的，发票和收据开不出来。' : '只有一家公司时，空着的项目暂时用「系统设置 → 公司」里的资料；以后加第二家公司就不会再补。'}>
              资料不全：{missingOf(e).join('、')}</span>
            {isAdmin && <> <button className="mz-link" onClick={() => setEdit(e)}>去补全</button></>}
            {multi && <div className="mz-muted" style={{ fontSize: 12, marginTop: 2 }}>多家公司时不会借用系统设置里的资料，发票 / 工资条 / 信函上这些项目会是空的</div>}
          </div>}
          <div className="mz-muted" style={{ fontSize: 12, lineHeight: 1.7 }}>
            {e.address || <span style={{ color: 'var(--rd)' }}>地址未填</span>}<br />
            {e.register_no || <span style={{ color: 'var(--rd)' }}>商业登记未填</span>} · {e.vat_id ? `USt-IdNr. ${e.vat_id}` : <span style={{ color: 'var(--rd)' }}>USt-IdNr. 未填</span>}<br />
            发票前缀 {e.invoice_prefix || '—'} · DATEV 客户号 {e.datev_mandant_nr || <span style={{ color: 'var(--rd)' }}>未填</span>}
            {e.roles.includes('aueg') && <><br />派遣许可：{e.aueg_permit_valid ? <span className="mj-tag ok">{e.aueg_permit_no}{e.aueg_permit_unlimited ? ' · 无期限' : ` · 至 ${de(e.aueg_permit_until)}`}</span> : <span className="mj-tag bad">缺少或已过期</span>}</>}
            {e.roles.includes('ausbildung') && <><br />IHK 培训企业：{e.ihk_training_registered ? <span className="mj-tag ok">已登记</span> : <span className="mj-tag warn">未登记</span>}</>}
            {e.shared_service_fee_monthly > 0 && <><br />共享服务费 {eur(e.shared_service_fee_monthly)}/月</>}
          </div>
          <div className="cb-box-f"><span>{e.employees || 0} 名在职员工 · {e.contracts} 份客户合同</span>
            {isAdmin && <button className="mz-btn mz-btn-s" onClick={() => setEdit(e)}>编辑</button>}</div>
        </div>
      ))}
      {isAdmin && <button className="cb-box" style={{ justifyContent: 'center', alignItems: 'center', display: 'flex', minHeight: 120 }}
        onClick={() => setEdit({ code: '', name: '', legal_form: 'GmbH', roles: [], status: 'active' })}>+ 新增公司（例如控股）</button>}</div>
      <div className="mz-card" style={{ marginTop: 14 }}><p className="mz-muted" style={{ margin: 0, lineHeight: 1.7 }}>
        每家公司的抬头、税号、银行、发票前缀会用在它开出的发票、工资条和财务凭证上；派遣许可决定它能不能签派遣合同和出借员工。
        员工的雇主公司在「财务中心 › 工资月 › 薪资方式」里设置；客户合同的签约公司在「客户合同与工作包」里选。
        红字是还没填的必填资料。</p></div>
      {edit && <EntityForm data={edit} meta={meta} token={token} toast={toast} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); load(); }} />}
    </>
  );
}

function EntityForm({ data, meta, token, toast, onClose, onSaved }) {
  const [v, setV] = useState({ ...data, roles: data.roles || [], aueg_permit_unlimited: !!data.aueg_permit_unlimited, ihk_training_registered: !!data.ihk_training_registered });
  const set = (k, x) => setV(p => ({ ...p, [k]: x }));
  const toggle = r => set('roles', v.roles.includes(r) ? v.roles.filter(x => x !== r) : [...v.roles, r]);
  const F = (k, label, props = {}) => <label>{label}<input className="mz-input" value={v[k] ?? ''} onChange={e => set(k, e.target.value)} {...props} /></label>;
  const save = async () => {
    const body = { ...v, shared_service_fee_monthly: v.shared_service_fee_monthly === '' || v.shared_service_fee_monthly == null ? null : Number(v.shared_service_fee_monthly),
      gewerbesteuer_hebesatz: v.gewerbesteuer_hebesatz ? Number(v.gewerbesteuer_hebesatz) : null, aueg_permit_until: v.aueg_permit_until || null };
    ['id', 'role_labels', 'aueg_permit_valid', 'missing_fields', 'employees', 'contracts', 'register', 'created_at', 'updated_at'].forEach(k => delete body[k]);
    try { await api(v.id ? `${A}/entities/${v.id}` : `${A}/entities`, { method: v.id ? 'PUT' : 'POST', token, body }); toast('已保存', 'ok'); onSaved(); }
    catch (e) { toast(e.message, 'err'); }
  };
  return (
    <Modal wide title={v.id ? `公司资料 · ${v.code}` : '新增公司'} onClose={onClose}
      footer={<><button className="mz-btn" onClick={onClose}>取消</button><button className="mz-btn mz-btn-p" disabled={!v.code || (v.name || '').length < 2} onClick={save}>保存</button></>}>
      <div className="cb-form">
        {F('code', '代码（大写字母数字）')}{F('name', '公司全称（含 GmbH）')}{F('short_name', '简称')}{F('legal_form', '法律形式')}
        <div className="cb-wide"><span className="mz-muted">业务角色</span><div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginTop: 4 }}>
          {Object.entries(meta.roles).map(([k, l]) => <label key={k} style={{ display: 'flex', gap: 4, alignItems: 'center', fontSize: 13 }}><input type="checkbox" checked={v.roles.includes(k)} onChange={() => toggle(k)} />{l}</label>)}</div></div>
        <label className="cb-wide">地址（街道、邮编 城市）<input className="mz-input" value={v.address ?? ''} onChange={e => set('address', e.target.value)} /></label>
        {F('register_no', '商业登记（Amtsgericht … HRB …）')}{F('representative', '总经理 / 签字人')}
        {F('tax_number', 'Steuernummer')}{F('vat_id', 'USt-IdNr.')}{F('email', '邮箱')}{F('phone', '电话')}
        {F('bank', '开户银行')}{F('iban', 'IBAN')}{F('bic', 'BIC')}{F('invoice_prefix', '发票前缀（如 YB → YB-RE-2026-00001）')}
        {F('datev_mandant_nr', 'DATEV 客户号（Mandant）')}{F('gewerbesteuer_hebesatz', '所在地营业税率 Hebesatz（%）', { inputMode: 'numeric' })}
        {v.roles.includes('aueg') && <>{F('aueg_permit_no', '派遣许可编号')}
          <label>许可有效期<input className="mz-input" type="date" value={v.aueg_permit_until ?? ''} disabled={v.aueg_permit_unlimited} onChange={e => set('aueg_permit_until', e.target.value)} />
            <span style={{ fontSize: 12 }}><input type="checkbox" checked={v.aueg_permit_unlimited} onChange={e => set('aueg_permit_unlimited', e.target.checked)} /> 无期限（满 3 年后取得）</span></label></>}
        {!v.roles.includes('shared_services') && F('shared_service_fee_monthly', '付给共享服务公司的月费 €（成本加成，需书面协议）', { inputMode: 'decimal' })}
        {v.roles.includes('ausbildung') && <label className="cb-wide" style={{ flexDirection: 'row', alignItems: 'center', gap: 8 }}><input type="checkbox" checked={v.ihk_training_registered} onChange={e => set('ihk_training_registered', e.target.checked)} />已在 IHK 登记为培训企业</label>}
        <label>状态<select className="mz-select" value={v.status} onChange={e => set('status', e.target.value)}><option value="active">经营中</option><option value="closed">已停用</option></select></label>
        <label className="cb-wide">备注<input className="mz-input" value={v.notes ?? ''} onChange={e => set('notes', e.target.value)} /></label>
      </div>
    </Modal>
  );
}

function Intercompany({ token, meta, toast }) {
  const [period, setPeriod] = useState(lastMonth());
  const [st, setSt] = useState(null);
  const load = () => { setSt(null); api(`${A}/intercompany/${period}`, { token }).then(setSt).catch(e => toast(e.message, 'err')); };
  useEffect(load, [period]); // eslint-disable-line react-hooks/exhaustive-deps
  const invoice = async (lender_id, borrower_id, shared) => {
    if (!window.confirm(shared ? '为这个月的共享服务费生成内部发票草稿？' : '为这个月的集团内派遣和车辆租金生成一张内部发票草稿（出借方 / 车辆所属公司开给使用方）？')) return;
    try { const r = await api(`${A}/intercompany/${period}/invoice`, { method: 'POST', token, body: { lender_id, borrower_id, shared } }); toast(`已生成发票草稿 #${r.invoice_id}（${eur(r.gross)}），在财务中心 › 甲方账单里开具`, 'ok'); load(); }
    catch (e) { toast(e.message, 'err'); }
  };
  const navigate = useNavigate();
  const steps = st ? (() => {
    const all = [...st.pairs, ...st.shared_services];
    const invoiced = all.filter(x => x.invoice_id).length;
    const warnings = st.pairs.reduce((a, p) => a + p.warnings.length, 0);
    const leasing = st.pairs.filter(p => p.lines.length);
    const vehicles = st.vehicle_rentals || [];
    return [
      { label: '员工设雇主公司', sub: st.entities_without_staff.length ? `${st.entities_without_staff.map(e => e.short_name).join('、')} 没有员工` : '已设置', state: st.entities_without_staff.length ? 'cur' : 'done', help: '「工资月 › 薪资方式」给每个员工选雇主公司。', onClick: () => navigate('/finance?tab=payroll') },
      { label: '跨公司派工', sub: leasing.length ? `${leasing.length} 对公司` : '本月没有', state: leasing.length ? 'done' : 'todo', help: '「驻场编制」把一家公司的员工派到另一家公司的工作包上，系统按工时自动识别为集团内派遣。出借方必须有派遣许可。' },
      { label: '集团内租车', sub: vehicles.length ? `${vehicles.length} 项 · ${eur(vehicles.reduce((a, v) => a + v.amount, 0))}` : '本月没有', state: (st.vehicle_hints || []).length ? 'bad' : vehicles.length ? 'done' : 'todo', help: '行政在「部门流转 / 行政协调 › 车辆 / 油卡 / 网络」给资产选所属公司和使用公司；两家不同就填集团内部月租（市场价）。这里按使用天数自动折算，和派遣开在同一张内部发票上。', onClick: () => navigate('/admin-flows?tab=assets') },
      { label: '月度结算', sub: st.pairs.length ? `结算 ${eur(st.pairs.reduce((a, p) => a + (p.total ?? p.charge), 0))}` : '', state: st.pairs.length ? 'done' : 'todo', help: `派遣：工资 × 成本系数 ${st.cost_factor} × (1 + 加成 ${Math.round(st.markup * 100)} %)；车辆：月租按天折算；共享服务费按公司资料里的月费。` },
      { label: '处理提醒', sub: warnings ? `${warnings} 条` : '无', state: warnings ? 'bad' : 'done', help: '红色提醒：出借方没有许可、第 9 个月同工同酬、18 个月上限——先处理再开票。' },
      { label: '生成内部发票', sub: all.length ? `${invoiced} / ${all.length}` : '', state: !all.length ? 'todo' : invoiced < all.length ? 'cur' : 'done', help: '点「生成内部发票」：出借方（或共享服务公司）开给对方的草稿，走它自己的发票序列。' },
      { label: '开具并导出', state: invoiced ? 'cur' : 'todo', help: '在「财务中心 › 甲方账单」打开草稿并开具；DATEV 导出时按开票公司分开给税务师。', onClick: () => navigate('/finance?tab=invoices') },
    ];
  })() : null;
  return (
    <div className="mz-card">
      {steps && <ProcessGuide title={`${period} 内部结算的流程`} page="集团 › 内部结算" path="/group" token={token} steps={steps}
        facts={{ 成本系数: st.cost_factor, 加成: st.markup, 增值税处理: meta.intercompany_tax_treatment }}
        warnings={[...st.pairs.flatMap(p => p.warnings), ...(st.vehicle_hints || [])].slice(0, 10)} />}
      <div className="cb-actions">
        <span className="mz-muted">月份</span><input className="mz-input" type="month" value={period} onChange={e => setPeriod(e.target.value)} style={{ width: 160 }} />
        <span className="mz-grow" />
        <button className="mz-btn" onClick={() => saveFile(`${A}/intercompany/${period}/csv`, token, `Konzernverrechnung_${period}.csv`).catch(e => toast(e.message, 'err'))}>导出 CSV</button>
      </div>
      <p className="mz-muted" style={{ lineHeight: 1.7 }}>
        一家公司的员工在另一家公司的工作包上干活 = 集团内派遣：出借方必须有派遣许可，按「工资 × (1 + 雇主附加成本率 {st ? st.cost_factor : '…'}) × (1 + 加成 {st ? Math.round(st.markup * 100) : '…'} %)」结算；
        第 9 个月起同工同酬、18 个月上限同样适用。增值税：{meta.intercompany_tax_treatment === 'no_vat' ? '不征税内部交易（税务集团）' : '各公司独立纳税，内部发票含增值税'}（系统设置 intercompany_tax_treatment）。
      </p>
      {!st ? <Loading /> : <>
        {!st.pairs.length && <div className="mz-empty">这个月没有集团内派遣工时（员工的雇主公司和工作包的签约公司一致，或还没给员工设雇主公司）</div>}
        {st.pairs.map((p, i) => (
          <div key={i} className="mz-card" style={{ marginTop: 10 }}>
            <div className="cb-actions"><b>{p.lender?.short_name || '?'} → {p.borrower?.short_name || '?'}</b>
              <span className="mz-muted">{p.lines.length ? <>{p.hours} h · 工资 {eur(p.wage)} · 全成本 {eur(p.cost)} · 派遣 {eur(p.charge)}</> : '没有派遣工时'}{p.rent ? <> · 车辆租金 {eur(p.rent)}</> : ''} · <b>结算 {eur(p.total ?? p.charge)}</b></span><span className="mz-grow" />
              {p.invoice_id ? <span className="mj-tag ok">已开发票 #{p.invoice_id}</span> : meta.can_write && <button className="mz-btn mz-btn-p mz-btn-s" onClick={() => invoice(p.lender.id, p.borrower.id, false)}>生成内部发票</button>}</div>
            {p.warnings.map((w, j) => <div key={j} className="mj-tag bad" style={{ whiteSpace: 'normal', margin: '6px 0' }}>{w}</div>)}
            {!!p.lines.length && <table className="ws-t" style={{ width: '100%', marginTop: 6 }}>
              <thead><tr><th>员工</th><th style={{ textAlign: 'right' }}>小时</th><th style={{ textAlign: 'right' }}>工资</th><th style={{ textAlign: 'right' }}>结算</th><th style={{ textAlign: 'right' }}>€/h</th><th>派驻自</th><th>月数</th></tr></thead>
              <tbody>{p.lines.map(l => <tr key={l.employee_id}><td>{l.name} <span className="mz-muted">{l.emp_no}</span></td><td style={{ textAlign: 'right' }}>{l.hours}</td>
                <td style={{ textAlign: 'right' }}>{eur(l.wage)}</td><td style={{ textAlign: 'right' }}>{eur(l.charge)}</td><td style={{ textAlign: 'right' }}>{eur(l.rate)}</td>
                <td>{de(l.since)}</td><td>{l.months}{l.max_duration_due ? <span className="mj-tag bad" style={{ marginLeft: 4 }}>超 18 个月</span> : l.equal_pay_due ? <span className="mj-tag warn" style={{ marginLeft: 4 }}>Equal Pay</span> : ''}</td></tr>)}</tbody>
            </table>}
          </div>
        ))}
        <div className="mz-card" style={{ marginTop: 10 }}><b>车辆租赁</b>
          <p className="mz-muted" style={{ margin: '4px 0 6px', lineHeight: 1.7 }}>车辆登记在一家公司名下、由另一家使用时，所属公司按集团内部月租（市场价，净额）向使用公司收租；不满一个月按天折算。租金和同一对公司的派遣开在同一张内部发票上（上面「生成内部发票」）。月租在「部门流转 / 行政协调 › 车辆 / 油卡 / 网络」里由行政填写。</p>
          {(st.vehicle_hints || []).map((h, j) => <div key={j} className="mj-tag bad" style={{ whiteSpace: 'normal', margin: '6px 0' }}>{h}</div>)}
          {!(st.vehicle_rentals || []).length ? <div className="mz-empty">这个月没有集团内租车（资产的所属公司和使用公司相同，或还没在资产台账里选公司）</div> :
            <table className="ws-t" style={{ width: '100%', marginTop: 6 }}>
              <thead><tr><th>车辆 / 资产</th><th>车牌 / 编号</th><th>所属公司 → 使用公司</th><th>使用期间</th><th style={{ textAlign: 'right' }}>天数</th><th style={{ textAlign: 'right' }}>月租</th><th style={{ textAlign: 'right' }}>本月金额</th><th>提示</th></tr></thead>
              <tbody>{st.vehicle_rentals.map(v => <tr key={v.asset_id}>
                <td>{v.asset}</td><td>{v.plate || '—'}</td><td>{v.owner.short_name} → {v.user.short_name}</td><td>{de(v.from)} – {de(v.to)}</td>
                <td style={{ textAlign: 'right' }}>{v.days} / {v.month_days}</td><td style={{ textAlign: 'right' }}>{eur(v.rent_monthly)}</td><td style={{ textAlign: 'right' }}>{eur(v.amount)}</td>
                <td style={{ whiteSpace: 'normal' }}>{v.full_month ? '' : <span className="mj-tag warn">按天折算</span>}{v.warnings.map((w, j) => <div key={j} className="mj-tag warn" style={{ whiteSpace: 'normal', marginTop: 2 }}>{w}</div>)}</td></tr>)}</tbody>
            </table>}
        </div>
        {!!st.shared_services.length && <div className="mz-card" style={{ marginTop: 10 }}><b>共享服务费</b>
          <table className="ws-t" style={{ width: '100%', marginTop: 6 }}><tbody>{st.shared_services.map((f, i) => <tr key={i}>
            <td>{f.provider.short_name} → {f.payer.short_name}</td><td style={{ textAlign: 'right' }}>{eur(f.fee)}</td>
            <td>{f.invoice_id ? <span className="mj-tag ok">已开发票 #{f.invoice_id}</span> : meta.can_write && <button className="mz-btn mz-btn-s" onClick={() => invoice(f.provider.id, f.payer.id, true)}>生成内部发票</button>}</td></tr>)}</tbody></table></div>}
        {!!st.entities_without_staff.length && <p className="mz-muted" style={{ marginTop: 10 }}>还没有员工归属的公司：{st.entities_without_staff.map(e => e.short_name).join('、')}——在「薪资方式」里给员工设雇主公司后，内部结算才完整。</p>}
      </>}
    </div>
  );
}

function Templates({ token, toast }) {
  const navigate = useNavigate();
  const [list, setList] = useState(null);
  const [entities, setEntities] = useState([]);
  const [customers, setCustomers] = useState([]);
  const [sel, setSel] = useState(null);
  const [entityId, setEntityId] = useState('');
  const [other, setOther] = useState('');
  const [values, setValues] = useState({});
  const [preview, setPreview] = useState(null);
  useEffect(() => {
    api(`${A}/templates`, { token }).then(setList).catch(e => toast(e.message, 'err'));
    api(`${A}/entities`, { token }).then(setEntities).catch(() => {});
    api('/api/v1/finance/customers', { token }).then(setCustomers).catch(() => {});
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const body = mode => ({ entity_id: Number(entityId), ...(sel?.counterparty === 'entity' ? { counterparty_entity_id: other ? Number(other) : null } : { customer_id: other ? Number(other) : null }), values, mode });
  // 一键：生成 PDF（存为文件）→ 跳到「邮件与信函」，附件 file:<id>、对方邮箱 / 地址、主题已带上
  const oneClick = async (target) => {
    try {
      const r = await api(`${A}/templates/${sel.code}/render`, { method: 'POST', token, body: body('save_pdf') });
      const q = new URLSearchParams({ attach: `file:${r.file_id}`, attach_name: r.filename || '', subject: r.title || sel.name });
      if (sel.counterparty === 'customer' && other) { q.set('related_type', 'customer'); q.set('related_id', other); q.set('related_label', r.counterparty_name || ''); }
      if (target === 'mail') { q.set('tab', 'compose'); if (r.counterparty_email) q.set('to', r.counterparty_email); }
      else { q.set('tab', 'letters'); q.set('new', '1'); q.set('recipient_name', r.counterparty_name || ''); q.set('recipient_address', r.counterparty_address || ''); }
      toast(target === 'mail' ? 'PDF 已生成，请确认收件人后点「发送」' : 'PDF 已生成，请确认地址后点「创建」', 'ok');
      navigate(`/mail?${q}`);
    } catch (e) { toast(e.message, 'err'); }
  };
  useEffect(() => {
    if (!sel || !entityId) { setPreview(null); return; }
    const t = setTimeout(() => api(`${A}/templates/${sel.code}/render`, { method: 'POST', token, body: body('preview') }).then(setPreview).catch(e => toast(e.message, 'err')), 400);
    return () => clearTimeout(t);
  }, [sel, entityId, other, values]); // eslint-disable-line react-hooks/exhaustive-deps
  const suggested = useMemo(() => {
    if (!sel) return [];
    if (sel.code.startsWith('KUNDE_AUE')) return entities.filter(e => e.roles.includes('aueg'));
    if (sel.code === 'KUNDE_WERKVERTRAG') return entities.filter(e => e.roles.includes('werkvertrag'));
    if (sel.code === 'KUNDE_DIENSTVERTRAG_SERVICE') return entities.filter(e => e.roles.includes('dienstvertrag'));
    if (sel.code === 'KONZERN_AUE') return entities.filter(e => e.roles.includes('aueg'));
    if (sel.code === 'KONZERN_DIENSTLEISTUNG') return entities.filter(e => e.roles.includes('shared_services'));
    if (sel.code === 'KONZERN_FAHRZEUGMIETE') return entities.filter(e => e.roles.includes('rental'));
    return entities;
  }, [sel, entities]);
  if (!list) return <Loading />;
  return (
    <div className="mz-card">
      <p className="mz-muted" style={{ marginTop: 0, lineHeight: 1.7 }}>选模板、我方公司和对方，填空后：下载 Word / PDF，或直接点「生成并发邮件」「生成并建信函」——PDF 自动生成并带到「邮件与信函」，收件人、主题已填好。模板正式使用前请律师审核一次；修改模板内容在「文书模板」页（类别 group）。</p>
      <div className="cb-form">
        <label className="cb-wide">模板<select className="mz-select" value={sel?.code || ''} onChange={e => { const t = list.find(x => x.code === e.target.value); setSel(t); setValues({}); setOther(''); }}>
          <option value="">请选择</option>{list.map(t => <option key={t.code} value={t.code}>{t.name}</option>)}</select></label>
        {sel && <>
          <div className="cb-wide mz-muted" style={{ fontSize: 12 }}>{sel.description}</div>
          <label>我方公司{suggested.length < entities.length && <span className="mz-muted">（按业务角色推荐）</span>}<select className="mz-select" value={entityId} onChange={e => setEntityId(e.target.value)}>
            <option value="">请选择</option>{(suggested.length ? suggested : entities).map(e => <option key={e.id} value={e.id}>{e.name}</option>)}</select></label>
          <label>{sel.counterparty === 'entity' ? '对方公司（集团内）' : sel.counterparty === 'none' ? '对方' : '对方客户'}<select className="mz-select" value={other} disabled={sel.counterparty === 'none'} onChange={e => setOther(e.target.value)}>
            <option value="">{sel.counterparty === 'none' ? '（内部文件或对机关，不需要选对方）' : '请选择'}</option>
            {(sel.counterparty === 'entity' ? entities.filter(e => String(e.id) !== entityId) : sel.counterparty === 'none' ? [] : customers.filter(c => !c.group_entity_id)).map(x => <option key={x.id} value={x.id}>{x.name}</option>)}</select></label>
          {sel.fields.map(f => <label key={f.key} className={f.label.length > 40 ? 'cb-wide' : ''}>{f.label}{f.optional && <span className="mz-muted">（可选）</span>}
            <input className="mz-input" value={values[f.key] || ''} onChange={e => setValues(p => ({ ...p, [f.key]: e.target.value }))} /></label>)}
          <div className="cb-wide cb-actions">
            <span className="mz-muted">{preview ? (preview.missing.length ? `还有 ${preview.missing.length} 个字段未填（预览中以 [方括号] 显示）` : '所有字段已填写') : ''}</span><span className="mz-grow" />
            {[['docx', '下载 Word'], ['pdf', '下载 PDF']].map(([fmt, label]) => <button key={fmt} className="mz-btn" disabled={!entityId || !preview || preview.missing.length > 0}
              onClick={() => saveFile(`${A}/templates/${sel.code}/render`, token, `${sel.code}_${entities.find(e => String(e.id) === entityId)?.code || ''}.${fmt}`,
                { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body(fmt)) }).catch(e => toast(e.message, 'err'))}>{label}</button>)}
            <button className="mz-btn mz-btn-p" disabled={!entityId || !preview || preview.missing.length > 0} title="生成 PDF 并跳到「发邮件」：附件、收件人、主题已带上" onClick={() => oneClick('mail')}>生成并发邮件</button>
            <button className="mz-btn mz-btn-p" disabled={!entityId || !preview || preview.missing.length > 0} title="生成 PDF 并跳到「信函 / 挂号信」新建表单：收件人地址已带上" onClick={() => oneClick('letter')}>生成并建信函</button>
          </div>
        </>}
      </div>
      {preview && <div className="mz-card" style={{ marginTop: 12, maxHeight: 520, overflow: 'auto', fontSize: 13 }} dangerouslySetInnerHTML={{ __html: preview.html }} />}
    </div>
  );
}
