import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import { openFile, saveFile } from './PersonnelFile.jsx';

const A = '/api/v1/mail';
const de = d => (d ? new Date(d).toLocaleString('de-DE', { dateStyle: 'short', timeStyle: 'short' }) : '—');
const REL = { customer: '客户', employee: '员工', supplier: '供应商', invoice: '发票', ticket: '工单', letter: '信函' };
const STATUS = [['new', '未读'], ['all', '全部'], ['archived', '已归档']];
const kb = n => (n > 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round((n || 0) / 1024))} KB`);
const quote = t => (t || '').split('\n').slice(0, 80).map(l => `> ${l}`).join('\n');
const canView = ct => ['application/pdf', 'image/png', 'image/jpeg', 'image/webp', 'image/gif', 'text/plain'].includes(ct);

/** 收件箱 — the department mailboxes (finance@ / admin@ / ops@ / hr@) read over IMAP, read-only: the mailbox keeps the
 *  original; here the mail is linked to the record it belongs to, answered, or turned into a 工单 / 流转事项. */
export default function Inbox({ token, meta, toast }) {
  const navigate = useNavigate();
  const accounts = meta.accounts || [];
  const syncable = accounts.filter(a => a.imap_enabled && a.imap_host);
  const [accountId, setAccountId] = useState('');
  const [status, setStatus] = useState('new');
  const [q, setQ] = useState('');
  const [rows, setRows] = useState(null);
  const [open, setOpen] = useState(null);
  const [syncing, setSyncing] = useState(null);
  const [dlg, setDlg] = useState(null);
  const flowTypes = Object.entries(meta.flow_types || {});
  const ticketKinds = Object.entries(meta.ticket_kinds || {});

  const load = () => api(`${A}/inbox?status=${status}${accountId ? `&account_id=${accountId}` : ''}&q=${encodeURIComponent(q)}`, { token }).then(setRows).catch(e => toast(e.message, 'err'));
  useEffect(() => { const t = setTimeout(load, q ? 300 : 0); return () => clearTimeout(t); }, [status, accountId, q]); // eslint-disable-line react-hooks/exhaustive-deps

  const show = async m => {
    try {
      let d = await api(`${A}/inbox/${m.id}`, { token });
      if (d.status === 'new') { d = await api(`${A}/inbox/${m.id}/read`, { method: 'POST', token }); setRows(p => (p || []).map(x => (x.id === d.id ? { ...x, status: 'read' } : x))); }
      setOpen(d);
    } catch (e) { toast(e.message, 'err'); }
  };
  const sync = async a => {
    setSyncing(a.id);
    try {
      const r = await api(`${A}/accounts/${a.id}/sync`, { method: 'POST', token });
      if (r.busy) toast(`${a.name} 正在同步中，请稍候`, 'ok');
      else if (r.error) toast(`${a.name} 收信失败：${r.error}`, 'err');
      else toast(`${a.name}：新收到 ${r.new} 封${r.skipped ? `，${r.skipped} 封已经有了` : ''}`, 'ok');
      load();
    } catch (e) { toast(e.message, 'err'); } finally { setSyncing(null); }
  };
  const archive = async (m, undo) => {
    try { await api(`${A}/inbox/${m.id}/archive?undo=${undo ? 'true' : 'false'}`, { method: 'POST', token }); toast(undo ? '已放回收件箱' : '已归档（邮箱里的原件不动）', 'ok'); setOpen(null); load(); } catch (e) { toast(e.message, 'err'); }
  };
  const reply = m => {
    const p = new URLSearchParams({ tab: 'compose', account_id: String(m.account_id || ''), to: m.from_address || '',
      subject: /^re:/i.test(m.subject || '') ? m.subject : `Re: ${m.subject || ''}`,
      body: `\n\n${m.from_name || m.from_address || ''} 于 ${de(m.sent_at)} 写道：\n${quote(m.text)}`.slice(0, 6000) });
    if (m.related_type && m.related_id) { p.set('related_type', m.related_type); p.set('related_id', String(m.related_id)); p.set('related_label', m.related_label || ''); }
    navigate(`/mail?${p.toString()}`);
  };
  const done = (d, msg) => { setOpen(d); setDlg(null); if (msg) toast(msg, 'ok'); load(); };

  return (
    <div className="mz-card">
      <div className="cb-actions">
        <select className="mz-select" value={accountId} onChange={e => setAccountId(e.target.value)}>
          <option value="">所有邮箱</option>{accounts.map(a => <option key={a.id} value={a.id}>{a.name} · {a.address}{a.inbox_unread ? `（${a.inbox_unread} 未读）` : ''}</option>)}
        </select>
        <div className="as-chips">{STATUS.map(([k, l]) => <button key={k} type="button" className={`as-chip ${status === k ? 'on' : ''}`} onClick={() => setStatus(k)}>{l}</button>)}</div>
        <input className="mz-input" style={{ width: 220 }} placeholder="搜主题、发件人、关联…" value={q} onChange={e => setQ(e.target.value)} />
        <span className="mz-grow" />
        {syncable.map(a => <button key={a.id} type="button" className="mz-btn mz-btn-s" disabled={!!syncing} onClick={() => sync(a)} title={a.imap_last_sync_at ? `上次收信 ${de(a.imap_last_sync_at)}` : '还没收过'}>{syncing === a.id ? '收信中…' : `同步 ${a.name}`}</button>)}
      </div>
      {!syncable.length && <div className="mz-muted" style={{ marginTop: 8 }}>还没有邮箱开启收信：请管理员到「邮箱账号」› 编辑，填 IMAP 主机（如 outlook.office365.com 993 SSL / imap.gmail.com 993 SSL），勾选「启用收信」，点「测试收信」。系统每 10 分钟自动收一次，也可以点「同步」马上收。只读：邮箱里的邮件不会被标已读、不会被删。</div>}
      {accounts.filter(a => a.imap_last_error).map(a => <div key={a.id} className="mj-tag bad" style={{ display: 'inline-block', whiteSpace: 'normal', marginTop: 8 }}>{a.name} 收信失败：{a.imap_last_error}</div>)}
      <div style={{ display: 'flex', gap: 14, marginTop: 10, alignItems: 'flex-start', flexWrap: 'wrap' }}>
        <div style={{ flex: '1 1 380px', minWidth: 0 }}>
          {!rows ? <Loading /> : !rows.length ? <div className="mz-empty">{status === 'new' ? '没有未读邮件' : status === 'archived' ? '没有归档的邮件' : '收件箱是空的——点右上「同步」收信'}</div> : (
            <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
              <thead><tr><th>发件人</th><th>主题</th><th>时间</th><th /><th>关联</th><th>去向</th></tr></thead>
              <tbody>{rows.map(m => <tr key={m.id} style={{ cursor: 'pointer', fontWeight: m.status === 'new' ? 700 : 400, background: open?.id === m.id ? 'var(--bg3)' : undefined }} onClick={() => show(m)}>
                <td style={{ whiteSpace: 'normal' }} data-no-i18n>{m.from_name || m.from_address || '—'}{m.from_name && <div className="mz-muted" style={{ fontWeight: 400 }}>{m.from_address}</div>}</td>
                <td style={{ whiteSpace: 'normal' }} data-no-i18n>{m.subject}</td>
                <td className="mz-muted" style={{ fontWeight: 400 }}>{de(m.sent_at || m.received_at)}</td>
                <td>{m.has_attachments ? '📎' : ''}</td>
                <td style={{ fontWeight: 400 }}>{m.related_label ? <span className="mj-tag ok" title={REL[m.related_type]}>{REL[m.related_type]} · {m.related_label}</span> : <span className="mz-muted">未关联</span>}</td>
                <td style={{ fontWeight: 400 }}>{m.ticket_id && <span className="mj-tag">工单 #{m.ticket_id}</span>}{m.request_id && <span className="mj-tag">流转 #{m.request_id}</span>}{m.status === 'archived' && <span className="mj-tag warn">已归档</span>}</td>
              </tr>)}</tbody>
            </table></div>
          )}
        </div>
        {open && (
          <div style={{ flex: '1 1 440px', minWidth: 0, border: '1px solid var(--bd)', borderRadius: 12, padding: 14 }}>
            <div style={{ fontWeight: 600, fontSize: 15, whiteSpace: 'normal' }} data-no-i18n>{open.subject}</div>
            <div className="mz-muted" style={{ marginTop: 4, whiteSpace: 'normal' }} data-no-i18n>
              {open.from_name ? `${open.from_name} <${open.from_address}>` : open.from_address} · {de(open.sent_at)}<br />
              收件：{open.to || '—'}{open.cc ? ` · 抄送：${open.cc}` : ''} · 邮箱：{open.account}
            </div>
            <div className="cb-actions" style={{ marginTop: 8 }}>
              {open.related_label ? <span className="mj-tag ok">{REL[open.related_type]} · {open.related_label}</span> : <span className="mz-muted">还没关联到记录</span>}
              {open.ticket_id && <span className="mj-tag">已转工单 #{open.ticket_id}</span>}
              {open.request_id && <span className="mj-tag">已转流转 #{open.request_id}</span>}
              {open.status === 'archived' && <span className="mj-tag warn">已归档</span>}
            </div>
            <div className="cb-actions" style={{ marginTop: 10 }}>
              <button type="button" className="mz-btn mz-btn-s mz-btn-p" onClick={() => reply(open)} disabled={!open.from_address}>回复</button>
              <button type="button" className="mz-btn mz-btn-s" onClick={() => setDlg({ kind: 'link', type: open.related_type && REL[open.related_type] && ['customer', 'employee', 'supplier'].includes(open.related_type) ? open.related_type : 'customer', q: '', options: [] })}>关联记录</button>
              <button type="button" className="mz-btn mz-btn-s" disabled={!!open.ticket_id} onClick={() => setDlg({ kind: 'ticket', ticket_kind: 'question', title: open.subject || '', priority: 'normal' })}>{open.ticket_id ? '已转工单' : '转工单'}</button>
              {flowTypes.length > 0 && <button type="button" className="mz-btn mz-btn-s" disabled={!!open.request_id} onClick={() => setDlg({ kind: 'flow', request_type: (flowTypes.find(([k]) => k === 'other_external_letter') || flowTypes[0])[0], title: open.subject || '', priority: 'normal' })}>{open.request_id ? '已转流转' : '转流转'}</button>}
              <span className="mz-grow" />
              {open.status === 'archived' ? <button type="button" className="mz-btn mz-btn-s" onClick={() => archive(open, true)}>放回收件箱</button> : <button type="button" className="mz-btn mz-btn-s" onClick={() => archive(open, false)}>归档</button>}
              <button type="button" className="mz-btn mz-btn-s" onClick={() => setOpen(null)}>关闭</button>
            </div>
            <pre style={{ whiteSpace: 'pre-wrap', font: 'inherit', fontSize: 13, lineHeight: 1.7, marginTop: 10, maxHeight: 480, overflow: 'auto' }} data-no-i18n>{open.text || '（无正文）'}</pre>
            {!!open.attachments?.length && (
              <div className="cb-actions" style={{ marginTop: 8 }}><b style={{ fontSize: 13 }}>附件</b>
                {open.attachments.map((a, i) => (a.file_id
                  ? <span key={i} className="cb-actions" style={{ gap: 4 }}>
                      <button type="button" className="mz-btn mz-btn-s" onClick={() => saveFile(`${A}/inbox/${open.id}/attachments/${a.file_id}`, token, a.filename).catch(e => toast(e.message, 'err'))} data-no-i18n>📎 {a.filename} <span className="mz-muted">{kb(a.size)}</span></button>
                      {canView(a.content_type) && <button type="button" className="mz-btn mz-btn-s" onClick={() => openFile(`${A}/inbox/${open.id}/attachments/${a.file_id}`, token).catch(e => toast(e.message, 'err'))}>看</button>}
                    </span>
                  : <span key={i} className="mj-tag warn" title={a.skipped} data-no-i18n>{a.filename} · 没有保存（{a.skipped || '不支持'}）</span>))}
              </div>
            )}
          </div>
        )}
      </div>

      {dlg?.kind === 'link' && <LinkDialog token={token} toast={toast} mail={open} dlg={dlg} setDlg={setDlg} onDone={done} />}
      {dlg?.kind === 'ticket' && <Modal title="把这封邮件转成工单" onClose={() => setDlg(null)} footer={<><button className="mz-btn" onClick={() => setDlg(null)}>取消</button>
        <button className="mz-btn mz-btn-p" disabled={!dlg.title.trim()} onClick={async () => { try { const r = await api(`${A}/inbox/${open.id}/to-ticket`, { method: 'POST', token, body: { kind: dlg.ticket_kind, title: dlg.title, priority: dlg.priority } }); done(r.mail, `已建工单 ${r.ticket.ticket_no}，IT 会收到通知；在「工单 / 改进建议」里能看到`); } catch (e) { toast(e.message, 'err'); } }}>建工单</button></>}>
        <div className="cb-form">
          <label>类型<select className="mz-select" value={dlg.ticket_kind} onChange={e => setDlg(p => ({ ...p, ticket_kind: e.target.value }))}>{ticketKinds.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
          <label>紧急程度<select className="mz-select" value={dlg.priority} onChange={e => setDlg(p => ({ ...p, priority: e.target.value }))}><option value="low">低</option><option value="normal">普通</option><option value="high">高</option><option value="urgent">紧急</option></select></label>
          <label className="cb-wide">标题<input className="mz-input" value={dlg.title} onChange={e => setDlg(p => ({ ...p, title: e.target.value }))} /></label>
          <div className="cb-wide mz-muted">邮件正文和已保存的附件会一起带进工单，并注明来自哪封邮件。</div>
        </div>
      </Modal>}
      {dlg?.kind === 'flow' && <Modal title="把这封邮件转成流转事项" onClose={() => setDlg(null)} footer={<><button className="mz-btn" onClick={() => setDlg(null)}>取消</button>
        <button className="mz-btn mz-btn-p" disabled={!dlg.title.trim()} onClick={async () => { try { const r = await api(`${A}/inbox/${open.id}/to-flow`, { method: 'POST', token, body: { request_type: dlg.request_type, title: dlg.title, priority: dlg.priority } }); done(r.mail, `已建流转 ${r.request.request_no}，到「行政流转台」接着办`); } catch (e) { toast(e.message, 'err'); } }}>建流转</button></>}>
        <div className="cb-form">
          <label>流转类型<select className="mz-select" value={dlg.request_type} onChange={e => setDlg(p => ({ ...p, request_type: e.target.value }))}>{flowTypes.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
          <label>紧急程度<select className="mz-select" value={dlg.priority} onChange={e => setDlg(p => ({ ...p, priority: e.target.value }))}><option value="low">低</option><option value="normal">普通</option><option value="high">高</option><option value="urgent">紧急</option></select></label>
          <label className="cb-wide">标题<input className="mz-input" value={dlg.title} onChange={e => setDlg(p => ({ ...p, title: e.target.value }))} /></label>
          <div className="cb-wide mz-muted">邮件正文作为说明带进流转事项；类型只列出你的角色可以发起的。</div>
        </div>
      </Modal>}
    </div>
  );
}

/** 关联记录 — pick the customer / employee / supplier this mail belongs to (searched by name). */
function LinkDialog({ token, toast, mail, dlg, setDlg, onDone }) {
  useEffect(() => {
    if (dlg.q.trim().length < 1) { setDlg(p => ({ ...p, options: [] })); return undefined; }
    const t = setTimeout(() => api(`${A}/inbox/link-options?type=${dlg.type}&q=${encodeURIComponent(dlg.q.trim())}`, { token }).then(o => setDlg(p => ({ ...p, options: o }))).catch(e => { setDlg(p => ({ ...p, options: [] })); toast(e.message, 'err'); }), 250);
    return () => clearTimeout(t);
  }, [dlg.q, dlg.type]); // eslint-disable-line react-hooks/exhaustive-deps
  const pick = async o => {
    try { const d = await api(`${A}/inbox/${mail.id}/link`, { method: 'PUT', token, body: { related_type: o.type, related_id: o.id } }); onDone(d, `已关联到${REL[o.type]}「${o.label}」`); } catch (e) { toast(e.message, 'err'); }
  };
  const clear = async () => {
    try { const d = await api(`${A}/inbox/${mail.id}/link`, { method: 'PUT', token, body: {} }); onDone(d, '已取消关联'); } catch (e) { toast(e.message, 'err'); }
  };
  return (
    <Modal title="这封邮件属于谁" onClose={() => setDlg(null)} footer={<>{mail.related_type && <button className="mz-btn" onClick={clear}>取消关联</button>}<span className="mz-grow" /><button className="mz-btn" onClick={() => setDlg(null)}>关闭</button></>}>
      <div className="cb-form">
        <label>类型<select className="mz-select" value={dlg.type} onChange={e => setDlg(p => ({ ...p, type: e.target.value, options: [] }))}><option value="customer">客户</option><option value="supplier">供应商</option><option value="employee">员工（人事）</option></select></label>
        <label>搜名字<input className="mz-input" autoFocus value={dlg.q} onChange={e => setDlg(p => ({ ...p, q: e.target.value }))} placeholder="输入名字的一部分" /></label>
        <div className="cb-wide">
          {mail.related_label && <div className="mz-muted" style={{ marginBottom: 6 }}>现在关联：{REL[mail.related_type]} · {mail.related_label}</div>}
          {!dlg.q.trim() ? <div className="mz-muted">输入名字后从下面点选。发件人地址和客户 / 供应商 / 员工档案里的邮箱一致时会自动关联。</div>
            : !dlg.options.length ? <div className="mz-muted">没找到——换个写法试试，或先到对应档案里登记</div>
              : <div className="as-chips">{dlg.options.map(o => <button key={`${o.type}${o.id}`} type="button" className="as-chip" onClick={() => pick(o)}>{o.label}{o.email ? ` · ${o.email}` : ''}</button>)}</div>}
        </div>
      </div>
    </Modal>
  );
}
