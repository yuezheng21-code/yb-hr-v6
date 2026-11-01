import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { Loading } from './Spinner.jsx';

const KIND = { out: ['📤', '发出的邮件'], in: ['📥', '收到的邮件'], letter: ['📮', '信函 / 挂号信'] };
const TONE = { sent: 'ok', delivered: 'ok', failed: 'bad', returned: 'bad', new: 'warn', queued: 'warn', draft: 'warn' };
const FILTER = [['', '全部'], ['out', '发出'], ['in', '收到'], ['letter', '信函']];
const de = d => (d ? new Date(d).toLocaleString('de-DE', { dateStyle: 'short', timeStyle: 'short' }) : '—');

/** 往来记录 — for one customer / employee / supplier: e-mails sent from the system, mails received in the department
 *  mailboxes the user may read (linked to this record) and postal letters, newest first; plus 写邮件 / 建信函 with the
 *  record already filled in. */
export default function MailHistory({ token, type, id, name, email, address, label }) {
  const navigate = useNavigate();
  const [rows, setRows] = useState(null);
  const [err, setErr] = useState('');
  const [kind, setKind] = useState('');
  useEffect(() => {
    if (!id) return;
    setRows(null); setErr('');
    api(`/api/v1/mail/history?related_type=${type}&related_id=${id}`, { token }).then(setRows).catch(e => { setErr(e.message); setRows([]); });
  }, [type, id]); // eslint-disable-line react-hooks/exhaustive-deps

  const rel = { related_type: type, related_id: String(id), related_label: label || name || '' };
  const compose = () => navigate(`/mail?${new URLSearchParams({ tab: 'compose', ...(email ? { to: email } : {}), ...rel })}`);
  const letter = () => navigate(`/mail?${new URLSearchParams({ tab: 'letters', new: '1', recipient_name: name || '', recipient_address: address || '', ...rel })}`);
  const n = k => (rows || []).filter(r => r.kind === k).length;
  const shown = (rows || []).filter(r => !kind || r.kind === kind);

  return (
    <div>
      <div className="cb-actions" style={{ marginBottom: 8 }}>
        <button type="button" className="mz-btn mz-btn-s mz-btn-p" onClick={compose} title={email ? `发到 ${email}` : '档案里没有邮箱——打开后在「收件人」里手动填'}>写邮件</button>
        <button type="button" className="mz-btn mz-btn-s" onClick={letter} title={address ? '收件人和地址已带上' : '档案里没有地址——打开后在信函里填地址'}>建信函</button>
        {rows && rows.length > 0 && <div className="as-chips">{FILTER.map(([k, l]) => <button key={k} type="button" className={`as-chip ${kind === k ? 'on' : ''}`} onClick={() => setKind(k)}>{l}{k ? ` ${n(k)}` : ` ${rows.length}`}</button>)}</div>}
      </div>
      {!rows ? <Loading /> : err ? <div className="mz-empty">{err}</div> : !rows.length ? (
        <div className="mz-empty">还没有往来记录。点「写邮件」从部门邮箱发信，或「建信函」登记挂号信；发出后会自动出现在这里。</div>
      ) : (
        <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
          <thead><tr><th /><th>时间</th><th>主题</th><th>对方 / 经由</th><th>状态</th><th /><th /></tr></thead>
          <tbody>{shown.map(r => (
            <tr key={`${r.kind}${r.id}`}>
              <td title={KIND[r.kind]?.[1]}>{KIND[r.kind]?.[0]}</td>
              <td className="mz-muted">{de(r.at)}</td>
              <td style={{ whiteSpace: 'normal' }} data-no-i18n>{r.subject || '（无主题）'}{r.related_type === 'invoice' && <div className="mz-muted">发票 {r.related_label}</div>}</td>
              <td style={{ whiteSpace: 'normal' }} data-no-i18n>{r.counterpart || '—'}{r.via && <div className="mz-muted">{r.via}</div>}</td>
              <td><span className={`mj-tag ${TONE[r.status] || ''}`}>{r.status_label}</span></td>
              <td title="附件数">{r.attachments ? `📎 ${r.attachments}` : ''}</td>
              <td><button type="button" className="mz-btn mz-btn-s" onClick={() => navigate(r.href)}>打开</button></td>
            </tr>
          ))}</tbody>
        </table></div>
      )}
      <div className="mz-muted" style={{ marginTop: 8, fontSize: 12 }}>
        这里汇总：系统里发出的邮件（「邮件与信函 › 已发送」）、部门邮箱收到并关联到这条记录的来信（只显示你部门能看的邮箱）、登记的信函 / 挂号信{type === 'customer' ? '，以及发给这个客户的发票邮件' : ''}。
        来信没出现？到「邮件与信函 › 收件箱」点开那封邮件 › 「关联记录」选这条记录。
      </div>
    </div>
  );
}
