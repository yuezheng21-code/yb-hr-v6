import { useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Modal } from './Modal.jsx';
import ProcessGuide from './ProcessGuide.jsx';

// 工单映射 of one client-warehouse WMS (design 3.4): (外部系统 + 单据类型 + 货主 + 作业类型) → 工作包 + 作业代码.
// Kept here because the work packages are here; the WMS pulls it with the 下发通道 (P0-8) about once a minute.
const MODEL_TAG = { werkvertrag: ['承揽', ''], dienstvertrag: ['服务合同', ''], aueg: ['派遣', 'warn'] };
const DOC_TYPES = ['return', 'rma', 'asn', 'outbound', 'pick', 'repair', 'relabel', 'vas', 'destruction', 'count'];
const EMPTY = { external_system_code: '', external_doc_type: '', owner_code: '', task_type: '', work_package_id: '', operation_type_id: '',
  daily_capacity: 0, capacity_unit: 'orders', release_target: 'auto', evidence: '', active: true, notes: '' };
const RULE = '合同模式跟着工作包走（承揽 / 服务合同 / 派遣），这里改不了。承揽和服务合同工作包上，仓库方文件里指定的工号一律忽略并记日志，派谁由我方调度员决定；只有派遣（Rental 579）工作包保留客户指定的人。';

const ago = iso => {
  if (!iso) return null;
  const min = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  return min < 1 ? '刚刚' : min < 60 ? `${min} 分钟前` : min < 1440 ? `${Math.round(min / 60)} 小时前` : `${Math.round(min / 1440)} 天前`;
};
const evidenceText = list => (list || []).map(e => `${e.type}:${e.count}`).join(', ');
const parseEvidence = text => (text || '').split(/[,，;；]+/).map(s => s.trim()).filter(Boolean).map(part => {
  const [type, count] = part.split(':');
  return { type: type.trim(), count: Math.max(1, parseInt(count, 10) || 1) };
});

export default function WmsOrderMappings({ inst, token, onClose }) {
  const toast = useToast();
  const [data, setData] = useState(null);
  const [form, setForm] = useState(null);
  const [preview, setPreview] = useState(null);
  const [showOff, setShowOff] = useState(false);
  const base = `/api/v1/wms/instances/${inst.id}`;

  const load = () => api(`${base}/order-mappings?include_inactive=${showOff ? 'true' : 'false'}`, { token }).then(setData)
    .catch(e => { toast(e.message, 'err'); onClose(); });
  useEffect(() => { load(); }, [showOff]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!data) return <Modal wide title={`工单映射 · ${inst.name}`} onClose={onClose}><div className="tm">加载中…</div></Modal>;
  const { rows, options: o, instance } = data;
  const sent = rows.filter(r => r.sent).length;
  const notSent = rows.filter(r => r.active && !r.sent);
  const pulledAgo = ago(instance.downlink_pulled_at);
  const pulledFresh = instance.downlink_pulled_at && Date.now() - new Date(instance.downlink_pulled_at).getTime() < 15 * 60000;

  const steps = [
    { label: '对接 WMS', sub: instance.paired ? '已生成对接码' : '还没有对接码', state: instance.paired ? 'done' : 'cur',
      help: '在卡片上点「生成对接码」，粘贴到该 WMS 的「系统设置 → 对接 HR 系统」。下发通道用的就是这把推送密钥，不用另外配置。' },
    { label: '填映射', sub: `${sent} 条已下发${notSent.length ? ` · ${notSent.length} 条未下发` : ''}`,
      state: notSent.length ? 'bad' : rows.length ? 'done' : 'cur',
      help: '每一类仓库方单据填一条：单据类型 + 作业类型（可加外部系统代码、货主）→ 工作包 + 作业代码。工作包是草稿、已结束或已到期的不会下发；先在「工作包与价格」里把工作包设为生效。' },
    { label: 'WMS 拉取', sub: pulledAgo ? `最近 ${pulledAgo}` : '还没拉过', state: !instance.paired ? 'todo' : pulledFresh ? 'done' : pulledAgo ? 'jam' : 'cur',
      help: 'WMS 大约每分钟来拉一次（工作包、映射、资质快照、派工名单）。超过 15 分钟没来：检查 WMS 是否在线、对接码是否还有效（重新生成会让旧码失效）。WMS 那边超过 6 小时（可设置）拿不到快照，就会停接需要资质的任务。' },
    { label: '工单对上工作包', sub: sent ? '自动' : '等映射', state: sent && pulledFresh ? 'done' : 'todo',
      help: 'WMS 收到映射后，待映射的工单自动变成待接单；之后接单、放行、派工都按这个工作包的价格、SLA 和资质要求走。' },
  ];

  const edit = r => setForm(r ? { ...EMPTY, ...r, external_system_code: r.external_system_code || '', owner_code: r.owner_code || '',
    operation_type_id: r.operation_type_id || '', evidence: evidenceText(r.required_evidence), notes: r.notes || '' } : { ...EMPTY });
  const save = async () => {
    if (!form.work_package_id) { toast('请选工作包', 'err'); return; }
    const body = { external_system_code: form.external_system_code.trim() || null, external_doc_type: form.external_doc_type.trim(),
      owner_code: form.owner_code.trim() || null, task_type: form.task_type, work_package_id: Number(form.work_package_id),
      operation_type_id: form.operation_type_id ? Number(form.operation_type_id) : null, daily_capacity: Number(form.daily_capacity) || 0,
      capacity_unit: form.capacity_unit, release_target: form.release_target, required_evidence: parseEvidence(form.evidence),
      active: form.active, notes: form.notes.trim() || null };
    try {
      const r = await api(form.id ? `${base}/order-mappings/${form.id}` : `${base}/order-mappings`, { method: form.id ? 'PUT' : 'POST', token, body });
      toast(r.sent ? '已保存，WMS 下次拉取（约 1 分钟内）就会用上' : `已保存，但不会下发：${r.not_sent_reason}`, r.sent ? 'ok' : 'err');
      setForm(null); load();
    } catch (e) { toast(e.message, 'err'); }
  };
  const deactivate = async r => {
    if (!window.confirm(`停用这条映射？\n${r.external_doc_type || '任何单据'} · ${r.task_type_label} → ${r.package_no}\nWMS 下次拉取后，这一类还没接单的工单回到「待映射」。`)) return;
    try { await api(`${base}/order-mappings/${r.id}`, { method: 'DELETE', token }); toast('已停用', 'ok'); load(); } catch (e) { toast(e.message, 'err'); }
  };
  const loadPreview = () => api(`${base}/downlink-preview`, { token }).then(setPreview).catch(e => toast(e.message, 'err'));
  const pkg = o.work_packages.find(p => String(p.id) === String(form?.work_package_id));
  const field = (key, label, extra = {}) => (
    <div className="mz-field"><label>{label}</label>
      <input className="mz-input" value={form[key] ?? ''} onChange={e => setForm(v => ({ ...v, [key]: e.target.value }))} {...extra} /></div>);
  const select = (key, label, items, blank) => (
    <div className="mz-field"><label>{label}</label>
      <select className="mz-select" value={form[key] ?? ''} onChange={e => setForm(v => ({ ...v, [key]: e.target.value }))}>
        {blank !== undefined && <option value="">{blank}</option>}
        {items.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      </select></div>);

  return (
    <Modal wide title={`工单映射 · ${inst.name}（仓库 ${instance.warehouse_code}）`} onClose={onClose}
      footer={<><button className="mz-btn" onClick={loadPreview}>下发预览</button><span className="mz-grow" />
        <button className="mz-btn" onClick={onClose}>关闭</button>
        {!form && <button className="mz-btn mz-btn-primary" onClick={() => edit(null)}>+ 新增映射</button>}</>}>
      <ProcessGuide title="工单映射流程" page="客户仓 WMS · 工单映射" path="/wms-links" token={token} steps={steps}
        facts={{ 已下发: sent, 未下发: notSent.length, WMS最近拉取: pulledAgo || '没有' }}
        warnings={notSent.map(r => `${r.package_no}：${r.not_sent_reason}`)} />
      <div className="mz-hint" style={{ margin: '10px 0' }}>{RULE}</div>

      {form ? (
        <div className="mz-card" style={{ display: 'grid', gap: 12 }}>
          <b>{form.id ? `修改映射 #${form.id}` : '新增映射'}</b>
          <div style={{ display: 'grid', gap: 12, gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))' }}>
            {field('external_doc_type', '仓库方单据类型（例 return / asn / repair）', { list: 'wom-doc-types', placeholder: '留空 = 任何单据类型' })}
            {select('task_type', '作业类型', o.task_types.map(t => [t.code, t.label]), '任何作业类型')}
            {field('owner_code', '货主代码（仓库方系统里的）', { placeholder: '留空 = 任何货主' })}
            {field('external_system_code', '外部系统代码（和 WMS 里登记的一样）', { placeholder: '留空 = 任何系统' })}
          </div>
          <datalist id="wom-doc-types">{DOC_TYPES.map(d => <option key={d} value={d} />)}</datalist>
          <div style={{ display: 'grid', gap: 12, gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))' }}>
            {select('work_package_id', '→ 工作包', o.work_packages.map(p => [p.id, `${p.package_no} ${p.name} · ${MODEL_TAG[p.delivery_model]?.[0] || p.delivery_model}${p.sendable ? '' : '（' + p.problem + '）'}`]), '请选择')}
            {select('operation_type_id', '→ 作业代码（价格、工资对得上）', o.operation_types.map(t => [t.id, `${t.code} ${t.name}`]), '不指定（按工作包）')}
            {field('daily_capacity', '日产能（0 = 不限）', { type: 'number', min: 0 })}
            {select('capacity_unit', '产能单位', o.capacity_units.map(u => [u.code, u.label]))}
            {select('release_target', '放行为', o.release_targets.map(u => [u.code, u.label]))}
            {field('evidence', '必须的证据（例 photo:2, video:1）', { placeholder: '可留空' })}
          </div>
          {pkg && <div className="mz-hint">合同模式：<b>{o.delivery_models[pkg.delivery_model]}</b>{pkg.delivery_model === 'aueg' ? '（派遣：仓库方可以指定人，WMS 仍会按资质快照校验）' : '（仓库方不能指定人）'}{!pkg.sendable && <span style={{ color: 'var(--warn)' }}> · {pkg.problem}：保存后不会下发</span>}</div>}
          {field('notes', '备注')}
          <label className="ab" style={{ gap: 8, alignItems: 'center' }}>
            <input type="checkbox" checked={form.active} onChange={e => setForm(v => ({ ...v, active: e.target.checked }))} /> 启用</label>
          <div className="ab" style={{ gap: 8 }}><button className="mz-btn" onClick={() => setForm(null)}>取消</button>
            <button className="mz-btn mz-btn-primary" onClick={save}>保存</button></div>
        </div>
      ) : (
        <>
          <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <span className="tm">WMS 最近拉取：{pulledAgo || '还没有'}{instance.downlink_version ? ` · 版本 ${instance.downlink_version.slice(0, 8)}` : ''}</span>
            <label className="ab" style={{ gap: 6, alignItems: 'center' }}><input type="checkbox" checked={showOff} onChange={e => setShowOff(e.target.checked)} /> 显示已停用</label>
          </div>
          {!rows.length ? <div className="mz-empty">还没有映射。点「+ 新增映射」：例如 单据类型 return + 作业类型 退货鉴定 → 退货工作包。</div> : (
            <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
              <thead><tr><th>仓库方单据</th><th>作业类型</th><th>→ 工作包</th><th>作业代码</th><th>产能 / 证据</th><th>状态</th><th /></tr></thead>
              <tbody>{rows.map(r => (
                <tr key={r.id} style={r.active ? undefined : { opacity: 0.55 }}>
                  <td>{r.external_doc_type || <span className="tm">任何单据</span>}
                    <div className="tm">{r.external_system_code || '任何系统'} · {r.owner_code || '任何货主'}</div></td>
                  <td>{r.task_type_label}</td>
                  <td>{r.package_no} <span className={`mj-tag ${MODEL_TAG[r.delivery_model]?.[1] || ''}`}>{MODEL_TAG[r.delivery_model]?.[0] || r.delivery_model}</span>
                    <div className="tm">{r.package_name}</div></td>
                  <td>{r.operation_code || <span className="tm">—</span>}{r.operation_name && <div className="tm">{r.operation_name}</div>}
                    {r.required_skills?.length > 0 && <div className="tm">要求：{r.required_skills.map(s => `${s.code} ≥ L${s.min_level}`).join('、')}</div>}
                    {r.sop_revision && <div className="tm">SOP {r.sop_revision.sop_code} 第 {r.sop_revision.version} 版</div>}</td>
                  <td>{r.daily_capacity ? `${r.daily_capacity} ${r.capacity_unit === 'units' ? '件' : '单'}/天` : '不限'}
                    {r.required_evidence?.length > 0 && <div className="tm">{evidenceText(r.required_evidence)}</div>}</td>
                  <td>{r.sent ? <span className="mj-tag ok">已下发</span> : <span className={`mj-tag ${r.active ? 'bad' : ''}`} title={r.not_sent_reason}>{r.active ? '未下发' : '已停用'}</span>}
                    {r.active && !r.sent && <div className="tm">{r.not_sent_reason}</div>}</td>
                  <td style={{ whiteSpace: 'nowrap' }}><button className="mz-btn mz-btn-s" onClick={() => edit(r)}>{r.active ? '修改' : '启用 / 修改'}</button>
                    {r.active && <button className="mz-btn mz-btn-s" onClick={() => deactivate(r)}>停用</button>}</td>
                </tr>))}</tbody>
            </table></div>
          )}
        </>
      )}

      {preview && <div className="mz-card" style={{ marginTop: 12 }}>
        <b>下发预览</b>（WMS 下次拉取拿到的内容）：工作包 {preview.summary.work_packages} 个 · 映射 {preview.summary.mappings} 条 ·
        人员 {preview.summary.employees} 人（只有工号、技能代码和等级）· 派工 {preview.summary.dispatch_jobs} 个作业。
        <div className="tm" style={{ marginTop: 4 }}>{preview.up_to_date ? 'WMS 手上已经是这个版本。' : preview.last_pulled_at ? `WMS 手上还是旧版本（${ago(preview.last_pulled_at)}拉取），下次拉取自动更新。` : 'WMS 还没拉取过。'} 版本 {preview.summary.version.slice(0, 8)}</div>
      </div>}
    </Modal>
  );
}
