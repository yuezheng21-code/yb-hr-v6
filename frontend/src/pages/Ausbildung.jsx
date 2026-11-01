import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';
import UserPicker from '../components/UserPicker.jsx';
import { GenerateDrawer, openFile } from './PersonnelFile.jsx';

const A = '/api/v1/ausbildung';
const de = d => (d ? new Date(d).toLocaleDateString('de-DE') : '—');
const eur = v => (v == null ? '—' : `${Number(v).toLocaleString('de-DE', { maximumFractionDigits: 2 })} €`);
const today = () => new Date().toISOString().slice(0, 10);
const ym = (d = new Date()) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
const STATE = { bad: ['马上处理', 'bad'], warn: ['注意', 'warn'], ok: ['完成', 'ok'], todo: ['以后', ''] };
const RED_LINES = [
  '学徒不是廉价劳动力：只能安排和培训有关的工作，带教人要真的带（§ 14 Abs. 3 BBiG）。',
  '不能作为派遣员工派到客户那里（按 AÜG 出借学徒一般不允许，需 IHK / 律师确认）——「驻场编制」里直接拒绝。',
  '津贴不能低于入学年份的法定最低标准，并且每年上涨（§ 17 BBiG）；学徒不适用最低工资（§ 22 Abs. 3 MiLoG）。',
  '18 岁以下：每天最多 8 小时、每周 40 小时、5 天工作周、20:00–6:00 不上班、不计件；入职前和满一年要体检（JArbSchG）。',
  '试用期 1–4 个月，过了试用期企业只能因重大理由解约（§§ 20, 22 BBiG）；不得约定违约金、培训费（§ 12 BBiG）。',
  '结业后没有约定就继续上班 = 自动成为无固定期限劳动关系（§ 24 BBiG）：结业前书面说清楚留不留。',
];

/** 学徒 / Ausbildung：一页走完——资质、签约、IHK 登记、培训中、考试、结业。检查是提示，不是法律意见。 */
export default function Ausbildung({ token, user }) {
  const toast = useToast();
  const navigate = useNavigate();
  const [data, setData] = useState(null);
  const [open, setOpen] = useState(null);       // contract_id whose checklist is expanded
  const [modal, setModal] = useState(null);     // { kind: 'ihk' | 'edit', row }
  const [gen, setGen] = useState(null);         // row for the contract Muster
  const [templates, setTemplates] = useState([]);
  const [mavEdit, setMavEdit] = useState(false);
  const load = () => api(A, { token }).then(setData).catch(e => toast(e.message, 'err'));
  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const canWrite = !!data?.can_write;
  useEffect(() => { if (canWrite) api('/api/v1/personnel/templates', { token }).then(setTemplates).catch(() => {}); }, [canWrite]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!data) return <Loading />;

  const rows = data.apprentices;
  const replace = (row) => setData(d => ({ ...d, apprentices: d.apprentices.map(r => (r.contract_id === row.contract_id ? row : r)) }));
  const act = async (path, method, body, msg) => {
    try { replace(await api(`${A}/contracts/${path}`, { method, body, token })); toast(msg, 'ok'); }
    catch (e) { toast(e.message, 'err'); }
  };
  const uploadPlan = async (row, file) => {
    const fd = new FormData(); fd.append('file', file);
    try {
      const r = await fetch(`${A}/contracts/${row.contract_id}/plan`, { method: 'POST', body: fd, credentials: 'same-origin', headers: token ? { Authorization: 'Bearer ' + token } : {} });
      const out = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(out.detail || '上传失败');
      replace(out); toast('培训计划已上传，也存进了人事档案', 'ok');
    } catch (e) { toast(e.message, 'err'); }
  };

  return (
    <div className="mz">
      <div className="mz-head">
        <div><div className="mz-title">学徒 / Ausbildung</div>
          <div className="mz-sub">双元制培训（先在 CDW Projekt GmbH，以后其他公司也可以）：资质 → 招生 → 签约 + IHK 登记 → 培训中 → 考试 → 结业。系统检查法定标准，红色先处理。</div></div>
        <button className="mz-btn" onClick={() => navigate('/research?doc=ausbildung')}>研究报告</button>
      </div>
      <ProcessGuide title="学徒流程" page="学徒 / Ausbildung" path="/ausbildung" token={token} steps={steps(data, navigate)}
        facts={{ 学徒人数: rows.length, 待处理红项: rows.reduce((a, r) => a + r.open_bad, 0), 注意项: rows.reduce((a, r) => a + r.open_warn, 0),
          IHK认可的公司: data.entities.filter(e => e.ihk_training_registered).map(e => e.name).join('、') || '无' }}
        warnings={rows.flatMap(r => r.checklist.filter(i => i.state === 'bad').map(i => `${r.name}：${i.label}——${i.detail}`)).slice(0, 12)} />

      <div className="mz-card" style={{ marginTop: 14 }}>
        <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
          <b>怎么新招一个学徒</b>
          <span className="mz-muted">① 「员工花名册」建档（一定填出生日期，选雇主公司）→ ② 打开他的人事档案点「签订合同」，合同类型选「培训合同 Ausbildung」→ ③ 保存后回到这里：登记 IHK 日期、上传培训计划、每月点「本月记录已检查」。</span>
          <span className="mz-grow" />
          {canWrite && <button className="mz-btn mz-btn-s" onClick={() => navigate('/employees')}>去员工花名册</button>}
        </div>
      </div>

      <div className="mz-card" style={{ marginTop: 14 }}>
        <div style={{ fontWeight: 600, marginBottom: 8 }}>学徒（{rows.length}）</div>
        {!rows.length ? <div className="mz-empty">还没有培训合同。按上面三步建第一份，它就会出现在这里。</div> : (
          <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
            <thead><tr><th>学徒</th><th>培训职业</th><th>培训年</th><th style={{ textAlign: 'right' }}>津贴 / 法定最低</th><th>带教人</th><th>待办</th><th /></tr></thead>
            <tbody>{rows.map(r => <Row key={r.contract_id} r={r} canWrite={canWrite} open={open === r.contract_id}
              onToggle={() => setOpen(open === r.contract_id ? null : r.contract_id)} onModal={kind => setModal({ kind, row: r })}
              onReport={(month, checked) => act(`${r.contract_id}/report-check`, 'POST', { month, checked }, checked ? `${month.slice(5)}/${month.slice(0, 4)} 培训记录已检查` : '已取消')}
              onSync={() => act(`${r.contract_id}/sync-allowance`, 'POST', {}, '员工月津贴已同步')}
              onPlan={file => uploadPlan(r, file)} onOpenPlan={() => openFile(`${A}/contracts/${r.contract_id}/plan`, token).catch(e => toast(e.message, 'err'))}
              onGenerate={() => setGen(r)} onFile={() => navigate(`/employees/${r.employee_id}`)} />)}</tbody>
          </table></div>
        )}
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: 14, marginTop: 14 }}>
        <div className="mz-card">
          <div style={{ fontWeight: 600, marginBottom: 8 }}>培训企业资质（IHK 认可）</div>
          <table className="ws-t" style={{ width: '100%' }}><tbody>{data.entities.map(e => (
            <tr key={e.id}><td>{e.name}</td>
              <td>{e.ihk_training_registered ? <span className="mj-tag ok">IHK 已认可</span> : <span className="mj-tag warn">未登记</span>}</td>
              <td className="mz-muted">{e.training_role ? '业务含学徒培训' : ''}</td></tr>))}</tbody></table>
          <p className="mz-muted" style={{ margin: '8px 0 0' }}>第一次招学徒前先约 IHK 培训顾问（免费）；认可后在「集团 › 公司」勾选「已在 IHK 登记为培训企业」。每个培训场所至少一名有 AEVO 资格的带教人（§§ 27–30 BBiG）。</p>
          <button className="mz-btn mz-btn-s" style={{ marginTop: 8 }} onClick={() => navigate('/group')}>去集团 › 公司</button>
        </div>
        <div className="mz-card">
          <div style={{ display: 'flex', alignItems: 'center', marginBottom: 8 }}>
            <b>法定最低津贴（§ 17 Abs. 2 BBiG，每月税前）</b><span className="mz-grow" />
            {data.can_edit_mav && <button className="mz-btn mz-btn-s" onClick={() => setMavEdit(true)}>修改 / 加新的一年</button>}
          </div>
          <table className="ws-t" style={{ width: '100%' }}>
            <thead><tr><th>入学年份</th><th style={{ textAlign: 'right' }}>第 1 年</th><th style={{ textAlign: 'right' }}>第 2 年</th><th style={{ textAlign: 'right' }}>第 3 年</th><th style={{ textAlign: 'right' }}>第 4 年</th></tr></thead>
            <tbody>{Object.entries(data.mav_table).map(([y, v]) => <tr key={y}><td>{y}</td>{v.map((x, i) => <td key={i} style={{ textAlign: 'right' }}>{eur(x)}</td>)}</tr>)}</tbody>
          </table>
          <p className="mz-muted" style={{ margin: '8px 0 0' }}>按入学那一年的表算，整个培训期都用这一行；第 2 / 3 / 4 年 = 第 1 年 +18 / +35 / +40 %。BIBB 每年秋天公布下一年的数字，由管理员补上。</p>
        </div>
        <div className="mz-card" style={{ borderColor: 'var(--bad)' }}>
          <div style={{ fontWeight: 600, marginBottom: 8, color: 'var(--bad)' }}>红线</div>
          <ul style={{ margin: 0, paddingLeft: 18, lineHeight: 1.7 }}>{RED_LINES.map(l => <li key={l}>{l}</li>)}</ul>
          <p className="mz-muted" style={{ margin: '8px 0 0' }}>系统的检查是给人事的提示，不是法律意见；标「需确认」的请问 IHK 或劳动法律师。</p>
        </div>
      </div>

      {modal?.kind === 'ihk' && <IhkModal row={modal.row} onClose={() => setModal(null)}
        onSave={d => { act(`${modal.row.contract_id}`, 'PUT', { ihk_registered_at: d }, 'IHK 登记日期已保存'); setModal(null); }} />}
      {modal?.kind === 'edit' && <EditModal row={modal.row} token={token} onClose={() => setModal(null)}
        onSave={body => { act(`${modal.row.contract_id}`, 'PUT', body, '已保存'); setModal(null); }} />}
      {mavEdit && <MavModal table={data.mav_table} token={token} toast={toast} onClose={() => setMavEdit(false)} onSaved={() => { setMavEdit(false); load(); }} />}
      {gen && <GenerateDrawer init={{ templateCode: 'AV_AUSBILDUNG', contractId: gen.contract_id, values: gen.template_values }}
        emp={{ id: gen.employee_id, name: gen.name, emp_no: gen.emp_no }} templates={templates} token={token} canWrite={canWrite}
        onClose={() => setGen(null)} onSaved={() => setGen(null)} />}
    </div>
  );
}

function steps(data, navigate) {
  const rows = data.apprentices;
  const active = rows.filter(r => r.status === 'active');
  const has = (key, states) => rows.filter(r => r.checklist.some(i => i.key === key && states.includes(i.state))).length;
  const qualified = data.entities.some(e => e.ihk_training_registered);
  const noAevo = has('aevo', ['bad']);
  const ihkBad = has('ihk', ['bad']), ihkOpen = has('ihk', ['warn', 'bad']);
  const running = has('report', ['bad']) + has('plan', ['bad']);
  const exams = has('interim', ['warn', 'bad']) + has('final', ['warn', 'bad']);
  const ending = has('end', ['warn']);
  return [
    { label: '资质', sub: qualified ? 'IHK 已认可' : '还没有 IHK 认可的公司', state: !qualified ? 'cur' : noAevo ? 'bad' : 'done', onClick: () => navigate('/group'),
      help: '公司要被 IHK 认可为培训企业（培训场所合格、比例合理，§ 27 BBiG），并有通过 AEVO 带教资格考试的带教人（§§ 28–30 BBiG）。先约 IHK 培训顾问，认可后在「集团 › 公司」勾选。' },
    { label: '招生（实习 / EQ）', sub: rows.length ? `${rows.length} 份培训合同` : '暂无', state: rows.length ? 'done' : qualified ? 'cur' : 'todo', onClick: () => navigate('/employees'),
      help: '先用实习或入职前预备培训（EQ，劳动局补贴，§ 54a SGB III）试几个人；合适的在「员工花名册」建档（填出生日期、选雇主公司）。' },
    { label: '签约 + IHK 登记', sub: ihkOpen ? `${ihkOpen} 份未登记` : rows.length ? '都已登记' : '', state: ihkBad ? 'bad' : ihkOpen ? 'cur' : rows.length ? 'done' : 'todo',
      help: '在人事档案「签订合同」选「培训合同 Ausbildung」——系统检查最低津贴、试用期、未成年人规则；签字后立即交 IHK 登记（§ 36 BBiG，超过 14 天标红），在这里点「登记 IHK」。优先用 IHK 的合同表格。' },
    { label: '培训中', sub: running ? `${running} 项没做（计划 / 记录）` : active.length ? `${active.length} 人在培训` : '', state: running ? 'bad' : active.length ? 'cur' : 'todo',
      help: '上传企业培训计划；每月看一次学徒的培训记录（Berichtsheft）并点「本月记录已检查」（§ 14 Abs. 2 BBiG）；职业学校的时间算工作时间、照付津贴。只安排和培训相关的活。' },
    { label: '考试', sub: exams ? `${exams} 项要报名` : '', state: exams ? 'jam' : 'todo',
      help: '中期考试（或结业考试第一部分）大约在培训期过半；结业考试按 IHK 通知报名（截止日期需确认）。报名后在「更多登记」里填日期。' },
    { label: '结业 / 转正', sub: ending ? `${ending} 人 3 个月内结业` : '', state: ending ? 'cur' : 'todo',
      help: '结业前书面说清楚留不留用（§ 24 BBiG）。留用：在人事档案签新的劳动合同——薪资方式自动改回按小时，时薪按最低工资检查。' },
  ];
}

function Row({ r, canWrite, open, onToggle, onModal, onReport, onSync, onPlan, onOpenPlan, onGenerate, onFile }) {
  const todo = r.checklist.filter(i => i.state === 'bad' || i.state === 'warn');
  const month = ym();
  const reportDone = r.report_checked_months.includes(month);
  const hasSync = r.checklist.some(i => i.key === 'pay');
  return (
    <>
      <tr>
        <td><b>{r.name}</b> <span className="mz-muted">{r.emp_no}</span>
          {r.minor && <> <span className="mj-tag warn">未成年</span></>}{r.status === 'draft' && <> <span className="mj-tag">草稿</span></>}</td>
        <td>{r.occupation}<div className="mz-muted">{r.training_months} 个月 · 入学 {r.entry_year}</div></td>
        <td>{r.training_year ? `第 ${r.training_year} / ${r.training_years} 年` : '未开始'}<div className="mz-muted">{de(r.start_date)} – {de(r.end_date)}</div></td>
        <td style={{ textAlign: 'right' }}>{eur(r.allowance)}<div className="mz-muted">最低 {eur(r.minimum)}</div>
          {r.allowance != null && r.minimum != null && <span className={`mj-tag ${r.allowance >= r.minimum ? 'ok' : 'bad'}`}>{r.allowance >= r.minimum ? '合规' : '低于最低'}</span>}</td>
        <td>{r.trainer_name || <span className="mj-tag bad">未指定</span>}{' '}{r.trainer_name && <span className={`mj-tag ${r.trainer_aevo ? 'ok' : 'bad'}`}>{r.trainer_aevo ? 'AEVO' : '无 AEVO'}</span>}</td>
        <td style={{ maxWidth: 280 }}>{todo.length ? todo.map(i => <span key={i.key} title={`${i.detail}（${i.norm}）`} className={`mj-tag ${STATE[i.state][1]}`} style={{ marginRight: 4, display: 'inline-block', marginBottom: 2 }}>{i.label}</span>)
          : <span className="mj-tag ok">全部完成</span>}
          <div><button className="mz-link" onClick={onToggle}>{open ? '收起清单' : '看清单和说明'}</button></div></td>
        <td style={{ whiteSpace: 'nowrap', textAlign: 'right' }}>
          {canWrite && <>
            <button className="mz-btn mz-btn-s" onClick={() => onModal('ihk')}>{r.ihk_registered_at ? 'IHK ✓' : '登记 IHK'}</button>{' '}
            <label className="mz-btn mz-btn-s" style={{ cursor: 'pointer' }}>{r.has_plan ? '换培训计划' : '上传培训计划'}<input type="file" hidden accept=".pdf,.doc,.docx,.png,.jpg,.jpeg"
              onChange={e => { const f = e.target.files[0]; e.target.value = ''; if (f) onPlan(f); }} /></label>{' '}
            <button className="mz-btn mz-btn-s" disabled={reportDone || r.status !== 'active'} onClick={() => onReport(month, true)}>{reportDone ? '本月记录 ✓' : '本月记录已检查'}</button>{' '}
            <button className="mz-btn mz-btn-s" onClick={() => onModal('edit')}>更多登记</button>
          </>}
        </td>
      </tr>
      {open && (
        <tr><td colSpan={7} style={{ background: 'var(--bg2, #fafafa)' }}>
          <table className="ws-t" style={{ width: '100%' }}><tbody>{r.checklist.map(i => (
            <tr key={i.key}><td style={{ width: 90 }}><span className={`mj-tag ${STATE[i.state][1]}`}>{STATE[i.state][0]}</span></td>
              <td style={{ width: 200 }}><b>{i.label}</b></td><td>{i.detail}</td><td className="mz-muted" style={{ whiteSpace: 'nowrap' }}>{i.norm}</td></tr>))}</tbody></table>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginTop: 8, alignItems: 'center' }}>
            <span className="mz-muted">培训记录已检查的月份：{r.report_checked_months.length ? r.report_checked_months.map(m => `${m.slice(5)}/${m.slice(0, 4)}`).join('、') : '还没有'}</span>
            {canWrite && <ReportMonth r={r} onReport={onReport} />}
            <span className="mz-grow" />
            {r.has_plan && <button className="mz-btn mz-btn-s" onClick={onOpenPlan}>打开培训计划</button>}
            {canWrite && hasSync && <button className="mz-btn mz-btn-s" onClick={onSync}>同步津贴到工资</button>}
            {canWrite && <button className="mz-btn mz-btn-s" onClick={onGenerate}>生成培训合同 Muster</button>}
            {canWrite && <button className="mz-btn mz-btn-s" onClick={onFile}>打开人事档案</button>}
          </div>
          <div className="mz-muted" style={{ marginTop: 6 }}>津贴：{r.allowance_by_year.length ? r.allowance_by_year.map((v, i) => `第 ${(r.first_training_year || 1) + i} 年 ${eur(v)}`).join(' · ') : '—'}
            {r.minimum_by_year && `（法定最低 ${r.minimum_by_year.map(eur).join(' / ')}）`}。工资单按培训年自动取对应金额（Ausbildungsvergütung），不算最低工资差额。</div>
        </td></tr>
      )}
    </>
  );
}

function ReportMonth({ r, onReport }) {
  const [m, setM] = useState(ym(new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)));
  const done = r.report_checked_months.includes(m);
  return (
    <span style={{ display: 'inline-flex', gap: 6, alignItems: 'center' }}>
      <input className="mz-input" type="month" value={m} min={r.start_date?.slice(0, 7)} max={ym()} onChange={e => setM(e.target.value)} style={{ width: 150 }} />
      <button className="mz-btn mz-btn-s" onClick={() => onReport(m, !done)}>{done ? '取消这个月' : '补登这个月已检查'}</button>
    </span>
  );
}

function IhkModal({ row, onClose, onSave }) {
  const [d, setD] = useState(row.ihk_registered_at || today());
  return (
    <Modal title={`IHK 登记 · ${row.name}`} onClose={onClose}
      footer={<><button className="mz-btn" onClick={onClose}>取消</button><button className="mz-btn mz-btn-p" onClick={() => onSave(d || null)}>保存</button></>}>
      <div className="cb-form">
        <label>交给 IHK 申请登记的日期<input className="mz-input" type="date" value={d} max={today()} onChange={e => setD(e.target.value)} /></label>
        <p className="mz-muted cb-wide">签好培训合同后要立即交 IHK（§ 36 BBiG，网上登记或寄合同），并附企业培训计划；未成年人附入职体检证明。IHK 的回执请扫描存进人事档案。</p>
      </div>
    </Modal>
  );
}

const EDIT_FIELDS = [
  ['interim_exam_registered_at', '中期考试报名日期（Zwischenprüfung / 结业考试第一部分）'],
  ['final_exam_registered_at', '结业考试报名日期（Abschlussprüfung）'],
  ['health_exam_initial_at', '未成年人入职体检日期（§ 32 JArbSchG）'],
  ['health_exam_followup_at', '满一年复查体检日期（§ 33 JArbSchG）'],
];

function EditModal({ row, token, onClose, onSave }) {
  const [v, setV] = useState({ trainer_username: row.trainer_username || '', trainer_aevo: row.trainer_aevo,
    ...Object.fromEntries(EDIT_FIELDS.map(([k]) => [k, row[k] || ''])) });
  const save = () => onSave({ ...v, trainer_username: v.trainer_username || null,
    ...Object.fromEntries(EDIT_FIELDS.map(([k]) => [k, v[k] || null])) });
  return (
    <Modal title={`带教 / 考试 / 体检 · ${row.name}`} onClose={onClose}
      footer={<><button className="mz-btn" onClick={onClose}>取消</button><button className="mz-btn mz-btn-p" onClick={save}>保存</button></>}>
      <div className="cb-form">
        <label className="cb-wide">带教人（选一位在职同事）
          <UserPicker token={token} single value={v.trainer_username ? [v.trainer_username] : []} onChange={x => setV(p => ({ ...p, trainer_username: x[0] || '' }))} placeholder="输入姓名" /></label>
        <label className="cb-wide" style={{ flexDirection: 'row', alignItems: 'center', gap: 8 }}>
          <input type="checkbox" checked={!!v.trainer_aevo} onChange={e => setV(p => ({ ...p, trainer_aevo: e.target.checked }))} />
          带教人已通过 IHK 的 AEVO 带教资格考试（证书扫描存进他的档案）</label>
        {EDIT_FIELDS.filter(([k]) => row.minor || !k.startsWith('health')).map(([k, l]) => (
          <label key={k}>{l}<input className="mz-input" type="date" max={today()} value={v[k]} onChange={e => setV(p => ({ ...p, [k]: e.target.value }))} /></label>
        ))}
        <p className="mz-muted cb-wide">这些是过程记录，不改合同条款；改津贴、培训期、工时请在人事档案里「修订合同」（系统会重新检查）。</p>
      </div>
    </Modal>
  );
}

function MavModal({ table, token, toast, onClose, onSaved }) {
  const [rows, setRows] = useState(Object.entries(table).map(([y, v]) => ({ year: y, values: v.map(String) })));
  const [year, setYear] = useState(String(Math.max(...Object.keys(table).map(Number), new Date().getFullYear()) + 1));
  const [first, setFirst] = useState('');
  const add = () => {
    const f = Number(first);
    if (!year || !f) return toast('填入学年份和第 1 年金额', 'err');
    const r = x => String(Math.floor(x + 0.5));
    setRows(p => [...p.filter(x => x.year !== year), { year, values: [r(f), r(f * 1.18), r(f * 1.35), r(f * 1.40)] }].sort((a, b) => a.year.localeCompare(b.year)));
    setFirst('');
  };
  const save = async () => {
    try {
      await api(`${A}/mav`, { method: 'PUT', token, body: { table: Object.fromEntries(rows.map(x => [x.year, x.values.map(Number)])) } });
      toast('最低津贴表已保存', 'ok'); onSaved();
    } catch (e) { toast(e.message, 'err'); }
  };
  return (
    <Modal title="法定最低津贴表（管理员）" onClose={onClose} wide
      footer={<><button className="mz-btn" onClick={onClose}>取消</button><button className="mz-btn mz-btn-p" onClick={save}>保存</button></>}>
      <p className="mz-muted" style={{ marginTop: 0 }}>数字以 BIBB / 联邦法律公报公布的为准（§ 17 Abs. 2 BBiG）。加新的一年：填第 1 年金额，第 2–4 年按 +18 / +35 / +40 % 自动算（可再改）。</p>
      <table className="ws-t" style={{ width: '100%' }}>
        <thead><tr><th>入学年份</th>{[1, 2, 3, 4].map(i => <th key={i}>第 {i} 年 €</th>)}<th /></tr></thead>
        <tbody>{rows.map((x, ri) => (
          <tr key={x.year}><td>{x.year}</td>
            {x.values.map((val, i) => <td key={i}><input className="mz-input" type="number" value={val} style={{ width: 90 }}
              onChange={e => setRows(p => p.map((y, j) => (j === ri ? { ...y, values: y.values.map((z, k) => (k === i ? e.target.value : z)) } : y)))} /></td>)}
            <td><button className="mz-link" onClick={() => setRows(p => p.filter((_, j) => j !== ri))}>删除</button></td></tr>))}</tbody>
      </table>
      <div style={{ display: 'flex', gap: 8, marginTop: 10, alignItems: 'center' }}>
        <input className="mz-input" type="number" value={year} onChange={e => setYear(e.target.value)} style={{ width: 110 }} placeholder="入学年份" />
        <input className="mz-input" type="number" value={first} onChange={e => setFirst(e.target.value)} style={{ width: 140 }} placeholder="第 1 年 €" />
        <button className="mz-btn mz-btn-s" onClick={add}>加这一年</button>
      </div>
    </Modal>
  );
}
