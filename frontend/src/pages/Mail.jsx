import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';
import { openFile } from './PersonnelFile.jsx';
import Inbox from './MailInbox.jsx';

const A = '/api/v1/mail';
const de = d => (d ? new Date(d).toLocaleString('de-DE', { dateStyle: 'short', timeStyle: 'short' }) : '—');

async function upload(file, token) {
  const form = new FormData(); form.append('file', file);
  const r = await fetch(`${A}/files`, { method: 'POST', body: form, credentials: 'same-origin', headers: token ? { Authorization: 'Bearer ' + token } : {} });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || '上传失败');
  return r.json();
}

/** 邮件与信函 — send from the department mailbox with the system's documents attached; register postal letters with proof. */
export default function Mail({ token, user }) {
  const toast = useToast();
  const [params, setParams] = useSearchParams();
  const tab = params.get('tab') || 'compose';
  const setTab = t => setParams(t === 'compose' ? {} : { tab: t });
  const [meta, setMeta] = useState(null);
  const load = () => api(`${A}/meta`, { token }).then(setMeta).catch(e => toast(e.message, 'err'));
  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  if (!meta) return <Loading />;
  if (!meta.can_send) return <div className="mz-empty">只有财务、人事、行政、运营和管理层可以从系统发邮件 / 信函</div>;
  const accounts = meta.accounts;
  const steps = [
    { label: '登记部门邮箱', sub: accounts.length ? `${accounts.length} 个可用` : '还没有', state: accounts.length ? 'done' : 'bad', help: '管理员在「邮箱账号」登记 finance@ / admin@ / ops@（SMTP 主机、端口、加密、用户名、密码——密码加密保存）；点「测试连接」。各部门只看到自己的邮箱。', onClick: meta.is_admin ? () => setTab('accounts') : undefined },
    { label: '写邮件 · 选附件', state: 'cur', help: '选邮箱、收件人（可从客户 / 员工通讯录选）、主题、正文；附件直接选系统里的发票 PDF、人事文件，或上传。' },
    { label: '发送', state: 'todo', help: '点「发送」，马上得到结果；失败会写明原因（密码错、服务器拒绝…）。' },
    { label: '记录到相关记录', state: 'todo', help: '每封邮件记在「已发送」里，并关联客户 / 员工 / 发票 / 工单，以后查「给这个客户发过什么」一目了然。' },
    { label: '需要纸质 · 挂号信', state: 'todo', help: '催款、解约、通知要有送达证明时走「信函」：生成 / 上传 PDF → 选挂号信类型 → 自己寄（登记单号、上传回执）或接入混合信厂商。解约等必须亲笔签名原件，系统会拦住混合信。', onClick: () => setTab('letters') },
  ];
  return (
    <div className="mz">
      <div className="mz-head"><div><div className="mz-title">邮件与信函</div>
        <div className="mz-sub">财务、行政、运营直接在系统里发邮件（发票、催款、通知），每封都记在相关记录上；要送达证明的走挂号信 / 专人送达并留回执。</div></div></div>
      <ProcessGuide title="邮件与信函的流程" page="邮件与信函" path="/mail" token={token} steps={steps}
        facts={{ 可用邮箱: accounts.length, 混合信厂商: Object.values(meta.providers).filter(p => p.ready && p.provider !== 'manual').length }}
        warnings={accounts.filter(a => a.last_error).map(a => `${a.name}：${a.last_error}`)} />
      <div className="tb">{[['compose', '发邮件'], ['inbox', `收件箱${meta.inbox_unread ? `（${meta.inbox_unread} 未读）` : ''}`], ['outbox', '已发送'], ['letters', '信函 / 挂号信'], ...(meta.is_admin ? [['accounts', '邮箱账号']] : [])].map(([k, l]) => <button key={k} className={`tbn ${tab === k ? 'on' : ''}`} onClick={() => setTab(k)}>{l}</button>)}</div>
      {tab === 'compose' && <Compose token={token} meta={meta} toast={toast} onSent={() => setTab('outbox')} />}
      {tab === 'inbox' && <Inbox token={token} meta={meta} toast={toast} />}
      {tab === 'outbox' && <Outbox token={token} toast={toast} />}
      {tab === 'letters' && <Letters token={token} meta={meta} toast={toast} />}
      {tab === 'accounts' && meta.is_admin && <Accounts token={token} meta={meta} toast={toast} onChanged={load} />}
    </div>
  );
}

/** Attachment refs come in the URL as attach=document:12,file:7,invoice:3 (模板「生成并发邮件」/ 发票「发邮件」/ 收件箱「回复」); attach_name carries the file name when there is one. */
const refLabel = (ref, name) => name || ({ invoice: `发票 #${ref.split(':')[1]} PDF`, document: `人事文件 #${ref.split(':')[1]}（PDF）`, file: `文件 #${ref.split(':')[1]}` })[ref.split(':')[0]] || ref;
const refsFromParams = params => [...(params.get('invoice') ? [`invoice:${params.get('invoice')}`] : []), ...(params.get('attach') || '').split(',').map(s => s.trim()).filter(s => /^(file|invoice|document):\d+$/.test(s))];

function Compose({ token, meta, toast, onSent }) {
  const [params] = useSearchParams();
  const pickAccount = () => { const want = params.get('account_id'); const hit = want && meta.accounts.find(a => String(a.id) === want); return hit?.id || meta.accounts.find(a => a.is_default)?.id || meta.accounts[0]?.id || ''; };
  // initial form from the URL: ?to=&cc=&subject=&body=&attach=&related_type=&related_id=&related_label= (one-click buttons on 文书模板 / 集团 › 合同模板 / 发票)
  const [v, setV] = useState(() => ({ account_id: pickAccount(), to: params.get('to') || '', cc: params.get('cc') || '', subject: params.get('subject') || '', body: params.get('body') || '' }));
  const [atts, setAtts] = useState(() => { const refs = refsFromParams(params); return refs.map(ref => ({ ref, label: refLabel(ref, refs.length === 1 ? params.get('attach_name') : null) })); });
  const [related, setRelated] = useState(() => (params.get('related_type') && params.get('related_id')
    ? { type: params.get('related_type'), id: Number(params.get('related_id')), label: params.get('related_label') || `${params.get('related_type')} #${params.get('related_id')}` }
    : params.get('invoice') ? { type: 'invoice', id: Number(params.get('invoice')), label: `发票 #${params.get('invoice')}` } : null));
  const [lookup, setLookup] = useState([]);
  const [invoices, setInvoices] = useState(null);
  const [busy, setBusy] = useState(false);
  const set = (k, x) => setV(p => ({ ...p, [k]: x }));
  const search = async q => { if (q.length < 2) return setLookup([]); try { setLookup(await api(`${A}/recipients?q=${encodeURIComponent(q)}`, { token })); } catch { setLookup([]); } };
  const pickInvoice = async () => { if (invoices == null) { try { setInvoices((await api('/api/v1/finance/invoices', { token })).filter(i => i.invoice_no).slice(0, 50)); } catch (e) { toast(e.message, 'err'); } } else setInvoices(null); };
  const send = async () => {
    setBusy(true);
    try {
      const r = await api(`${A}/send`, { method: 'POST', token, body: { account_id: Number(v.account_id), to: v.to.split(/[;,]/).map(s => s.trim()).filter(Boolean), cc: v.cc.split(/[;,]/).map(s => s.trim()).filter(Boolean), subject: v.subject, body: v.body, attachments: atts.map(a => a.ref), related_type: related?.type || null, related_id: related?.id || null, related_label: related?.label || null } });
      if (r.status === 'sent') { toast('已发送', 'ok'); onSent(); } else toast(`发送失败：${r.error}`, 'err');
    } catch (e) { toast(e.message, 'err'); } finally { setBusy(false); }
  };
  if (!meta.accounts.length) return <div className="mz-empty">还没有可用的部门邮箱{meta.is_admin ? '——到「邮箱账号」登记' : '——请管理员在「邮箱账号」登记'}</div>;
  return (
    <div className="mz-card">
      <div className="cb-form">
        <label>发件邮箱<select className="mz-select" value={v.account_id} onChange={e => set('account_id', e.target.value)}>{meta.accounts.map(a => <option key={a.id} value={a.id}>{a.name} · {a.address}</option>)}</select></label>
        <label>关联记录{related ? <span className="mj-tag ok" style={{ marginLeft: 6 }}>{related.label} <a onClick={() => setRelated(null)} style={{ cursor: 'pointer' }}>×</a></span> : <span className="mz-muted"> 选收件人或附件时自动关联</span>}</label>
        <label className="cb-wide">收件人（多个用逗号）<input className="mz-input" value={v.to} onChange={e => { set('to', e.target.value); search(e.target.value.split(',').pop().trim()); }} placeholder="输入姓名可从客户 / 员工里选" />
          {!!lookup.length && <div className="as-chips" style={{ marginTop: 4 }}>{lookup.map(r => <button key={`${r.type}${r.id}`} type="button" className="as-chip" onClick={() => { const parts = v.to.split(','); parts[parts.length - 1] = ` ${r.email}`; set('to', parts.join(',').replace(/^\s*,?\s*/, '').trim()); setRelated({ type: r.type, id: r.id, label: r.name }); setLookup([]); }}>{r.label} · {r.email}</button>)}</div>}</label>
        <label className="cb-wide">抄送<input className="mz-input" value={v.cc} onChange={e => set('cc', e.target.value)} /></label>
        <label className="cb-wide">主题<input className="mz-input" value={v.subject} onChange={e => set('subject', e.target.value)} /></label>
        <label className="cb-wide">正文<textarea className="mz-input as-q" rows="8" value={v.body} onChange={e => set('body', e.target.value)} />
          <span className="mz-muted">签名自动加在末尾（邮箱账号里设置）。想让助手起草：先在流程块点「✦ 问助手 › 帮我写一条消息」。</span></label>
        <div className="cb-wide cb-actions">
          <b style={{ fontSize: 13 }}>附件</b>
          {atts.map(a => <span key={a.ref} className="mj-tag ok">{a.label} <a onClick={() => setAtts(p => p.filter(x => x.ref !== a.ref))} style={{ cursor: 'pointer' }}>×</a></span>)}
          {!!params.get('attach') && atts.length > 0 && <span className="mz-muted">附件已带上——核对收件人和主题，写几句正文，点「发送」</span>}
          <label className="mz-btn mz-btn-s" style={{ cursor: 'pointer' }}>上传文件<input type="file" hidden onChange={async e => { const f = e.target.files[0]; e.target.value = ''; if (f) try { const x = await upload(f, token); setAtts(p => [...p, { ref: `file:${x.id}`, label: x.filename }]); } catch (err) { toast(err.message, 'err'); } }} /></label>
          <button type="button" className="mz-btn mz-btn-s" onClick={pickInvoice}>{invoices ? '收起发票' : '选发票 PDF'}</button>
        </div>
        {invoices && <div className="cb-wide mz-scroll" style={{ maxHeight: 200 }}><table className="ws-t"><tbody>{invoices.map(i => <tr key={i.id}><td>{i.invoice_no}</td><td>{i.customer_name}</td><td>{i.issue_date}</td><td>€{Number(i.gross).toFixed(2)}</td><td><button className="mz-btn mz-btn-s" onClick={() => { setAtts(p => p.some(a => a.ref === `invoice:${i.id}`) ? p : [...p, { ref: `invoice:${i.id}`, label: `${i.invoice_no}.pdf` }]); if (!related) setRelated({ type: 'invoice', id: i.id, label: i.invoice_no }); if (!v.subject) set('subject', `Rechnung ${i.invoice_no}`); }}>加为附件</button></td></tr>)}</tbody></table></div>}
        <div className="cb-wide cb-actions"><span className="mz-grow" /><button className="mz-btn mz-btn-p" disabled={busy || !v.to.trim() || !v.subject.trim() || !v.body.trim()} onClick={send}>{busy ? '发送中…' : '发送'}</button></div>
      </div>
    </div>
  );
}

function Outbox({ token, toast }) {
  const [params, setParams] = useSearchParams();   // ?tab=outbox&open=<id> from 往来记录 / 待办中心: open that mail
  const want = Number(params.get('open')) || null;
  const [rows, setRows] = useState(null);
  const [q, setQ] = useState('');
  const [open, setOpen] = useState(null);
  useEffect(() => { const t = setTimeout(() => api(`${A}/outbox?q=${encodeURIComponent(q)}`, { token }).then(setRows).catch(e => toast(e.message, 'err')), q ? 300 : 0); return () => clearTimeout(t); }, [q]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!want || !rows) return;
    const hit = rows.find(m => m.id === want);
    if (hit) setOpen(hit);
    else if (!q) toast(`找不到这封已发送的邮件（#${want}）：可能不是你能看的部门邮箱发的，或不在最近 200 封里`, 'err');
    setParams(p => { const n = new URLSearchParams(p); n.delete('open'); return n; }, { replace: true });
  }, [rows, want]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="mz-card">
      <div className="cb-actions"><input className="mz-input" placeholder="搜主题、收件人、关联…" value={q} onChange={e => setQ(e.target.value)} style={{ width: 260 }} /></div>
      {!rows ? <Loading /> : !rows.length ? <div className="mz-empty">还没有从系统发出的邮件</div> : (
        <div className="mz-scroll" style={{ marginTop: 10 }}><table className="ws-t" style={{ width: '100%' }}>
          <thead><tr><th>时间</th><th>发件</th><th>收件人</th><th>主题</th><th>附件</th><th>关联</th><th>发送人</th><th>状态</th></tr></thead>
          <tbody>{rows.map(m => <tr key={m.id} style={{ cursor: 'pointer' }} onClick={() => setOpen(m)}>
            <td className="mz-muted">{de(m.created_at)}</td><td>{m.from_address}</td><td style={{ whiteSpace: 'normal' }}>{m.to}</td><td style={{ whiteSpace: 'normal', fontWeight: 500 }}>{m.subject}</td>
            <td className="mz-muted">{m.attachments.map(a => a.filename).join(', ')}</td><td className="mz-muted">{m.related_label || ''}</td><td>{m.sent_by_display || m.sent_by}</td>
            <td><span className={`mj-tag ${m.status === 'sent' ? 'ok' : 'bad'}`}>{m.status === 'sent' ? '已发送' : '失败'}</span></td></tr>)}</tbody>
        </table></div>
      )}
      {open && <Modal title={open.subject} onClose={() => setOpen(null)} wide><div className="mz-muted">{open.from_address} → {open.to}{open.cc ? ` · 抄送 ${open.cc}` : ''} · {de(open.sent_at || open.created_at)} · {open.sent_by_display}</div>
        {open.error && <div className="mj-tag bad" style={{ whiteSpace: 'normal', display: 'inline-block', margin: '6px 0' }}>{open.error}</div>}
        <pre style={{ whiteSpace: 'pre-wrap', font: 'inherit', fontSize: 13, lineHeight: 1.7 }} data-no-i18n>{open.body}</pre>
        {!!open.attachments.length && <div className="cb-actions">{open.attachments.map((a, i) => <span key={i} className="mj-tag">{a.filename}</span>)}</div>}</Modal>}
    </div>
  );
}

const BLANK_LETTER = { recipient_name: '', recipient_address: '', country: 'DE', subject: '', kind: 'einschreiben_einwurf', provider: 'manual', attachment: '', requires_wet_signature: false, notes: '' };

function Letters({ token, meta, toast }) {
  const [params, setParams] = useSearchParams();
  const [rows, setRows] = useState(null);
  const [view, setView] = useState(null);   // the letter whose detail is open (?tab=letters&open=<id> from 往来记录 / 待办中心)
  const want = Number(params.get('open')) || null;
  useEffect(() => {
    if (!want || !rows) return;
    const hit = rows.find(l => l.id === want);
    if (hit) setView(hit); else toast(`找不到这封信函（#${want}）：可能不在最近 300 封里`, 'err');
    setParams(p => { const n = new URLSearchParams(p); n.delete('open'); return n; }, { replace: true });
  }, [rows, want]); // eslint-disable-line react-hooks/exhaustive-deps
  // 模板页「生成并建信函」跳过来：?new=1&attach=document:12&recipient_name=…&recipient_address=…&subject=…&wet=1（解约 / 警告默认亲笔签名原件）
  const [form, setForm] = useState(() => (params.get('new') === '1' ? { ...BLANK_LETTER, recipient_name: params.get('recipient_name') || '', recipient_address: params.get('recipient_address') || '', subject: params.get('subject') || '',
    attachment: refsFromParams(params)[0] || '', _label: params.get('attach_name') || '', requires_wet_signature: params.get('wet') === '1',
    related_type: params.get('related_type') || null, related_id: params.get('related_id') ? Number(params.get('related_id')) : null, related_label: params.get('related_label') || null } : null));
  const [track, setTrack] = useState(null);
  const load = () => api(`${A}/letters`, { token }).then(setRows).catch(e => toast(e.message, 'err'));
  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const dispatch = async l => { try { await api(`${A}/letters/${l.id}/dispatch`, { method: 'POST', token }); toast(l.provider === 'manual' ? '已标记交寄：寄出后登记单号和回执' : '已交厂商', 'ok'); load(); } catch (e) { toast(e.message, 'err'); } };
  const steps = [
    { label: '准备 PDF', state: 'done', help: '最快：在「文书模板」或「集团 › 合同模板」点「生成并建信函」，PDF 自动带到这里并填好收件人；解约 / 警告默认勾选亲笔签名原件。也可以直接选发票 PDF / 上传已签字的扫描件。' },
    { label: '选寄送方式', state: 'done', help: '普通信、Prio、挂号信（投递证明 Einwurf 最常用、回执 Rückschein、本人签收）、专人送达（Bote，最稳）。解约、合同原件必须亲笔签名：只能自己寄 / 专人送。' },
    { label: '交寄', state: 'cur', help: '「自己寄」：打印 → 邮局 / 在线邮资 → 点「交寄」。混合信厂商（E-POST / LetterXpress / Binect）接入后一键交厂商打印寄出。' },
    { label: '登记单号', state: 'todo', help: '挂号信号（RR… DE）填进去，可到 deutschepost.de 查件。' },
    { label: '回执 · 送达', state: 'todo', help: '上传 Einlieferungsbeleg / Rückschein 照片，标记送达日期——这是法庭上的送达证明。' },
  ];
  return (
    <>
      <ProcessGuide title="信函 / 挂号信的流程" page="信函" path="/mail?tab=letters" token={token} steps={steps}
        facts={{ 草稿: (rows || []).filter(l => l.status === 'draft').length, 在途: (rows || []).filter(l => ['handed_over', 'sent'].includes(l.status)).length, 可用厂商: Object.values(meta.providers).filter(p => p.ready).map(p => p.provider).join(', ') }} />
      <div className="mz-card">
        <div className="cb-actions"><button className="mz-btn mz-btn-p" onClick={() => setForm({ ...BLANK_LETTER })}>新建信函</button>
          <span className="mz-muted">混合信厂商：{Object.values(meta.providers).filter(p => p.provider !== 'manual').map(p => `${p.label.split('（')[0]} ${p.ready ? '✓' : '未接入'}`).join(' · ')}</span></div>
        {!rows ? <Loading /> : !rows.length ? <div className="mz-empty">还没有信函</div> : (
          <div className="mz-scroll" style={{ marginTop: 10 }}><table className="ws-t" style={{ width: '100%' }}>
            <thead><tr><th>编号</th><th>收件人</th><th>主题</th><th>方式</th><th>状态</th><th>单号</th><th>回执</th><th>创建</th><th /></tr></thead>
            <tbody>{rows.map(l => <tr key={l.id}>
              <td><button type="button" className="mz-link" title="看详情" onClick={() => setView(l)}>{l.letter_no}</button></td><td style={{ whiteSpace: 'normal' }}>{l.recipient_name}<div className="mz-muted" style={{ whiteSpace: 'pre-line' }}>{l.recipient_address}</div></td>
              <td style={{ whiteSpace: 'normal' }}>{l.subject}{l.requires_wet_signature && <div className="mj-tag warn">亲笔签名原件</div>}</td><td>{l.kind_label}<div className="mz-muted">{meta.providers[l.provider]?.label.split('（')[0]}</div></td>
              <td><span className={`mj-tag ${l.status === 'delivered' ? 'ok' : l.status === 'returned' || l.status === 'failed' ? 'bad' : ''}`}>{meta.letter_statuses[l.status]}</span></td>
              <td className="mz-muted">{l.tracking_no || '—'}</td><td>{l.proof_file_id ? <button className="mz-btn mz-btn-s" onClick={() => openFile(`${A}/letters/${l.id}/file?proof=true`, token).catch(e => toast(e.message, 'err'))}>看回执</button> : '—'}</td>
              <td className="mz-muted">{de(l.created_at)}</td>
              <td><div className="cb-actions">{l.file_id && <button className="mz-btn mz-btn-s" onClick={() => openFile(`${A}/letters/${l.id}/file`, token).catch(e => toast(e.message, 'err'))}>PDF</button>}
                {l.status === 'draft' && <button className="mz-btn mz-btn-s mz-btn-p" onClick={() => dispatch(l)}>交寄</button>}
                {l.status !== 'draft' && <button className="mz-btn mz-btn-s" onClick={() => setTrack(l)}>登记单号 / 回执</button>}</div></td></tr>)}</tbody>
          </table></div>
        )}
      </div>
      {form && <Modal title="新建信函" onClose={() => setForm(null)} footer={<><button className="mz-btn" onClick={() => setForm(null)}>取消</button><button className="mz-btn mz-btn-p" disabled={!form.recipient_name || !form.recipient_address || !form.subject} onClick={async () => { try { await api(`${A}/letters`, { method: 'POST', token, body: { ...form, attachment: form.attachment || null } }); toast('已创建', 'ok'); setForm(null); load(); } catch (e) { toast(e.message, 'err'); } }}>创建</button></>}>
        <div className="cb-form">
          <label>收件人<input className="mz-input" value={form.recipient_name} onChange={e => setForm(p => ({ ...p, recipient_name: e.target.value }))} /></label>
          <label>国家<input className="mz-input" value={form.country} maxLength={2} onChange={e => setForm(p => ({ ...p, country: e.target.value.toUpperCase() }))} /></label>
          <label className="cb-wide">地址（分行）<textarea className="mz-input as-q" rows="3" value={form.recipient_address} onChange={e => setForm(p => ({ ...p, recipient_address: e.target.value }))} placeholder={'Musterstraße 1\n40210 Düsseldorf'} /></label>
          <label className="cb-wide">主题<input className="mz-input" value={form.subject} onChange={e => setForm(p => ({ ...p, subject: e.target.value }))} /></label>
          <label>寄送方式<select className="mz-select" value={form.kind} onChange={e => setForm(p => ({ ...p, kind: e.target.value }))}>{Object.entries(meta.letter_kinds).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
          <label>谁来寄<select className="mz-select" value={form.provider} onChange={e => setForm(p => ({ ...p, provider: e.target.value }))}>{Object.values(meta.providers).map(p => <option key={p.provider} value={p.provider} disabled={!p.ready}>{p.label}{p.ready ? '' : '（未接入）'}</option>)}</select></label>
          <label className="cb-wide">PDF<div className="cb-actions"><label className="mz-btn mz-btn-s" style={{ cursor: 'pointer' }}>上传 PDF<input type="file" accept="application/pdf" hidden onChange={async e => { const f = e.target.files[0]; e.target.value = ''; if (f) try { const x = await upload(f, token); setForm(p => ({ ...p, attachment: `file:${x.id}`, _label: x.filename })); } catch (err) { toast(err.message, 'err'); } }} /></label>
            <input className="mz-input" style={{ width: 200 }} placeholder="或 invoice:123" value={form.attachment} onChange={e => setForm(p => ({ ...p, attachment: e.target.value }))} />{form._label && <span className="mj-tag ok">{form._label}</span>}</div></label>
          <label className="cb-wide" style={{ flexDirection: 'row', alignItems: 'center', gap: 8 }}><input type="checkbox" checked={form.requires_wet_signature} onChange={e => setForm(p => ({ ...p, requires_wet_signature: e.target.checked }))} />需要亲笔签名原件（解约、合同、Abmahnung 建议勾选）——只能自己寄 / 专人送达{form.requires_wet_signature && form.attachment && <span className="mz-muted">：先打印 PDF 签字，再寄出</span>}</label>
          <label className="cb-wide">备注<input className="mz-input" value={form.notes} onChange={e => setForm(p => ({ ...p, notes: e.target.value }))} /></label>
        </div>
      </Modal>}
      {view && <Modal title={`${view.letter_no} · ${view.subject}`} onClose={() => setView(null)} wide
        footer={<>{view.file_id && <button className="mz-btn" onClick={() => openFile(`${A}/letters/${view.id}/file`, token).catch(e => toast(e.message, 'err'))}>PDF</button>}
          {view.proof_file_id && <button className="mz-btn" onClick={() => openFile(`${A}/letters/${view.id}/file?proof=true`, token).catch(e => toast(e.message, 'err'))}>看回执</button>}
          {view.status === 'draft' && <button className="mz-btn mz-btn-p" onClick={() => { dispatch(view); setView(null); }}>交寄</button>}
          {view.status !== 'draft' && <button className="mz-btn mz-btn-p" onClick={() => { setTrack(view); setView(null); }}>登记单号 / 回执</button>}
          <button className="mz-btn" onClick={() => setView(null)}>关闭</button></>}>
        <div className="mz-muted" style={{ lineHeight: 1.8 }}>
          <div>收件人：<b data-no-i18n>{view.recipient_name}</b>（{view.country}）</div>
          <div style={{ whiteSpace: 'pre-line' }} data-no-i18n>{view.recipient_address}</div>
          <div>方式：{view.kind_label} · {meta.providers[view.provider]?.label.split('（')[0] || view.provider}{view.requires_wet_signature && <> · <span className="mj-tag warn">亲笔签名原件</span></>}</div>
          <div>状态：<span className={`mj-tag ${view.status === 'delivered' ? 'ok' : view.status === 'returned' || view.status === 'failed' ? 'bad' : ''}`}>{meta.letter_statuses[view.status]}</span>
            {' '}· 单号 {view.tracking_no || '—'}{view.cost_cents != null ? ` · 邮资 €${(view.cost_cents / 100).toFixed(2)}` : ''}</div>
          <div>创建 {de(view.created_at)}{view.created_by ? ` · ${view.created_by}` : ''} · 交寄 {de(view.sent_at)} · 送达 {de(view.delivered_at)}</div>
          {view.related_label && <div>关联：{view.related_label}</div>}
          {view.notes && <div style={{ whiteSpace: 'pre-wrap' }}>备注：{view.notes}</div>}
          {!view.file_id && <div>系统里没有这封信的 PDF（原件是线下准备的）</div>}
        </div>
      </Modal>}
      {track && <Modal title={`${track.letter_no} 登记`} onClose={() => setTrack(null)} footer={<><button className="mz-btn" onClick={() => setTrack(null)}>取消</button><button className="mz-btn mz-btn-p" onClick={async () => { try { await api(`${A}/letters/${track.id}`, { method: 'PUT', token, body: { status: track._status || null, tracking_no: track.tracking_no || null, proof_file_id: track._proof || null, notes: track.notes || null, cost_cents: track.cost_cents ?? null } }); toast('已登记', 'ok'); setTrack(null); load(); } catch (e) { toast(e.message, 'err'); } }}>保存</button></>}>
        <div className="cb-form">
          <label>状态<select className="mz-select" value={track._status || track.status} onChange={e => setTrack(p => ({ ...p, _status: e.target.value }))}>{['handed_over', 'sent', 'delivered', 'returned', 'failed'].map(s => <option key={s} value={s}>{meta.letter_statuses[s]}</option>)}</select></label>
          <label>挂号信号 / 单号<input className="mz-input" value={track.tracking_no || ''} onChange={e => setTrack(p => ({ ...p, tracking_no: e.target.value }))} placeholder="RR 1234 5678 9DE" /></label>
          <label>邮资（分）<input className="mz-input" type="number" value={track.cost_cents ?? ''} onChange={e => setTrack(p => ({ ...p, cost_cents: e.target.value === '' ? null : Number(e.target.value) }))} /></label>
          <label>回执 / 投递证明<label className="mz-btn mz-btn-s" style={{ cursor: 'pointer' }}>上传<input type="file" accept="image/*,application/pdf" hidden onChange={async e => { const f = e.target.files[0]; e.target.value = ''; if (f) try { const x = await upload(f, token); setTrack(p => ({ ...p, _proof: x.id, _proofName: x.filename })); } catch (err) { toast(err.message, 'err'); } }} /></label>{track._proofName && <span className="mj-tag ok">{track._proofName}</span>}</label>
          <label className="cb-wide">备注<input className="mz-input" value={track.notes || ''} onChange={e => setTrack(p => ({ ...p, notes: e.target.value }))} /></label>
        </div>
      </Modal>}
    </>
  );
}

function Accounts({ token, meta, toast, onChanged }) {
  const [rows, setRows] = useState(null);
  const [edit, setEdit] = useState(null);
  const load = () => api(`${A}/accounts`, { token }).then(setRows).catch(e => toast(e.message, 'err'));
  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const test = async a => { try { const r = await api(`${A}/accounts/${a.id}/test`, { method: 'POST', token }); toast(r.ok ? '连接正常' : `失败：${r.error}`, r.ok ? 'ok' : 'err'); load(); } catch (e) { toast(e.message, 'err'); } };
  const testImap = async a => { try { const r = await api(`${A}/accounts/${a.id}/test-imap`, { method: 'POST', token }); toast(r.ok ? `收信正常，收件箱里有 ${r.messages ?? '?'} 封${a.imap_enabled ? '' : '——记得在「编辑」里勾选「启用收信」'}` : `收信失败：${r.error}`, r.ok ? 'ok' : 'err'); load(); } catch (e) { toast(e.message, 'err'); } };
  const save = async () => {
    try { const body = { ...edit }; delete body.id; delete body.has_password; delete body.last_error; delete body.last_test_at; delete body.imap_last_uid; delete body.imap_last_sync_at; delete body.imap_last_error; delete body.inbox_unread; if (!body.password) delete body.password; if (!body.imap_host) body.imap_host = null; if (!body.imap_port) body.imap_port = null;
      await api(edit.id ? `${A}/accounts/${edit.id}` : `${A}/accounts`, { method: edit.id ? 'PUT' : 'POST', token, body }); toast('已保存', 'ok'); setEdit(null); load(); onChanged(); } catch (e) { toast(e.message, 'err'); }
  };
  return (
    <div className="mz-card">
      <div className="cb-actions"><button className="mz-btn mz-btn-p" onClick={() => setEdit({ name: '', address: '', display_name: '', owner_dept: 'fin', smtp_host: '', smtp_port: 587, smtp_security: 'starttls', username: '', password: '', imap_host: '', imap_port: 993, imap_security: 'ssl', imap_enabled: false, signature: '', reply_to: '', is_default: false, active: true })}>登记邮箱</button>
        <span className="mz-muted">Microsoft 365：smtp.office365.com 587 STARTTLS（需要应用密码或关闭安全默认值）· Google Workspace：smtp.gmail.com 587 STARTTLS（应用专用密码）· IONOS / Strato：见服务商说明。密码加密保存，不会再显示。</span></div>
      {!rows ? <Loading /> : (
        <div className="mz-scroll" style={{ marginTop: 10 }}><table className="ws-t" style={{ width: '100%' }}>
          <thead><tr><th>名称</th><th>地址</th><th>部门</th><th>SMTP</th><th>默认</th><th>最近测试</th><th /></tr></thead>
          <tbody>{rows.map(a => <tr key={a.id}><td>{a.name}</td><td>{a.address}</td><td>{meta.depts[a.owner_dept]}</td><td className="mz-muted">{a.smtp_host}:{a.smtp_port} {a.smtp_security}</td><td>{a.is_default ? '✓' : ''}</td>
            <td>{a.last_error ? <span className="mj-tag bad" title={a.last_error}>失败</span> : a.last_test_at ? <span className="mj-tag ok">正常 {de(a.last_test_at)}</span> : <span className="mz-muted">未测</span>}</td>
            <td><div className="cb-actions"><button className="mz-btn mz-btn-s" onClick={() => test(a)}>测试连接</button>{a.imap_host && <button className="mz-btn mz-btn-s" onClick={() => testImap(a)} title={a.imap_last_error ? `上次收信失败：${a.imap_last_error}` : a.imap_last_sync_at ? `上次收信 ${de(a.imap_last_sync_at)}` : '还没收过信'}>测试收信{a.imap_enabled ? '' : '（未启用）'}</button>}<button className="mz-btn mz-btn-s" onClick={() => setEdit({ ...a, password: '' })}>编辑</button></div></td></tr>)}</tbody>
        </table></div>
      )}
      {edit && <Modal title={edit.id ? '编辑邮箱' : '登记邮箱'} onClose={() => setEdit(null)} footer={<><button className="mz-btn" onClick={() => setEdit(null)}>取消</button><button className="mz-btn mz-btn-p" disabled={!edit.name || !edit.address || !edit.smtp_host} onClick={save}>保存</button></>}>
        <div className="cb-form">
          {[['name', '名称（财务邮箱）'], ['address', '邮箱地址'], ['display_name', '显示名（Yuan Bo GmbH Buchhaltung）'], ['smtp_host', 'SMTP 主机'], ['username', '用户名（通常 = 邮箱）'], ['reply_to', '回复地址（可空）']].map(([k, l]) => <label key={k}>{l}<input className="mz-input" value={edit[k] || ''} onChange={e => setEdit(p => ({ ...p, [k]: e.target.value }))} /></label>)}
          <label>密码{edit.has_password && <span className="mz-muted">（已保存，留空不改）</span>}<input className="mz-input" type="password" value={edit.password || ''} onChange={e => setEdit(p => ({ ...p, password: e.target.value }))} /></label>
          <label>端口<input className="mz-input" type="number" value={edit.smtp_port} onChange={e => setEdit(p => ({ ...p, smtp_port: Number(e.target.value) }))} /></label>
          <label>加密<select className="mz-select" value={edit.smtp_security} onChange={e => setEdit(p => ({ ...p, smtp_security: e.target.value }))}><option value="starttls">STARTTLS (587)</option><option value="ssl">SSL (465)</option><option value="none">无（仅内网）</option></select></label>
          <div className="cb-wide mz-muted" style={{ marginTop: 4 }}><b>收信（IMAP，只读）</b>——填了主机并勾选「启用收信」后，系统每 10 分钟把这个邮箱的新邮件读进「收件箱」；邮箱里的原件不会被标已读或删除。Microsoft 365：outlook.office365.com 993 SSL · Google：imap.gmail.com 993 SSL · IONOS：imap.ionos.de 993 SSL。用户名和密码同上。</div>
          <label>IMAP 主机<input className="mz-input" value={edit.imap_host || ''} onChange={e => setEdit(p => ({ ...p, imap_host: e.target.value }))} placeholder="imap.example.com" /></label>
          <label>IMAP 端口<input className="mz-input" type="number" value={edit.imap_port ?? ''} onChange={e => setEdit(p => ({ ...p, imap_port: e.target.value === '' ? null : Number(e.target.value) }))} placeholder="993" /></label>
          <label>IMAP 加密<select className="mz-select" value={edit.imap_security || 'ssl'} onChange={e => setEdit(p => ({ ...p, imap_security: e.target.value }))}><option value="ssl">SSL (993)</option><option value="starttls">STARTTLS (143)</option><option value="none">无（仅内网）</option></select></label>
          <label style={{ flexDirection: 'row', alignItems: 'center', gap: 8 }}><input type="checkbox" checked={!!edit.imap_enabled} onChange={e => setEdit(p => ({ ...p, imap_enabled: e.target.checked }))} />启用收信（自动每 10 分钟同步到收件箱）</label>
          <label>部门<select className="mz-select" value={edit.owner_dept} onChange={e => setEdit(p => ({ ...p, owner_dept: e.target.value }))}>{Object.entries(meta.depts).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
          <label className="cb-wide">签名<textarea className="mz-input as-q" rows="3" value={edit.signature || ''} onChange={e => setEdit(p => ({ ...p, signature: e.target.value }))} /></label>
          <label style={{ flexDirection: 'row', alignItems: 'center', gap: 8 }}><input type="checkbox" checked={!!edit.is_default} onChange={e => setEdit(p => ({ ...p, is_default: e.target.checked }))} />默认邮箱</label>
          <label style={{ flexDirection: 'row', alignItems: 'center', gap: 8 }}><input type="checkbox" checked={edit.active !== false} onChange={e => setEdit(p => ({ ...p, active: e.target.checked }))} />启用</label>
        </div>
      </Modal>}
    </div>
  );
}
