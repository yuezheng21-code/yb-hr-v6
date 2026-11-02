import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';
import { openFile } from './PersonnelFile.jsx';

const S = '/api/v1/skills';
const de = d => (d ? new Date(d).toLocaleDateString('de-DE') : '—');
const today = () => new Date().toISOString().slice(0, 10);
const STATE = {
  valid: ['有效', 'ok'], expiring: ['快到期', 'warn'], expired: ['已过期', 'bad'], no_certificate: ['缺证书', 'bad'],
  not_yet_valid: ['未生效', 'warn'], missing: ['没有', ''], superseded: ['已被取代', ''], revoked: ['已撤销', 'bad'],
};
const MODEL = { aueg: '派遣 AÜG（Rental 579）', werkvertrag: '承揽 Werkvertrag（Yuan Bo）', dienstvertrag: '服务 Dienstvertrag（CDW）' };

async function upload(path, file, token) {
  const fd = new FormData(); fd.append('file', file);
  const r = await fetch(path, { method: 'POST', body: fd, credentials: 'same-origin', headers: token ? { Authorization: 'Bearer ' + token } : {} });
  const out = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof out.detail === 'string' ? out.detail : (out.detail?.message || '上传失败'));
  return out;
}

/** 技能与资质：技能目录 → 给员工评定 → 绑定作业 / 工作包 → 派工自动检查 → 到期复训。派工时系统按这里的数据硬拦截。 */
export default function Skills({ token, user }) {
  const toast = useToast();
  const navigate = useNavigate();
  const [tab, setTab] = useState('matrix');
  const [matrix, setMatrix] = useState(null);
  const [catalogue, setCatalogue] = useState([]);
  const [reqs, setReqs] = useState([]);
  const [expiring, setExpiring] = useState([]);
  const [opts, setOpts] = useState(null);
  const [filter, setFilter] = useState({ warehouse_code: '', family: '', search: '' });
  const [cell, setCell] = useState(null);        // { employee, skill }
  const [skillEdit, setSkillEdit] = useState(null);

  const loadMatrix = (f = filter) => {
    const qs = new URLSearchParams(Object.entries(f).filter(([, v]) => v)).toString();
    return api(`${S}/matrix${qs ? '?' + qs : ''}`, { token }).then(setMatrix).catch(e => toast(e.message, 'err'));
  };
  const loadAll = () => Promise.all([
    loadMatrix(),
    api(`${S}/catalogue?include_inactive=true`, { token }).then(setCatalogue),
    api(`${S}/requirements`, { token }).then(setReqs),
    api(`${S}/expiring?days=30`, { token }).then(setExpiring),
  ]).catch(e => toast(e.message, 'err'));
  useEffect(() => {
    loadAll();
    api(`${S}/options`, { token }).then(setOpts).catch(() => {});
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  if (!matrix || !opts) return <Loading />;
  const canWrite = matrix.can_write;
  const canReq = matrix.can_edit_requirements;
  const assessed = matrix.employees.reduce((a, e) => a + Object.keys(e.cells).length, 0);
  const expired = expiring.filter(r => r.expired).length;
  const soon = expiring.filter(r => !r.expired).length;
  const badCells = matrix.employees.reduce((a, e) => a + Object.values(e.cells).filter(c => ['expired', 'no_certificate'].includes(c.state)).length, 0);

  const steps = [
    { label: '技能目录', sub: `${catalogue.filter(s => s.is_active).length} 项`, state: catalogue.some(s => s.is_active) ? 'done' : 'cur',
      help: '先确定要管哪些技能和法定角色（如叉车、EuP、EFK、锂电池）。初始目录来自《逆向处理与售后维修专项方案》5.1，可以改名称和有效期，代码不能改。', onClick: () => setTab('catalogue') },
    { label: '给员工评定', sub: `${assessed} 条有效评定`, state: assessed ? 'done' : 'cur',
      help: '在矩阵里点格子：选等级（L1 在训 / L2 合格 / L3 带教放行）、有效期、评估人；要证书的技能一定要上传证书，否则派工不认。', onClick: () => setTab('matrix') },
    { label: '绑定作业 / 工作包', sub: `${reqs.length} 条要求`, state: reqs.length ? 'done' : assessed ? 'cur' : 'todo',
      help: '在「作业要求」里规定：哪个作业类型或工作包要哪项技能、至少几级。SOP 的绑定在「SOP 库」里做。', onClick: () => setTab('requirements') },
    { label: '派工自动检查', sub: reqs.length ? '已生效' : '还没有要求', state: reqs.length ? 'done' : 'todo',
      help: '现场派工、组长开工、工人自己开工时，系统自动检查技能、等级、有效期、证书和 SOP 确认；不合格直接拒绝并说明原因，30 天内到期只提醒。' },
    { label: '到期复训', sub: expired ? `${expired} 条已过期` : soon ? `${soon} 条 30 天内到期` : '没有到期', state: badCells || expired ? 'bad' : soon ? 'jam' : 'done',
      help: '过期的人派不了工。安排复训 / 复评后在矩阵里录新的评定（旧的自动留作历史）。', onClick: () => setTab('expiring') },
  ];

  const setF = (k, v) => { const f = { ...filter, [k]: v }; setFilter(f); loadMatrix(f); };
  const delReq = async (r) => {
    if (!window.confirm(`删除要求：${r.package_no || ''} ${r.operation_name || ''} 需要 ${r.skill_name} ≥ L${r.min_level}？`)) return;
    try { await api(`${S}/requirements/${r.id}`, { method: 'DELETE', token }); toast('已删除', 'ok'); loadAll(); } catch (e) { toast(e.message, 'err'); }
  };

  return (
    <div className="mz">
      <div className="mz-head">
        <div><div className="mz-title">技能与资质</div>
          <div className="mz-sub">谁会做什么、做到几级、证书到哪天。派工时系统按这里硬拦截：没资质、等级不够、过期、缺证书或没确认绑定的 SOP，都派不了。</div></div>
        <div className="mz-actions">
          <button className="mz-btn" onClick={() => navigate('/sop')}>SOP 库</button>
          <button className="mz-btn" onClick={() => navigate('/research?doc=reverse_repair')}>专项方案</button>
        </div>
      </div>
      <ProcessGuide title="资质流程" page="技能与资质" path="/skills" token={token} steps={steps}
        facts={{ 技能数: catalogue.length, 有效评定: assessed, 作业要求: reqs.length, 已过期: expired, '30天内到期': soon }}
        warnings={expiring.slice(0, 10).map(r => `${r.name}：${r.skill_name} ${r.expired ? '已过期' : `还有 ${r.days_left} 天到期`}`)} />

      <div className="mz-seg" style={{ marginTop: 14 }}>
        {[['matrix', '人员 × 技能'], ['expiring', `到期（${expiring.length}）`], ['requirements', `作业要求（${reqs.length}）`], ['catalogue', '技能目录']].map(([k, l]) =>
          <button key={k} className={tab === k ? 'on' : ''} onClick={() => setTab(k)}>{l}</button>)}
      </div>

      {tab === 'matrix' && <div className="mz-card" style={{ marginTop: 10 }}>
        <div className="mz-actions" style={{ flexWrap: 'wrap', marginBottom: 10 }}>
          <select className="mz-select" value={filter.warehouse_code} onChange={e => setF('warehouse_code', e.target.value)}>
            <option value="">全部仓库</option>{opts.warehouses.map(w => <option key={w.code} value={w.code}>{w.code} {w.name}</option>)}
          </select>
          <select className="mz-select" value={filter.family} onChange={e => setF('family', e.target.value)}>
            <option value="">全部技能族</option>{opts.families.map(f => <option key={f.key} value={f.key}>{f.label}</option>)}
          </select>
          <input className="mz-input" placeholder="姓名 / 工号" value={filter.search} onChange={e => setFilter({ ...filter, search: e.target.value })}
            onKeyDown={e => { if (e.key === 'Enter') loadMatrix(); }} style={{ width: 140 }} />
          <span className="mz-grow" />
          <span className="mz-muted"><span className="mj-tag ok">L2</span> 有效 · <span className="mj-tag warn">L2</span> 30 天内到期 / 未生效 · <span className="mj-tag bad">L2</span> 过期或缺证书 · — 没有</span>
        </div>
        {!matrix.employees.length ? <div className="mz-empty">你的范围内还没有在职员工。</div> : (
          <div className="mz-scroll"><table className="ws-t" style={{ minWidth: '100%' }}>
            <thead><tr><th style={{ position: 'sticky', left: 0, background: 'var(--bg)' }}>员工</th>
              {matrix.skills.map(s => <th key={s.id} title={`${s.name}${s.requires_certificate ? '（要证书）' : ''}${s.legal_note ? '\n' + s.legal_note : ''}`}
                style={{ whiteSpace: 'nowrap', fontSize: 11, maxWidth: 90, overflow: 'hidden', textOverflow: 'ellipsis' }}>{s.name.replace(/（.*）/, '')}</th>)}</tr></thead>
            <tbody>{matrix.employees.map(e => <tr key={e.id}>
              <td style={{ position: 'sticky', left: 0, background: 'var(--bg)', whiteSpace: 'nowrap' }}>{e.name} <span className="mz-muted">{e.emp_no}</span>
                {!e.has_account && <span className="mz-muted" title="没有系统账号：SOP 要由组长录入纸面签字"> · 无账号</span>}</td>
              {matrix.skills.map(s => {
                const c = e.cells[String(s.id)];
                const st = c ? (c.expiring ? 'expiring' : c.state) : 'missing';
                return <td key={s.id} style={{ textAlign: 'center', cursor: 'pointer' }} title={c ? `${STATE[st]?.[0]}${c.valid_until ? ' · 到 ' + de(c.valid_until) : ''}` : '没有评定，点击评定'}
                  onClick={() => setCell({ employee: e, skill: s })}>
                  {c ? <span className={`mj-tag ${STATE[st]?.[1] || ''}`}>L{c.level}</span> : <span className="mz-muted">—</span>}
                </td>;
              })}
            </tr>)}</tbody>
          </table></div>
        )}
        <p className="mz-muted" style={{ margin: '8px 0 0' }}>L0 没培训 · L1 在训（只能在 L3 身边做，100 % 复检）· L2 合格（独立做）· L3 熟练 / 带教 / 放行。法定角色（EuP、EFK、叉车委托、锂电池）只有「有 / 没有」，并且必须有证书或书面任命。</p>
      </div>}

      {tab === 'expiring' && <div className="mz-card" style={{ marginTop: 10 }}>
        <div className="mz-actions" style={{ marginBottom: 8 }}><b>30 天内到期和最近 90 天已过期</b><span className="mz-grow" />
          {canWrite && <button className="mz-btn mz-btn-s" onClick={async () => {
            try { const r = await api(`${S}/expiring/notify`, { method: 'POST', token }); toast(r.sent ? `已提醒人事 ${r.sent} 条` : '都已经提醒过了', 'ok'); loadAll(); }
            catch (e) { toast(e.message, 'err'); }
          }}>提醒人事</button>}</div>
        {!expiring.length ? <div className="mz-empty">没有快到期或已过期的评定。</div> : (
          <table className="ws-t" style={{ width: '100%' }}>
            <thead><tr><th>员工</th><th>技能</th><th>等级</th><th>有效到</th><th>状态</th><th /></tr></thead>
            <tbody>{expiring.map(r => <tr key={r.employee_skill_id}>
              <td>{r.name} <span className="mz-muted">{r.emp_no}</span></td><td>{r.skill_name}</td><td>L{r.level}</td><td>{de(r.valid_until)}</td>
              <td>{r.expired ? <span className="mj-tag bad">已过期 {-r.days_left} 天，派不了工</span> : <span className="mj-tag warn">还有 {r.days_left} 天</span>}{r.notified && <span className="mz-muted"> · 已提醒</span>}</td>
              <td>{canWrite && <button className="mz-btn mz-btn-s" onClick={() => {
                const e = matrix.employees.find(x => x.id === r.employee_id); const s = matrix.skills.find(x => x.id === r.skill_id) || catalogue.find(x => x.id === r.skill_id);
                if (e && s) setCell({ employee: e, skill: s }); else toast('先在矩阵里清空筛选条件', 'err');
              }}>录复训结果</button>}</td>
            </tr>)}</tbody>
          </table>)}
      </div>}

      {tab === 'requirements' && <Requirements reqs={reqs} catalogue={catalogue.filter(s => s.is_active)} opts={opts} canEdit={canReq} token={token}
        onChanged={loadAll} onDelete={delReq} />}

      {tab === 'catalogue' && <div className="mz-card" style={{ marginTop: 10 }}>
        <div className="mz-actions" style={{ marginBottom: 8 }}><b>技能目录（{catalogue.length}）</b><span className="mz-grow" />
          {canWrite && <button className="mz-btn mz-btn-s" onClick={async () => {
            try { const r = await api(`${S}/catalogue/seed`, { method: 'POST', token }); toast(r.added ? `补上了 ${r.added} 项` : '初始目录已经齐全', 'ok'); loadAll(); }
            catch (e) { toast(e.message, 'err'); }
          }}>补齐初始目录</button>}
          {canWrite && <button className="mz-btn mz-btn-s mz-btn-p" onClick={() => setSkillEdit({ code: '', name: '', family: 'other', max_level: 3, requires_certificate: false, validity_months: '', legal_note: '', description: '', is_active: true, sort_order: 100 })}>新建技能</button>}
        </div>
        <div style={{ overflowX: 'auto' }}><table className="ws-t" style={{ width: '100%' }}>
          <thead><tr><th>代码</th><th>名称</th><th>技能族</th><th>等级</th><th>证书</th><th>有效期</th><th>依据（原文）</th><th>人数</th><th /></tr></thead>
          <tbody>{catalogue.map(s => <tr key={s.id} style={{ opacity: s.is_active ? 1 : 0.5 }}>
            <td className="mz-num">{s.code}</td><td>{s.name}{!s.is_active && ' （停用）'}</td><td>{s.family_label}</td>
            <td>{s.max_level === 1 ? '有 / 没有' : `L0–L${s.max_level}`}</td><td>{s.requires_certificate ? '必须' : '—'}</td>
            <td>{s.validity_months ? `${s.validity_months} 个月` : '不限'}</td><td className="mz-muted" style={{ maxWidth: 320, minWidth: 200, whiteSpace: 'normal', lineHeight: 1.5 }}>{s.legal_note || '—'}</td>
            <td>{s.holders}</td><td>{canWrite && <button className="mz-btn mz-btn-s" onClick={() => setSkillEdit({ ...s, validity_months: s.validity_months || '' })}>编辑</button>}</td>
          </tr>)}</tbody>
        </table></div>
        <p className="mz-muted" style={{ margin: '8px 0 0' }}>「依据」只照抄方案原文，不是法律意见；标「需确认」的请找 Fachkraft für Arbeitssicherheit / 律师核对。</p>
      </div>}

      {cell && <AssessModal cell={cell} token={token} user={user} canWrite={canWrite} onClose={() => setCell(null)}
        onSaved={() => { loadAll(); }} />}
      {skillEdit && <SkillModal init={skillEdit} opts={opts} token={token} onClose={() => setSkillEdit(null)} onSaved={() => { setSkillEdit(null); loadAll(); }} />}
    </div>
  );
}

function Requirements({ reqs, catalogue, opts, canEdit, token, onChanged, onDelete }) {
  const toast = useToast();
  const [f, setF] = useState({ skill_id: '', min_level: 2, operation_type_id: '', work_package_id: '', notes: '' });
  const skill = catalogue.find(s => String(s.id) === String(f.skill_id));
  const add = async () => {
    if (!f.skill_id) return toast('先选技能', 'err');
    if (!f.operation_type_id && !f.work_package_id) return toast('选作业类型或工作包（也可以两个都选）', 'err');
    try {
      await api(`${S}/requirements`, { method: 'POST', token, body: { skill_id: Number(f.skill_id), min_level: Math.min(Number(f.min_level), skill?.max_level || 3),
        operation_type_id: f.operation_type_id ? Number(f.operation_type_id) : null, work_package_id: f.work_package_id ? Number(f.work_package_id) : null, notes: f.notes || null } });
      toast('要求已生效：以后派工自动检查', 'ok'); setF({ ...f, notes: '' }); onChanged();
    } catch (e) { toast(e.message, 'err'); }
  };
  const change = async (r, level) => {
    try { await api(`${S}/requirements/${r.id}`, { method: 'PUT', token, body: { skill_id: r.skill_id, min_level: Number(level), operation_type_id: r.operation_type_id, work_package_id: r.work_package_id, notes: r.notes } }); onChanged(); }
    catch (e) { toast(e.message, 'err'); }
  };
  return <div className="mz-card" style={{ marginTop: 10 }}>
    <b>作业要求：派到这类活的人必须有</b>
    <p className="mz-muted" style={{ margin: '4px 0 10px' }}>作业类型的要求和工作包的要求叠加，取更高的等级。两个都选 = 只对这个工作包里的这类作业生效。</p>
    {canEdit && <div className="mz-actions" style={{ flexWrap: 'wrap', marginBottom: 12 }}>
      <select className="mz-select" value={f.skill_id} onChange={e => setF({ ...f, skill_id: e.target.value })}>
        <option value="">选技能…</option>{catalogue.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}
      </select>
      <select className="mz-select" value={f.min_level} onChange={e => setF({ ...f, min_level: e.target.value })}>
        {[1, 2, 3].filter(l => !skill || l <= skill.max_level).map(l => <option key={l} value={l}>至少 L{l}</option>)}
      </select>
      <select className="mz-select" value={f.operation_type_id} onChange={e => setF({ ...f, operation_type_id: e.target.value })}>
        <option value="">（任何作业类型）</option>{opts.operation_types.map(o => <option key={o.id} value={o.id}>{o.code} {o.name}</option>)}
      </select>
      <select className="mz-select" value={f.work_package_id} onChange={e => setF({ ...f, work_package_id: e.target.value })}>
        <option value="">（任何工作包）</option>{opts.work_packages.map(p => <option key={p.id} value={p.id}>{p.package_no} {p.name} · {MODEL[p.delivery_model] || p.delivery_model}</option>)}
      </select>
      <input className="mz-input" placeholder="备注（可选）" value={f.notes} onChange={e => setF({ ...f, notes: e.target.value })} style={{ width: 160 }} />
      <button className="mz-btn mz-btn-p" onClick={add}>添加要求</button>
    </div>}
    {!reqs.length ? <div className="mz-empty">还没有要求：现在派工只检查驻场编制，不检查技能。</div> : (
      <table className="ws-t" style={{ width: '100%' }}>
        <thead><tr><th>作业类型</th><th>工作包</th><th>技能</th><th>最低等级</th><th>备注</th><th /></tr></thead>
        <tbody>{reqs.map(r => <tr key={r.id}>
          <td>{r.operation_name ? `${r.operation_code} ${r.operation_name}` : <span className="mz-muted">任何</span>}</td>
          <td>{r.package_no ? `${r.package_no} ${r.package_name}` : <span className="mz-muted">任何</span>}</td>
          <td>{r.skill_name}</td>
          <td>{canEdit ? <select className="mz-select" value={r.min_level} onChange={e => change(r, e.target.value)}>
            {[1, 2, 3].filter(l => l <= (catalogue.find(s => s.id === r.skill_id)?.max_level || 3)).map(l => <option key={l} value={l}>L{l}</option>)}</select> : `L${r.min_level}`}</td>
          <td className="mz-muted">{r.notes || ''}</td>
          <td>{canEdit && <button className="mz-btn mz-btn-s" onClick={() => onDelete(r)}>删除</button>}</td>
        </tr>)}</tbody>
      </table>)}
  </div>;
}

function AssessModal({ cell, token, user, canWrite, onClose, onSaved }) {
  const toast = useToast();
  const { employee, skill } = cell;
  const [hist, setHist] = useState(null);
  const [file, setFile] = useState(null);
  const [busy, setBusy] = useState(false);
  const [f, setF] = useState({ level: Math.min(2, skill.max_level), valid_from: today(), valid_until: '', assessed_by: user?.display_name || '', notes: '' });
  const load = () => api(`${S}/employees/${employee.id}`, { token }).then(d => setHist(d.skills.filter(s => s.skill_id === skill.id))).catch(e => toast(e.message, 'err'));
  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const current = useMemo(() => (hist || []).find(h => h.status === 'active'), [hist]);
  const save = async () => {
    if (!f.assessed_by.trim()) return toast('请写评估人', 'err');
    if (skill.requires_certificate && !file && !window.confirm('这项技能要证书。不上传证书，派工时系统不认。仍然先保存吗？')) return;
    setBusy(true);
    try {
      const es = await api(`${S}/employee-skills`, { method: 'POST', token, body: { employee_id: employee.id, skill_id: skill.id, level: Number(f.level),
        valid_from: f.valid_from || null, valid_until: f.valid_until || null, assessed_by: f.assessed_by.trim(), notes: f.notes || null } });
      if (file) await upload(`${S}/employee-skills/${es.id}/evidence`, file, token);
      toast('评定已保存，派工检查立即按新结果执行', 'ok'); onSaved(); onClose();
    } catch (e) { toast(e.message, 'err'); }
    setBusy(false);
  };
  const revoke = async () => {
    const reason = window.prompt('撤销原因（例如：严重质量问题、证书被收回）');
    if (!reason || reason.trim().length < 2) return;
    try { await api(`${S}/employee-skills/${current.id}/revoke`, { method: 'POST', token, body: { reason: reason.trim() } }); toast('已撤销：这个人现在派不了需要这项技能的活', 'ok'); onSaved(); load(); }
    catch (e) { toast(e.message, 'err'); }
  };
  const addCert = async (x) => {
    try { await upload(`${S}/employee-skills/${current.id}/evidence`, x, token); toast('证书已上传，也存进了人事档案', 'ok'); onSaved(); load(); }
    catch (e) { toast(e.message, 'err'); }
  };
  return <Modal title={`${employee.name}（${employee.emp_no}）· ${skill.name}`} onClose={onClose} wide
    footer={canWrite ? <><button className="mz-btn" onClick={onClose}>取消</button><button className="mz-btn mz-btn-p" disabled={busy} onClick={save}>{busy ? '保存中…' : '保存评定'}</button></> : <button className="mz-btn" onClick={onClose}>关闭</button>}>
    {skill.legal_note && <div className="mz-hint" style={{ marginBottom: 10 }}>依据（方案原文）：{skill.legal_note}</div>}
    <div style={{ marginBottom: 10 }}>
      <b>当前</b>：{!hist ? '…' : current ? <>
        <span className={`mj-tag ${STATE[current.expiring ? 'expiring' : current.state]?.[1] || ''}`}>L{current.level} · {STATE[current.expiring ? 'expiring' : current.state]?.[0]}</span>
        {' '}{de(current.valid_from)} – {current.valid_until ? de(current.valid_until) : '不限'} · 评估人 {current.assessed_by}
        {current.has_evidence ? <button className="mz-link" onClick={() => openFile(`${S}/employee-skills/${current.id}/evidence`, token).catch(e => toast(e.message, 'err'))}> 查看证书</button>
          : skill.requires_certificate ? <span style={{ color: 'var(--bad)' }}> · 缺证书</span> : null}
        {canWrite && !current.has_evidence && <label className="mz-link" style={{ marginLeft: 8 }}>上传证书<input type="file" hidden onChange={e => e.target.files[0] && addCert(e.target.files[0])} /></label>}
        {canWrite && <button className="mz-link" style={{ marginLeft: 8, color: 'var(--bad)' }} onClick={revoke}>撤销</button>}
      </> : <span className="mz-muted">没有评定</span>}
    </div>
    {canWrite && <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
      <div className="mz-field"><label>等级 *</label><select className="mz-select" value={f.level} onChange={e => setF({ ...f, level: e.target.value })}>
        {(skill.max_level === 1 ? [[1, '有（证书 / 任命有效）'], [0, '没有']] : [[0, 'L0 没培训'], [1, 'L1 在训'], [2, 'L2 合格'], [3, 'L3 熟练 / 带教 / 放行']].filter(([l]) => l <= skill.max_level))
          .map(([l, t]) => <option key={l} value={l}>{t}</option>)}</select></div>
      <div className="mz-field"><label>评估人 *（不能是本人）</label><input className="mz-input" value={f.assessed_by} onChange={e => setF({ ...f, assessed_by: e.target.value })} /></div>
      <div className="mz-field"><label>有效从</label><input className="mz-input" type="date" value={f.valid_from} onChange={e => setF({ ...f, valid_from: e.target.value })} /></div>
      <div className="mz-field"><label>有效到{skill.validity_months ? `（留空 = ${skill.validity_months} 个月后）` : '（留空 = 不限）'}</label>
        <input className="mz-input" type="date" value={f.valid_until} onChange={e => setF({ ...f, valid_until: e.target.value })} /></div>
      <div className="mz-field" style={{ gridColumn: '1 / -1' }}><label>{skill.requires_certificate ? '证书 / 书面任命 *（没有就派不了工）' : '评估记录 / 证书（可选）'}</label>
        <input className="mz-input" type="file" style={{ height: 'auto', padding: 8 }} onChange={e => setFile(e.target.files[0] || null)} /></div>
      <div className="mz-field" style={{ gridColumn: '1 / -1' }}><label>备注（实操样件、SOP 版本、结果）</label><input className="mz-input" value={f.notes} onChange={e => setF({ ...f, notes: e.target.value })} /></div>
    </div>}
    {!canWrite && <div className="mz-muted">评定由人事录入；你可以在这里查看。</div>}
    {hist && hist.length > 1 && <><b style={{ display: 'block', marginTop: 12 }}>历史</b>
      <table className="ws-t" style={{ width: '100%' }}><tbody>{hist.filter(h => h.status !== 'active').map(h => <tr key={h.id}>
        <td>L{h.level}</td><td>{de(h.valid_from)} – {h.valid_until ? de(h.valid_until) : '不限'}</td><td>{h.assessed_by}</td>
        <td><span className="mj-tag">{STATE[h.status]?.[0] || h.status}</span>{h.revoke_reason ? ` ${h.revoke_reason}` : ''}</td></tr>)}</tbody></table></>}
  </Modal>;
}

function SkillModal({ init, opts, token, onClose, onSaved }) {
  const toast = useToast();
  const [f, setF] = useState(init);
  const set = (k, v) => setF(x => ({ ...x, [k]: v }));
  const save = async () => {
    if (!f.code.trim() || !f.name.trim()) return toast('代码和名称必填', 'err');
    try {
      const body = { ...f, code: f.code.trim(), validity_months: f.validity_months ? Number(f.validity_months) : null, max_level: Number(f.max_level), sort_order: Number(f.sort_order) || 100 };
      await api(f.id ? `${S}/catalogue/${f.id}` : `${S}/catalogue`, { method: f.id ? 'PUT' : 'POST', token, body });
      toast('已保存', 'ok'); onSaved();
    } catch (e) { toast(e.message, 'err'); }
  };
  return <Modal title={f.id ? `编辑技能 ${f.code}` : '新建技能'} onClose={onClose}
    footer={<><button className="mz-btn" onClick={onClose}>取消</button><button className="mz-btn mz-btn-p" onClick={save}>保存</button></>}>
    <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
      <div className="mz-field"><label>代码 *（建好后不能改）</label><input className="mz-input" disabled={!!f.id} value={f.code} onChange={e => set('code', e.target.value.toUpperCase())} placeholder="例如 RET_RECEIVE" /></div>
      <div className="mz-field"><label>名称 *</label><input className="mz-input" value={f.name} onChange={e => set('name', e.target.value)} /></div>
      <div className="mz-field"><label>技能族</label><select className="mz-select" value={f.family} onChange={e => set('family', e.target.value)}>{opts.families.map(x => <option key={x.key} value={x.key}>{x.label}</option>)}</select></div>
      <div className="mz-field"><label>等级</label><select className="mz-select" value={f.max_level} onChange={e => set('max_level', e.target.value)}>
        <option value={3}>L0–L3（技能）</option><option value={1}>有 / 没有（法定角色、证书）</option></select></div>
      <div className="mz-field"><label>有效期（月，留空 = 不限）</label><input className="mz-input" type="number" min="1" value={f.validity_months} onChange={e => set('validity_months', e.target.value)} /></div>
      <label className="mz-switch" style={{ alignSelf: 'end' }}>必须有证书 / 书面任命<input type="checkbox" checked={!!f.requires_certificate} onChange={e => set('requires_certificate', e.target.checked)} /></label>
      <div className="mz-field" style={{ gridColumn: '1 / -1' }}><label>依据（照抄来源，不写自己的法律判断）</label><input className="mz-input" value={f.legal_note || ''} onChange={e => set('legal_note', e.target.value)} /></div>
      <div className="mz-field" style={{ gridColumn: '1 / -1' }}><label>说明（包含哪些活、L2 的条件）</label><input className="mz-input" value={f.description || ''} onChange={e => set('description', e.target.value)} /></div>
      {f.id && <label className="mz-switch">启用<input type="checkbox" checked={!!f.is_active} onChange={e => set('is_active', e.target.checked)} /></label>}
    </div>
  </Modal>;
}
