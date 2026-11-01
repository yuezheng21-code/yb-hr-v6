import { useEffect, useMemo, useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';
import { openFile, saveFile } from './PersonnelFile.jsx';

const A = '/api/v1/cash';
const eur = v => `€${Number(v || 0).toLocaleString('de-DE', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const iso = d => d.toISOString().slice(0, 10);
const daysAgo = n => { const d = new Date(); d.setDate(d.getDate() - n); return iso(d); };
const lastMonth = () => { const d = new Date(); d.setDate(0); return d.toISOString().slice(0, 7); };

/**
 * 现金账（Kassenbuch）: one book per cash box. Custodians book their box; finance sees every box, pays vouchers
 * in cash, closes boxes and recovers worker advances on the payslip. Nothing is edited or deleted: a wrong
 * entry is reversed (冲销) and both stay visible; a day closes with the cash count.
 */
export default function CashBook({ token, user }) {
  const toast = useToast();
  const [meta, setMeta] = useState(null);
  const [boxes, setBoxes] = useState(null);
  const [boxId, setBoxId] = useState(null);
  const [tab, setTab] = useState('book');
  const [editBox, setEditBox] = useState(null);
  const payroll = ['admin', 'fin', 'hr'].includes(user?.role);

  const loadBoxes = () => api(`${A}/boxes`, { token }).then(list => { setBoxes(list); setBoxId(id => id || list.find(b => b.status === 'active')?.id || list[0]?.id || null); })
    .catch(e => toast(e.message, 'err'));
  useEffect(() => {
    api(`${A}/meta`, { token }).then(setMeta).catch(e => toast(e.message, 'err'));
    loadBoxes();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  if (!meta || !boxes) return <Loading />;
  const box = boxes.find(b => b.id === boxId);
  return (
    <div className="mz">
      <div className="mz-head">
        <div><div className="mz-title">现金账</div>
          <div className="mz-sub">每个现金箱一本账 · 收据拍照 · 每天点钞日结 · 记错了冲销（不删不改）· 工人预支从工资扣回</div></div>
        {meta.is_fin && <button className="mz-btn mz-btn-p" onClick={() => setEditBox({ code: '', name: '', warehouse_code: '', custodian_username: '', datev_account: '1000', opening_balance: 0, opening_date: iso(new Date()), max_balance: '' })}>新建现金箱</button>}
      </div>
      {(meta.is_fin || payroll) && <div className="tb">
        <button className={`tbn ${tab === 'book' ? 'on' : ''}`} onClick={() => setTab('book')}>现金箱</button>
        {payroll && <button className={`tbn ${tab === 'advances' ? 'on' : ''}`} onClick={() => setTab('advances')}>工人预支</button>}
      </div>}
      {tab === 'advances' ? <Advances token={token} toast={toast} /> : <>
        {!boxes.length && <div className="mz-empty">{meta.is_fin ? '还没有现金箱：点右上角「新建现金箱」，比如公司保险柜、每个仓库的备用金。' : '你还不是任何现金箱的保管人，请联系财务。'}</div>}
        <div className="cb-boxes">{boxes.map(b => (
          <button key={b.id} className={`cb-box${b.id === boxId ? ' on' : ''}${b.status !== 'active' ? ' off' : ''}`} onClick={() => setBoxId(b.id)}>
            <div className="cb-box-h"><b>{b.name}</b><span className="mz-muted">{b.code}{b.warehouse_code ? ` · ${b.warehouse_code}` : ''}</span></div>
            <div className="cb-box-v">{eur(b.balance)}</div>
            <div className="cb-box-f">
              <span>保管人 {b.custodian_name || b.custodian_username || '—'}</span>
              {b.status !== 'active' ? <span className="mj-tag">已停用</span>
                : b.today_counted ? <span className="mj-tag ok">今天已点钞</span> : <span className="mj-tag warn">今天未点钞</span>}
              {b.over_limit && <span className="mj-tag bad">超过限额，请存银行</span>}
            </div>
          </button>
        ))}</div>
        {box && <Book key={box.id} box={box} meta={meta} token={token} toast={toast} onChanged={loadBoxes} onEdit={() => setEditBox(box)} />}
      </>}
      {editBox && <BoxForm data={editBox} token={token} toast={toast} onClose={() => setEditBox(null)} onSaved={b => { setEditBox(null); setBoxId(b.id); loadBoxes(); }} />}
    </div>
  );
}

function Book({ box, meta, token, toast, onChanged, onEdit }) {
  const [range, setRange] = useState([daysAgo(31), iso(new Date())]);
  const [data, setData] = useState(null);
  const [form, setForm] = useState(null);  // 'in' | 'out' | 'doc' | 'count'
  const load = () => api(`${A}/boxes/${box.id}/entries?date_from=${range[0]}&date_to=${range[1]}`, { token }).then(setData).catch(e => toast(e.message, 'err'));
  useEffect(() => { load(); }, [range[0], range[1]]); // eslint-disable-line react-hooks/exhaustive-deps
  const done = () => { setForm(null); load(); onChanged(); };

  const storno = async e => {
    const reason = window.prompt(`冲销 ${e.entry_no}（${e.direction === 'in' ? '+' : '-'}${eur(e.amount)} ${e.description}）\n会在今天记一笔反向流水，原记录保留。冲销原因：`);
    if (!reason) return;
    try { await api(`${A}/entries/${e.id}/storno`, { method: 'POST', token, body: { reason } }); toast('已冲销', 'ok'); done(); } catch (x) { toast(x.message, 'err'); }
  };
  const active = box.status === 'active';
  const needsReceipt = Object.fromEntries((meta.categories || []).map(c => [c.key, c.needs_receipt]));
  const live = (data?.entries || []).filter(e => !e.cancelled_by_id && !e.storno_of_id);
  const noReceipt = live.filter(e => e.direction === 'out' && needsReceipt[e.category] && !e.receipt_file_ids.length && !e.no_receipt_reason).length;
  const monthEnd = new Date().getDate() >= 25;
  const steps = data ? [
    { label: '记流水', sub: `${live.length} 笔`, state: live.length ? 'done' : 'cur', help: '每笔现金当天记：「+ 记收入」「− 记支出」。记错了不要改，用「冲销」反向记一笔，两笔都留着。' },
    { label: '收据', sub: noReceipt ? `${noReceipt} 笔支出没有收据` : '齐全', state: noReceipt ? 'bad' : live.length ? 'done' : 'todo', help: '每笔支出都要有收据照片；实在没有的写「自制凭证」原因（GoBD 要求）。' },
    { label: '点钞日结', sub: box.today_counted ? '今天已日结' : box.last_count_date ? `上次 ${box.last_count_date}` : '还没日结过', state: box.today_counted ? 'done' : 'cur', help: '下班前点「点钞日结」：数现金、填面额，系统和账面比对，差异要写原因。日结过的日期之前不能再补记。' },
    { label: '限额', sub: box.over_limit ? `余额 ${eur(box.balance)} 超过上限` : `余额 ${eur(box.balance)}`, state: box.over_limit ? 'bad' : 'done', help: '余额超过现金箱上限时存到银行，记一笔「存入银行」支出；上限在「设置」里。' },
    { label: '月末交财务', sub: data.closed_until ? `已日结到 ${data.closed_until}` : '', state: monthEnd && active ? 'cur' : 'todo', help: '月末「导出现金账 CSV」连同收据交财务；财务在「DATEV / 税务」页导出现金账记账凭证给税务师。' },
  ] : null;
  return (
    <div className="mz-card" style={{ marginTop: 14 }}>
      {steps && <ProcessGuide title={`现金箱 ${box.code} 的流程`} page="现金账" path="/cash-book" token={token} steps={steps}
        facts={{ 余额: box.balance, 收入: data.total_in, 支出: data.total_out, 已日结到: data.closed_until, 上限: box.max_balance }}
        warnings={[box.over_limit ? '余额超过现金箱上限' : '', noReceipt ? `${noReceipt} 笔支出没有收据` : ''].filter(Boolean)} />}
      <div className="cb-actions">
        {active && <>
          <button className="mz-btn mz-btn-p" onClick={() => setForm('in')}>+ 记收入</button>
          <button className="mz-btn mz-btn-p" onClick={() => setForm('out')}>− 记支出</button>
          {meta.is_fin && <button className="mz-btn" onClick={() => setForm('doc')}>付凭证 / 收据入账</button>}
          <button className="mz-btn" onClick={() => setForm('count')}>点钞日结</button>
        </>}
        <span className="mz-grow" />
        <input className="mz-input" type="date" value={range[0]} onChange={e => setRange([e.target.value, range[1]])} />
        <span className="mz-muted">至</span>
        <input className="mz-input" type="date" value={range[1]} onChange={e => setRange([range[0], e.target.value])} />
        <button className="mz-btn" onClick={() => saveFile(`${A}/boxes/${box.id}/kassenbuch.csv?date_from=${range[0]}&date_to=${range[1]}`, token, `Kassenbuch_${box.code}.csv`).catch(e => toast(e.message, 'err'))}>导出现金账 CSV</button>
        {meta.is_fin && <button className="mz-btn" onClick={onEdit}>设置</button>}
      </div>
      {!data ? <Loading /> : <>
        <div className="mz-stats" style={{ margin: '12px 0' }}>
          <div className="mz-stat"><div className="mz-stat-v">{eur(data.opening)}</div><div className="mz-stat-l">期初 {data.date_from}</div></div>
          <div className="mz-stat"><div className="mz-stat-v" style={{ color: 'var(--gn)' }}>+{eur(data.total_in)}</div><div className="mz-stat-l">收入</div></div>
          <div className="mz-stat"><div className="mz-stat-v" style={{ color: 'var(--rd)' }}>−{eur(data.total_out)}</div><div className="mz-stat-l">支出</div></div>
          <div className="mz-stat"><div className="mz-stat-v">{eur(data.closing)}</div><div className="mz-stat-l">期末 {data.date_to}</div></div>
          <div className="mz-stat"><div className="mz-stat-v">{data.closed_until || '—'}</div><div className="mz-stat-l">已日结到（之前不能补记）</div></div>
        </div>
        <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
          <thead><tr><th>编号</th><th>日期</th><th>类别</th><th>摘要</th><th>对方 / 员工</th><th style={{ textAlign: 'right' }}>收入</th><th style={{ textAlign: 'right' }}>支出</th><th style={{ textAlign: 'right' }}>余额</th><th>收据</th><th>记账人</th><th /></tr></thead>
          <tbody>{data.entries.map(e => (
            <tr key={e.id} className={e.cancelled_by_id ? 'cb-void' : e.storno_of_id ? 'cb-rev' : ''}>
              <td>{e.entry_no}</td><td>{e.entry_date}</td><td>{e.category_label}</td>
              <td>{e.description}{e.cancelled_by_id && <div className="mz-muted">已冲销：{e.storno_reason}</div>}</td>
              <td>{e.employee_name || e.counterparty || ''}</td>
              <td style={{ textAlign: 'right', color: 'var(--gn)' }}>{e.direction === 'in' ? eur(e.amount) : ''}</td>
              <td style={{ textAlign: 'right', color: 'var(--rd)' }}>{e.direction === 'out' ? eur(e.amount) : ''}</td>
              <td style={{ textAlign: 'right' }}>{eur(e.balance)}</td>
              <td>{e.receipt_file_ids.map((f, i) => <button key={f} className="mz-link" onClick={() => openFile(`${A}/entries/${e.id}/receipts/${f}`, token).catch(x => toast(x.message, 'err'))}>收据{i + 1} </button>)}
                {!e.receipt_file_ids.length && e.no_receipt_reason && <span className="mz-muted" title={e.no_receipt_reason}>自制凭证</span>}</td>
              <td className="mz-muted">{e.created_by}</td>
              <td>{active && !e.cancelled_by_id && !e.storno_of_id && e.category !== 'difference' && <button className="mz-btn mz-btn-s" onClick={() => storno(e)}>冲销</button>}</td>
            </tr>
          ))}</tbody>
        </table></div>
        {!data.entries.length && <div className="mz-empty">这段时间没有现金流水</div>}
        {!!data.counts.length && <>
          <h4 style={{ margin: '18px 0 6px' }}>点钞记录</h4>
          <table className="ws-t" style={{ width: '100%' }}>
            <thead><tr><th>日期</th><th style={{ textAlign: 'right' }}>账面</th><th style={{ textAlign: 'right' }}>清点</th><th style={{ textAlign: 'right' }}>差异</th><th>原因</th><th>点钞人</th></tr></thead>
            <tbody>{data.counts.map(c => <tr key={c.count_date}><td>{c.count_date}</td><td style={{ textAlign: 'right' }}>{eur(c.book_balance)}</td><td style={{ textAlign: 'right' }}>{eur(c.counted)}</td>
              <td style={{ textAlign: 'right', color: c.difference ? 'var(--rd)' : undefined }}>{c.difference ? (c.difference > 0 ? '+' : '') + eur(c.difference) : '无'}</td><td>{c.note || ''}</td><td>{c.counted_by}</td></tr>)}</tbody>
          </table>
        </>}
      </>}
      {(form === 'in' || form === 'out') && <EntryForm box={box} meta={meta} direction={form} token={token} toast={toast} onClose={() => setForm(null)} onDone={done} />}
      {form === 'doc' && <DocumentPay box={box} token={token} toast={toast} onClose={() => setForm(null)} onDone={done} />}
      {form === 'count' && <CountForm box={box} meta={meta} token={token} toast={toast} onClose={() => setForm(null)} onDone={done} />}
    </div>
  );
}

function EntryForm({ box, meta, direction, token, toast, onClose, onDone }) {
  const cats = meta.categories.filter(c => c.direction === direction && !c.system && !c.needs_document);
  const [v, setV] = useState({ category: cats[0]?.key, amount: '', entry_date: iso(new Date()), description: '', counterparty: '', employee_id: '', no_receipt_reason: '' });
  const [files, setFiles] = useState([]);
  const [emps, setEmps] = useState([]);
  const [busy, setBusy] = useState(false);
  const cat = cats.find(c => c.key === v.category) || {};
  useEffect(() => { api(`${A}/employee-options`, { token }).then(setEmps).catch(() => {}); }, [token]);
  const set = (k, x) => setV(p => ({ ...p, [k]: x }));

  const upload = async file => {
    if (!file) return;
    const form = new FormData(); form.append('file', file);
    try {
      const r = await fetch(`${A}/receipts`, { method: 'POST', body: form, credentials: 'same-origin', headers: token ? { Authorization: 'Bearer ' + token } : {} });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || '上传失败');
      const f = await r.json(); setFiles(p => [...p, f]); toast('收据已上传', 'ok');
    } catch (e) { toast(e.message, 'err'); }
  };
  const save = async () => {
    setBusy(true);
    try {
      await api(`${A}/boxes/${box.id}/entries`, { method: 'POST', token, body: {
        direction, category: v.category, amount: Number(String(v.amount).replace(',', '.')), entry_date: v.entry_date,
        description: v.description, counterparty: v.counterparty || null, employee_id: v.employee_id ? Number(v.employee_id) : null,
        receipt_file_ids: files.map(f => f.id), no_receipt_reason: v.no_receipt_reason || null,
      } });
      toast('已记账', 'ok'); onDone();
    } catch (e) { toast(e.message, 'err'); } finally { setBusy(false); }
  };
  return (
    <Modal title={`${direction === 'in' ? '记收入' : '记支出'} · ${box.name}（余额 ${eur(box.balance)}）`} onClose={onClose}
      footer={<><button className="mz-btn" onClick={onClose}>取消</button><button className="mz-btn mz-btn-p" disabled={busy || !v.amount || !v.description} onClick={save}>记账</button></>}>
      <div className="cb-form">
        <label>类别<select className="mz-select" value={v.category} onChange={e => set('category', e.target.value)}>{cats.map(c => <option key={c.key} value={c.key}>{c.label} · {c.label_de}</option>)}</select></label>
        <label>金额 €<input className="mz-input" inputMode="decimal" value={v.amount} onChange={e => set('amount', e.target.value)} autoFocus /></label>
        <label>日期<input className="mz-input" type="date" value={v.entry_date} max={iso(new Date())} onChange={e => set('entry_date', e.target.value)} /></label>
        {cat.needs_employee
          ? <label>员工<select className="mz-select" value={v.employee_id} onChange={e => set('employee_id', e.target.value)}><option value="">请选择</option>{emps.map(e => <option key={e.id} value={e.id}>{e.name} · {e.emp_no}</option>)}</select></label>
          : <label>对方（商店 / 人）<input className="mz-input" value={v.counterparty} onChange={e => set('counterparty', e.target.value)} /></label>}
        <label className="cb-wide">用途 / 摘要<input className="mz-input" value={v.description} onChange={e => set('description', e.target.value)} placeholder={cat.key === 'advance' ? '例：10 月工资预支' : '例：胶带、饮用水、叉车加油'} /></label>
        <div className="cb-wide">
          <label className="mz-btn" style={{ cursor: 'pointer' }}>拍照 / 上传收据<input type="file" accept="image/*,application/pdf" capture="environment" hidden onChange={e => { upload(e.target.files[0]); e.target.value = ''; }} /></label>
          {files.map(f => <span key={f.id} className="mj-tag ok" style={{ marginLeft: 8 }}>{f.filename}</span>)}
        </div>
        {cat.needs_receipt && !files.length && <label className="cb-wide">没有收据的原因（作为自制凭证 Eigenbeleg）<input className="mz-input" value={v.no_receipt_reason} onChange={e => set('no_receipt_reason', e.target.value)} placeholder="例：停车费机器不出票" /></label>}
        {cat.key === 'advance' && <p className="mz-muted cb-wide">预支会出现在「工人预支」里，由财务 / 人事写进工资条扣回。请让工人在纸质收条上签字后拍照上传。</p>}
        <p className="mz-muted cb-wide">记错了不能修改，只能冲销后重记；日结点钞之后当天不能再补记。</p>
      </div>
    </Modal>
  );
}

function DocumentPay({ box, token, toast, onClose, onDone }) {
  const [docs, setDocs] = useState(null);
  const [on, setOn] = useState(iso(new Date()));
  useEffect(() => { api(`${A}/open-documents`, { token }).then(setDocs).catch(e => toast(e.message, 'err')); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const pay = async d => {
    try { await api(`${A}/boxes/${box.id}/entries`, { method: 'POST', token, body: { direction: d.direction === 'payable' ? 'out' : 'in', amount: d.gross, category: d.direction === 'payable' ? 'document_payment' : 'document_receipt', description: d.document_no || '凭证', finance_document_id: d.id, entry_date: on } });
      toast(`${d.document_no} 已记进现金账`, 'ok'); onDone(); } catch (e) { toast(e.message, 'err'); }
  };
  return (
    <Modal wide title={`凭证用现金收付 · ${box.name}`} onClose={onClose}>
      <p className="mz-muted" style={{ marginTop: 0 }}>已登记、未付款的费用 / 报销 / 供应商 / 退款凭证，用现金付了就点「现金付款」，凭证自动变成已付；现金收据点「收款入箱」。
        日期 <input className="mz-input" type="date" value={on} max={iso(new Date())} onChange={e => setOn(e.target.value)} style={{ width: 150 }} /></p>
      {!docs ? <Loading /> : !docs.length ? <div className="mz-empty">没有待现金收付的凭证</div> : (
        <table className="ws-t" style={{ width: '100%' }}>
          <thead><tr><th>凭证号</th><th>日期</th><th>对方</th><th>类别</th><th style={{ textAlign: 'right' }}>金额</th><th /></tr></thead>
          <tbody>{docs.map(d => <tr key={d.id}><td>{d.document_no}</td><td>{d.document_date}</td><td>{d.party_name}</td><td>{d.category || d.doc_type}</td>
            <td style={{ textAlign: 'right' }}>{eur(d.gross)}</td>
            <td><button className="mz-btn mz-btn-s mz-btn-p" onClick={() => pay(d)}>{d.direction === 'payable' ? '现金付款' : '收款入箱'}</button></td></tr>)}</tbody>
        </table>
      )}
    </Modal>
  );
}

function CountForm({ box, meta, token, toast, onClose, onDone }) {
  const [n, setN] = useState({});
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const total = useMemo(() => Math.round(meta.denominations.reduce((s, d) => s + Number(d) * (Number(n[d]) || 0), 0) * 100) / 100, [n, meta.denominations]);
  const diff = Math.round((total - box.balance) * 100) / 100;
  const save = async () => {
    setBusy(true);
    try {
      const r = await api(`${A}/boxes/${box.id}/counts`, { method: 'POST', token, body: { denominations: Object.fromEntries(Object.entries(n).filter(([, x]) => Number(x) > 0).map(([k, x]) => [k, Number(x)])), note: note || null } });
      toast(r.difference ? `已日结，差异 ${eur(r.difference)} 已记账` : '已日结，账实相符', 'ok'); onDone();
    } catch (e) { toast(e.message, 'err'); } finally { setBusy(false); }
  };
  return (
    <Modal title={`点钞日结 · ${box.name}`} onClose={onClose}
      footer={<><button className="mz-btn" onClick={onClose}>取消</button><button className="mz-btn mz-btn-p" disabled={busy || (diff !== 0 && note.trim().length < 2)} onClick={save}>确认日结</button></>}>
      <p className="mz-muted" style={{ marginTop: 0 }}>数一下箱子里每种面额有几张 / 几枚。日结之后今天不能再补记；有差异要写原因，系统自动记一笔「点钞差异」。</p>
      <div className="cb-denoms">{meta.denominations.map(d => (
        <label key={d}><span>{Number(d) >= 5 ? `${d} € 纸币` : `${Number(d) < 1 ? Number(d) * 100 + ' ct' : d + ' €'} 硬币`}</span>
          <input className="mz-input" type="number" min="0" inputMode="numeric" value={n[d] || ''} onChange={e => setN(p => ({ ...p, [d]: e.target.value }))} /></label>
      ))}</div>
      <div className="mz-stats" style={{ margin: '12px 0' }}>
        <div className="mz-stat"><div className="mz-stat-v">{eur(total)}</div><div className="mz-stat-l">清点合计</div></div>
        <div className="mz-stat"><div className="mz-stat-v">{eur(box.balance)}</div><div className="mz-stat-l">账面余额</div></div>
        <div className="mz-stat"><div className="mz-stat-v" style={{ color: diff ? 'var(--rd)' : 'var(--gn)' }}>{diff ? (diff > 0 ? '+' : '') + eur(diff) : '相符'}</div><div className="mz-stat-l">差异</div></div>
      </div>
      {diff !== 0 && <label className="cb-form"><span className="cb-wide">差异原因（必填）<input className="mz-input" value={note} onChange={e => setNote(e.target.value)} placeholder="例：找零少给 / 漏记一张收据（漏记请先补记再点钞）" /></span></label>}
    </Modal>
  );
}

function BoxForm({ data, token, toast, onClose, onSaved }) {
  const isNew = !data.id;
  const [v, setV] = useState({ ...data, max_balance: data.max_balance ?? '', entity_id: data.entity_id || '' });
  const set = (k, x) => setV(p => ({ ...p, [k]: x }));
  // 集团公司: the box's cash entries go into that company's DATEV Buchungsstapel; several companies → must be chosen
  const [entities, setEntities] = useState([]);
  useEffect(() => { api('/api/v1/group/entities', { token }).then(setEntities).catch(() => {}); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const activeEntities = entities.filter(e => e.status === 'active');
  const multiEntity = activeEntities.length > 1;
  const onlyEntityId = activeEntities.length === 1 ? activeEntities[0].id : null;
  useEffect(() => { if (onlyEntityId) setV(p => (p.entity_id ? p : { ...p, entity_id: onlyEntityId })); }, [onlyEntityId]);
  const needEntity = multiEntity && !v.entity_id;
  const save = async (extra = {}) => {
    if (needEntity && !extra.status) { toast('请先选「公司」：这个现金箱是哪家公司的现金（有多家公司时必须选，否则现金流水不会进 DATEV）', 'err'); return; }
    try {
      const entity_id = v.entity_id ? Number(v.entity_id) : null;
      const body = isNew
        ? { code: v.code, name: v.name, entity_id, warehouse_code: v.warehouse_code || null, custodian_username: v.custodian_username || null, datev_account: v.datev_account || null,
            opening_balance: Number(v.opening_balance || 0), opening_date: v.opening_date, max_balance: v.max_balance ? Number(v.max_balance) : null }
        : { name: v.name, ...(entity_id ? { entity_id } : {}), warehouse_code: v.warehouse_code || '', custodian_username: v.custodian_username || '', datev_account: v.datev_account || '', max_balance: v.max_balance ? Number(v.max_balance) : 0, ...extra };
      const b = await api(isNew ? `${A}/boxes` : `${A}/boxes/${data.id}`, { method: isNew ? 'POST' : 'PUT', token, body });
      toast('已保存', 'ok'); onSaved(b);
    } catch (e) { toast(e.message, 'err'); }
  };
  return (
    <Modal title={isNew ? '新建现金箱' : `现金箱设置 · ${data.code}`} onClose={onClose}
      footer={<>{!isNew && data.status === 'active' && <button className="mz-btn" onClick={() => window.confirm('停用这个现金箱？余额必须为 0。') && save({ status: 'closed' })}>停用</button>}
        {!isNew && data.status !== 'active' && <button className="mz-btn" onClick={() => save({ status: 'active' })}>重新启用</button>}
        <button className="mz-btn mz-btn-p" onClick={() => save()}>保存</button></>}>
      <div className="cb-form">
        {isNew && <label>编号<input className="mz-input" value={v.code} onChange={e => set('code', e.target.value.toUpperCase())} placeholder="HQ / DUS1" /></label>}
        <label>名称<input className="mz-input" value={v.name} onChange={e => set('name', e.target.value)} placeholder="公司保险柜 / 杜塞仓备用金" /></label>
        {entities.length > 0 && <label>公司（谁的现金）{multiEntity && <span style={{ color: 'var(--bad)' }}> *必选</span>}
          <select className="mz-select" value={v.entity_id || ''} onChange={e => set('entity_id', e.target.value ? Number(e.target.value) : '')} style={needEntity ? { borderColor: 'var(--bad)' } : undefined}>
            <option value="">{multiEntity ? '请选择公司' : '不指定公司'}</option>
            {activeEntities.map(e => <option key={e.id} value={e.id}>{e.name}</option>)}
            {v.entity_id && !activeEntities.some(e => e.id === v.entity_id) && <option value={v.entity_id}>{entities.find(e => e.id === v.entity_id)?.name || `#${v.entity_id}`}（已停用）</option>}
          </select></label>}
        {needEntity && <p className="cb-wide" style={{ color: 'var(--bad)', margin: 0 }}>有 {activeEntities.length} 家公司，每家公司的现金账分开交给税务师：没选公司的现金箱，流水不会进任何一家公司的 DATEV。{!isNew && '已有流水的现金箱选定公司后不能再换。'}</p>}
        <label>所在仓库代码<input className="mz-input" value={v.warehouse_code || ''} onChange={e => set('warehouse_code', e.target.value.toUpperCase())} /></label>
        <label>保管人账号<input className="mz-input" value={v.custodian_username || ''} onChange={e => set('custodian_username', e.target.value)} placeholder="登录用户名" /></label>
        <label>DATEV 现金科目<input className="mz-input" value={v.datev_account || ''} onChange={e => set('datev_account', e.target.value)} placeholder="SKR03 1000 / SKR04 1600" /></label>
        <label>余额上限 €（超过提醒存银行）<input className="mz-input" inputMode="decimal" value={v.max_balance} onChange={e => set('max_balance', e.target.value)} /></label>
        {isNew && <label>期初余额 €<input className="mz-input" inputMode="decimal" value={v.opening_balance} onChange={e => set('opening_balance', e.target.value)} /></label>}
        {isNew && <label>启用日期<input className="mz-input" type="date" value={v.opening_date} onChange={e => set('opening_date', e.target.value)} /></label>}
        <p className="mz-muted cb-wide">{isNew ? '期初余额和启用日期建好后不能再改（它们是账本的起点）；请先点清现金。' : '换保管人时请先点钞日结，再改保管人，交接双方签字。'}</p>
      </div>
    </Modal>
  );
}

function Advances({ token, toast }) {
  const [rows, setRows] = useState(null);
  const [all, setAll] = useState(false);
  const [deducting, setDeducting] = useState(null);
  const load = () => api(`${A}/advances?only_open=${!all}`, { token }).then(setRows).catch(e => toast(e.message, 'err'));
  useEffect(() => { load(); }, [all]); // eslint-disable-line react-hooks/exhaustive-deps
  const deduct = r => setDeducting(r);
  if (!rows) return <Loading />;
  return (
    <div className="mz-card">
      <p className="mz-muted" style={{ marginTop: 0 }}>预支 = 现金账里「工资预支」的支出；归还 = 「预支归还」的收入；工资扣回 = 写进工资条的「Verrechnung Vorschuss」。员工离职前请结清。
        <label style={{ marginLeft: 12 }}><input type="checkbox" checked={all} onChange={e => setAll(e.target.checked)} /> 显示已结清</label></p>
      {!rows.length ? <div className="mz-empty">没有未结清的预支</div> : (
        <table className="ws-t" style={{ width: '100%' }}>
          <thead><tr><th>员工</th><th style={{ textAlign: 'right' }}>预支</th><th style={{ textAlign: 'right' }}>现金归还</th><th style={{ textAlign: 'right' }}>工资扣回</th><th style={{ textAlign: 'right' }}>未结清</th><th>扣回记录</th><th /></tr></thead>
          <tbody>{rows.map(r => <tr key={r.employee_id}>
            <td>{r.name} <span className="mz-muted">{r.emp_no}</span>{r.status && r.status !== 'active' && <span className="mj-tag bad" style={{ marginLeft: 6 }}>已离职</span>}</td>
            <td style={{ textAlign: 'right' }}>{eur(r.given)}</td><td style={{ textAlign: 'right' }}>{eur(r.returned)}</td><td style={{ textAlign: 'right' }}>{eur(r.deducted)}</td>
            <td style={{ textAlign: 'right', fontWeight: 600 }}>{eur(r.open)}</td>
            <td className="mz-muted">{r.deductions.map(d => `${d.period} ${eur(d.amount)}${d.status === 'draft' ? '（草稿）' : ''}`).join('，')}</td>
            <td>{r.open > 0 && <button className="mz-btn mz-btn-s" onClick={() => deduct(r)}>从工资扣回</button>}</td>
          </tr>)}</tbody>
        </table>
      )}
      {deducting && <DeductDialog row={deducting} token={token} toast={toast} onClose={() => setDeducting(null)}
        onDone={() => { setDeducting(null); load(); }} />}
    </div>
  );
}

/**
 * 从工资扣回: month + amount; when the payroll cannot tell whose advance it is (open advances at several group companies,
 * or several payslips that month) the API answers 422 with the companies to choose from — they appear here as a select and
 * the same request is sent again with entity_id. An advance of another group company's cash box recovered on the
 * employer's payslip comes back with a note: the two companies settle it between them (Verrechnung).
 */
function DeductDialog({ row, token, toast, onClose, onDone }) {
  const [period, setPeriod] = useState(lastMonth());
  const [amount, setAmount] = useState(String(row.open));
  const [choice, setChoice] = useState(null);       // { message, options } from a 422 asking for entity_id
  const [entityId, setEntityId] = useState('');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);       // a recovery that needs a settlement between two companies
  const send = async () => {
    if (!/^\d{4}-\d{2}$/.test(period)) { toast('请选月份', 'err'); return; }
    if (choice && !entityId) { toast('请先选公司：是哪家公司付的这笔预支', 'err'); return; }
    setBusy(true);
    try {
      const x = await api(`${A}/advances/${row.employee_id}/deduct`, { method: 'POST', token,
        body: { period, amount: Number(String(amount).replace(',', '.')), ...(entityId ? { entity_id: Number(entityId) } : {}) } });
      toast(`已写进工资条 ${x.slip_no}，实发 ${eur(x.payout)}`, 'ok');
      if (x.note) setResult(x); else onDone();
    } catch (e) {
      if (e.status === 422 && e.detail?.field === 'entity_id') {
        setChoice({ message: e.message, options: e.detail.options || [] });
        setEntityId(o => ((e.detail.options || []).some(x => String(x.id) === String(o)) ? o : ''));
      } else toast(e.message, 'err');
    } finally { setBusy(false); }
  };
  if (result) {
    return (
      <Modal title={`已扣回 · ${row.name}`} onClose={onDone} footer={<button className="mz-btn mz-btn-p" onClick={onDone}>知道了</button>}>
        <p style={{ marginTop: 0 }}>已写进工资条 {result.slip_no}，实发 {eur(result.payout)}，还没结清 {eur(result.open)}。</p>
        <p className="mz-muted" style={{ marginBottom: 0 }}>{result.note}</p>
      </Modal>
    );
  }
  return (
    <Modal title={`从工资扣回预支 · ${row.name}`} onClose={onClose}
      footer={<><button className="mz-btn" onClick={onClose}>取消</button>
        <button className="mz-btn mz-btn-p" disabled={busy} onClick={send}>{choice ? '按所选公司扣回' : '扣回'}</button></>}>
      <div className="cb-form">
        <label>哪个月的工资条<input className="mz-input" type="month" value={period} onChange={e => setPeriod(e.target.value)} /></label>
        <label>扣回金额 €（未结清 {eur(row.open)}，可以分月扣）<input className="mz-input" inputMode="decimal" value={amount} onChange={e => setAmount(e.target.value)} /></label>
        {choice && <label className="cb-wide">公司（是哪家公司付的这笔预支） <span style={{ color: 'var(--bad)' }}>*必选</span>
          <select className="mz-select" value={entityId} onChange={e => setEntityId(e.target.value)} style={!entityId ? { borderColor: 'var(--bad)' } : undefined}>
            <option value="">请选择公司</option>
            {choice.options.map(o => <option key={o.id} value={o.id}>{o.name}{o.open > 0 ? `（未结清 ${eur(o.open)}）` : ''}</option>)}
          </select></label>}
        {choice && <p className="cb-wide" style={{ color: 'var(--bad)', margin: 0 }}>{choice.message}</p>}
        <p className="mz-muted cb-wide" style={{ margin: 0 }}>工资条草稿要先在「工资条」生成；已签发的工资条不能再扣，请选下个月。</p>
      </div>
    </Modal>
  );
}
