import { useState, useEffect, useCallback } from 'react';
import { api, downloadBlob } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { openFile } from '../pages/PersonnelFile.jsx';
import { STATEMENT_STATUS } from '../pages/MyWorkTime.jsx';

const W = '/api/v1/work-time';
const T = '/api/v1/timesheets/audit';
const lastMonth = () => { const d = new Date(); d.setDate(0); return d.toISOString().slice(0, 7); };

// HR / finance view of the evidential side of time recording: monthly statements the
// employees confirm, the tamper-evident journal check and its daily external anchors.
export default function WorkTimeEvidence({ token, user }) {
  const showToast = useToast();
  const [period, setPeriod] = useState(lastMonth);
  const [rows, setRows] = useState([]);
  const [verify, setVerify] = useState(null);
  const [anchors, setAnchors] = useState(null);
  const canIssue = ['admin', 'hr'].includes(user?.role);
  const canAudit = ['admin', 'hr', 'fin'].includes(user?.role);

  const load = useCallback(() => {
    api(`${W}/statements?period=${period}`, { token }).then(setRows).catch(e => showToast(e.message, 'err'));
  }, [period, token, showToast]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { if (canAudit) api(`${T}/anchors`, { token }).then(setAnchors).catch(() => {}); }, [canAudit, token]);

  const issue = async () => {
    try {
      const r = await api(`${W}/statements/generate`, { method: 'POST', token, body: { period } });
      showToast(`已出具 ${r.issued} 份，${r.unchanged} 份无变化`); load();
    } catch (e) { showToast(e.message, 'err'); }
  };
  const resolve = async (s) => {
    const note = window.prompt(`答复 ${s.emp_name} 的异议（工时如已更正，请改为重新出具工时单）：\n${s.worker_note || ''}`);
    if (!note || note.trim().length < 3) return;
    try { await api(`${W}/statements/${s.id}/resolve`, { method: 'POST', token, body: { note: note.trim() } }); showToast('已答复，员工可重新确认'); load(); }
    catch (e) { showToast(e.message, 'err'); }
  };
  const runVerify = async () => {
    setVerify({ running: true });
    try { setVerify(await api(`${T}/verify`, { token })); } catch (e) { setVerify(null); showToast(e.message, 'err'); }
  };
  const anchorNow = async () => {
    try { await api(`${T}/anchors`, { method: 'POST', token }); setAnchors(await api(`${T}/anchors`, { token })); showToast('已锚定'); }
    catch (e) { showToast(e.message, 'err'); }
  };

  const counts = rows.reduce((acc, r) => ({ ...acc, [r.status]: (acc[r.status] || 0) + 1 }), {});
  return (
    <div className="mz-card" style={{ marginTop: 14 }}>
      <div className="mz-card-t">工时凭证 · 月度工时单与防篡改校验</div>
      <div style={{ paddingTop: 8 }}>
        <div className="mz-actions" style={{ flexWrap: 'wrap', gap: 8 }}>
          <input className="mz-input" type="month" value={period} onChange={e => setPeriod(e.target.value)} style={{ width: 150 }} />
          {canIssue && <button className="mz-btn mz-btn-p mz-btn-s" onClick={issue}>出具 / 更新工时单</button>}
          <span className="mz-muted">
            {Object.keys(STATEMENT_STATUS).filter(k => counts[k]).map(k => `${STATEMENT_STATUS[k]} ${counts[k]}`).join(' · ') || '本月尚无工时单'}
          </span>
        </div>
        {rows.length > 0 && (
          <div className="mz-scroll" style={{ marginTop: 8 }}><table className="mz-table">
            <thead><tr><th>员工</th><th>版本</th><th>小时</th><th>天数</th><th>状态</th><th>员工操作</th><th /></tr></thead>
            <tbody>{rows.map(s => (
              <tr key={s.id}>
                <td>{s.emp_name} <span className="mz-muted">{s.emp_no}</span></td><td>v{s.revision}</td>
                <td className="mn">{s.total_hours}</td><td>{s.work_days}</td>
                <td style={{ color: s.status === 'disputed' ? 'var(--rd)' : s.status === 'confirmed' ? 'var(--gn)' : undefined }}>{STATEMENT_STATUS[s.status] || s.status}</td>
                <td className="mz-muted" title={s.worker_note || ''}>{s.worker_action_at ? s.worker_action_at.slice(0, 16).replace('T', ' ') : '—'}{s.worker_note ? ` · ${s.worker_note.slice(0, 40)}` : ''}</td>
                <td style={{ whiteSpace: 'nowrap' }}>
                  <button className="mz-btn mz-btn-s" onClick={() => openFile(`${W}/statements/${s.id}/pdf`, token).catch(e => showToast(e.message, 'err'))}>PDF</button>
                  {canIssue && s.status === 'disputed' && <button className="mz-btn mz-btn-s" onClick={() => resolve(s)}>答复</button>}
                </td>
              </tr>
            ))}</tbody>
          </table></div>
        )}

        {canAudit && <>
          <div className="mz-actions" style={{ marginTop: 14, flexWrap: 'wrap', gap: 8 }}>
            <button className="mz-btn mz-btn-s" onClick={runVerify}>校验审计链</button>
            {user?.role === 'admin' && <button className="mz-btn mz-btn-s" onClick={anchorNow}>立即锚定当前链头</button>}
            {verify && !verify.running && (
              <span style={{ color: verify.ok ? 'var(--gn)' : 'var(--rd)' }}>
                {verify.ok ? `完整：${verify.entries} 条留痕，链头 ${verify.head_hash.slice(0, 16)}…`
                  : `发现问题：${verify.issues.length} 处异常，${verify.untracked_records} 条未留痕，${verify.anchors_missing?.length || 0} 个锚点缺失`}
              </span>
            )}
            {verify?.running && <span className="mz-muted">校验中…</span>}
          </div>
          {verify?.issues?.length > 0 && <div className="mz-hint" style={{ marginTop: 6 }}>{verify.issues.slice(0, 10).map((i, n) => <div key={n}>{i.record_type ? `${i.record_type} #${i.record_id}` : `留痕 #${i.entry_id}`}：{i.detail}</div>)}</div>}
          {anchors && (
            <div className="mz-hint" style={{ marginTop: 8 }}>
              外部锚定：{anchors.configured.tsa ? '时间戳服务已配置' : '未配置时间戳服务（TSA_URL）'} · {anchors.configured.email ? '邮件存证已配置' : '未配置邮件存证（ANCHOR_EMAIL_TO）'}
              {anchors.anchors.slice(0, 7).map(a => (
                <div key={a.id}>
                  {a.anchor_date} · {a.head_hash.slice(0, 16)}… · {a.entries} 条 · {a.chain_ok ? '校验正常' : '校验异常'}
                  {a.tsa_gen_time ? ` · 时间戳 ${a.tsa_gen_time}` : ''}{a.emailed_to ? ' · 已发邮件' : ''}{a.error ? ` · 错误：${a.error}` : ''}
                  {a.has_token && <button className="mz-link" style={{ marginLeft: 6 }} onClick={() => downloadBlob(`${T}/anchors/${a.id}/token`, token, `journal-${a.anchor_date}.tsr`).catch(e => showToast(e.message, 'err'))}>下载 .tsr</button>}
                </div>
              ))}
            </div>
          )}
        </>}
      </div>
    </div>
  );
}
