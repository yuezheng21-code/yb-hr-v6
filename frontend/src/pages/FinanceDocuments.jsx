import { useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import ProcessGuide from '../components/ProcessGuide.jsx';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { openFile, saveFile } from './PersonnelFile.jsx';

const F = '/api/v1/finance';
const TYPES = {
  cash_receipt: '现金收据 / Quittung',
  customer_refund: '客户退款凭证 / Rückzahlung',
  supplier_invoice: '供应商进项发票 / Eingangsrechnung',
  expense_voucher: '开支凭证 / Ausgabenbeleg',
  reimbursement_voucher: '报销凭证 / Auslagenerstattung',
  commission_invoice: '佣金账单 / Provisionsbeleg',
  commission_statement: '佣金结算 / Provisionsabrechnung',
};
const STATUS = { draft: '草稿', recorded: '已登记', paid: '已付款', cancelled: '已取消' };
const eur = (v) => '€' + Number(v || 0).toLocaleString('de-DE', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const today = () => new Date().toISOString().slice(0, 10);
const initialLine = (cash = false) => ({ description: '', qty: 1, unit: 'pauschal', unit_price: 0, vat_rate: cash ? 0 : 19 });

function newDocument(type = 'expense_voucher') {
  const cash = type === 'cash_receipt';
  const refund = type === 'customer_refund';
  return {
    doc_type: type, direction: cash ? 'receivable' : 'payable',
    party_name: '', party_address: '', party_country: 'DE', party_vat_id: '', party_email: '',
    employee_id: null, related_invoice_id: null, source_doc_no: '', document_date: today(),
    service_from: null, service_to: null, due_date: null, category: refund ? '客户退款' : '',
    payment_method: cash ? 'cash' : 'bank_transfer', tax_treatment: cash || refund ? 'no_vat' : 'standard',
    lines: [initialLine(cash || refund)], notes: '', proof_explanation: '',
  };
}

export default function FinanceDocuments({ token, user }) {
  const toast = useToast();
  const [rows, setRows] = useState(null);
  const [employees, setEmployees] = useState([]);
  const [invoices, setInvoices] = useState([]);
  const [active, setActive] = useState(null);
  const [createForm, setCreateForm] = useState(null);
  const [filter, setFilter] = useState('');
  const [entityFilter, setEntityFilter] = useState('');   // '' = all · 'none' = 未指定公司 · id
  const canWrite = ['admin', 'fin'].includes(user?.role);
  // 集团公司: each voucher belongs to one GmbH's DATEV Buchungsstapel; several companies → must be chosen
  const [entities, setEntities] = useState([]);
  const activeEntities = entities.filter(e => e.status === 'active');
  const multiEntity = activeEntities.length > 1;
  const entityName = id => { const e = entities.find(x => x.id === id); return e ? (e.short_name || e.name) : ''; };

  const [cashBoxes, setCashBoxes] = useState([]);
  const load = () => api(`${F}/documents`, { token }).then(setRows).catch(e => toast(e.message, 'err'));
  /** Cash goes through a cash box (现金账): one box → that one, several → ask. undefined = cancelled.
   *  Only boxes of the voucher's own company: each company's cash book holds only its own payments (DATEV follows the box). */
  const pickBox = (doc, force = false) => {
    const active = cashBoxes.filter(b => b.status === 'active');
    if (!active.length || (!force && doc.payment_method !== 'cash')) return null;
    const fits = b => (b.entity_id || null) === (doc.entity_id || null) || (!multiEntity && (!b.entity_id || !doc.entity_id));
    const open = active.filter(fits);
    if (!open.length) {
      // a new box only pays it when it opens on or before the payment date and already holds the cash
      const newBox = '（新建时「启用日期」要填收付日期当天或更早，否则会提示日期早于启用日'
        + (doc.direction === 'receivable' ? '）' : '；付款前先把现金记进去：「期初余额」填箱里实有的现金，或先记一笔收入，如从银行取现，否则会提示现金不够）');
      toast(doc.entity_id
        ? `「${entityName(doc.entity_id) || '这家公司'}」没有可用的现金箱：现金箱属于别的公司，不能收付这张票据的现金（会记到别的公司的账上）。`
          + `请先到「现金账」给这家公司建一个现金箱${newBox}，或把付款方式改成银行转账`
        : (doc.status === 'draft'
          ? '这张票据还没有选公司：请先在票据里选公司，再用那家公司的现金箱收付'
          : '这张票据没有公司（多半是票据还不分公司时登记的），已登记后不能再改公司，只能从不选公司的现金箱收付：'
            + `请到「现金账」新建一个不选公司的现金箱${newBox}。这张票据和这笔现金在 DATEV 检查里都列在「未指定公司」，请交给税务师手工记到对的公司`), 'err');
      return undefined;
    }
    if (open.length === 1) return open[0].id;
    const code = window.prompt(`现金从哪个现金箱收付？输入编号：\n${open.map(b => `${b.code}  ${b.name}（余额 €${b.balance}）`).join('\n')}`, open[0].code);
    if (!code) return undefined;
    const b = open.find(x => x.code === code.trim().toUpperCase());
    if (!b) { toast('没有这个现金箱', 'err'); return undefined; }
    return b.id;
  };
  useEffect(() => {
    load();
    api('/api/v1/cash/boxes', { token }).then(setCashBoxes).catch(() => {});
    api('/api/v1/group/entities', { token }).then(setEntities).catch(() => {});
    api(`${F}/employee-options`, { token }).then(setEmployees).catch(() => {});
    api(`${F}/invoices`, { token }).then(items => setInvoices(items.filter(x => x.kind === 'invoice' && ['issued', 'paid', 'cancelled'].includes(x.status) && x.document_type !== 'proforma'))).catch(() => {});
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  // ?open=<id> — e.g. 收件箱 › 打开票据 after 转费用票据: open that voucher once the list is there
  const [params, setParams] = useSearchParams();
  useEffect(() => {
    const want = Number(params.get('open'));
    if (!want || !rows) return;
    const hit = rows.find(r => r.id === want);
    (hit ? Promise.resolve(hit) : api(`${F}/documents/${want}`, { token })).then(setActive).catch(e => toast(e.message, 'err'));
    setParams(p => { const n = new URLSearchParams(p); n.delete('open'); return n; }, { replace: true });
  }, [rows]); // eslint-disable-line react-hooks/exhaustive-deps

  const shown = useMemo(() => (rows || []).filter(r => (!filter || r.doc_type === filter)
    && (!entityFilter || (entityFilter === 'none' ? !r.entity_id : r.entity_id === Number(entityFilter)))), [rows, filter, entityFilter]);
  const noEntity = multiEntity ? (rows || []).filter(r => !r.entity_id && r.status !== 'cancelled').length : 0;
  const totals = useMemo(() => ({
    draft: (rows || []).filter(r => r.status === 'draft').length,
    payable: (rows || []).filter(r => ['recorded', 'paid'].includes(r.status) && r.direction === 'payable' && r.status !== 'paid').reduce((a, r) => a + Number(r.gross || 0), 0),
    cash: (rows || []).filter(r => r.doc_type === 'cash_receipt' && r.status === 'recorded').reduce((a, r) => a + Number(r.gross || 0), 0),
  }), [rows]);

  const chooseType = (type) => setCreateForm({ ...newDocument(type), entity_id: activeEntities.length === 1 ? activeEntities[0].id : null });
  // 更正: a recorded voucher is locked; the correction is a new voucher linked to it (corrects_document_id), same party and
  // original invoice number, so the duplicate-invoice check does not refuse it. Lines start empty: only the difference goes in.
  const startCorrection = (doc) => {
    const keep = ['doc_type', 'direction', 'entity_id', 'party_name', 'party_address', 'party_country', 'party_vat_id', 'party_email',
      'employee_id', 'related_invoice_id', 'source_doc_no', 'category', 'payment_method', 'tax_treatment', 'service_from', 'service_to'];
    setActive(null);
    setCreateForm({ ...newDocument(doc.doc_type), ...Object.fromEntries(keep.map(k => [k, doc[k] ?? null])),
      lines: [{ ...initialLine(['cash_receipt', 'customer_refund'].includes(doc.doc_type)), description: `更正 ${doc.document_no}：` }],
      notes: `更正凭证，更正 ${doc.document_no}（${doc.document_date}）：`,
      corrects_document_id: doc.id, corrects_document_no: doc.document_no });
  };
  if (!rows) return <Loading />;
  const unpaid = rows.filter(r => r.status === 'recorded' && r.direction === 'payable');
  const steps = [
    { label: '录入凭证', sub: rows.length ? `${rows.length} 份` : '还没有', state: rows.length ? 'done' : 'cur', help: '「新建费用/票据」选模板（费用、报销、进项发票、佣金、退款、现金收据），填对方、金额、税率，上传原件照片或 PDF。' },
    { label: '登记入账', sub: totals.draft ? `${totals.draft} 份草稿` : '没有草稿', state: totals.draft ? 'cur' : rows.length ? 'done' : 'todo', help: '核对后打开凭证点「登记」：生成凭证号，之后不能改（GoBD）；现金收据可同时记进现金账。' },
    { label: '付款', sub: unpaid.length ? `${unpaid.length} 份未付 · ${eur(totals.payable)}` : '没有未付', n: unpaid.length, state: unpaid.length ? 'cur' : 'done', help: '银行转账后打开凭证「登记付款」填日期；现金付的选现金箱，现金账自动扣。系统不会自己转账。' },
    { label: '导出 DATEV', state: 'todo', help: '月末在「DATEV / 税务」导出凭证记账给税务师（先在系统设置配置科目映射）。' },
  ];

  return (
    <>
      <ProcessGuide title="费用与票据的流程" page="费用与票据" path="/finance?tab=documents" token={token} steps={steps} jamAt={10}
        facts={{ 凭证总数: rows.length, 草稿: totals.draft, 未付应付: totals.payable, 现金收据累计: totals.cash }}
        warnings={noEntity ? [`${noEntity} 份凭证没选公司，不会进任何一家公司的 DATEV：打开草稿在「公司」里选好再保存`] : []} />
      <div className="mz-grid mz-g3">
        <div className="mz-card"><div className="mz-kpi-l">草稿凭证</div><div className="mz-kpi-v" style={{ fontSize: 22 }}>{totals.draft}</div><div className="mz-kpi-n">登记前可修改</div></div>
        <div className="mz-card"><div className="mz-kpi-l">未付款应付凭证</div><div className="mz-kpi-v" style={{ fontSize: 22 }}>{eur(totals.payable)}</div><div className="mz-kpi-n">供应商、报销及佣金</div></div>
        <div className="mz-card"><div className="mz-kpi-l">收款收据累计</div><div className="mz-kpi-v" style={{ fontSize: 22 }}>{eur(totals.cash)}</div><div className="mz-kpi-n">现金收据及关联账单收款</div></div>
      </div>
      <div className="mz-card" style={{ padding: 12 }}>
        <div className="mz-actions" style={{ justifyContent: 'space-between', flexWrap: 'wrap' }}>
          <div className="mz-actions">
            <select className="mz-select" value={filter} onChange={e => setFilter(e.target.value)} style={{ maxWidth: 280 }}>
              <option value="">全部凭证类型</option>{Object.entries(TYPES).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
            </select>
            {entities.length > 0 && <select className="mz-select" value={entityFilter} onChange={e => setEntityFilter(e.target.value)} style={{ maxWidth: 220 }}>
              <option value="">全部公司</option>
              {entities.map(e => <option key={e.id} value={e.id}>{e.short_name || e.name}{e.status !== 'active' ? '（已停用）' : ''}</option>)}
              <option value="none">未指定公司{noEntity ? `（${noEntity}）` : ''}</option>
            </select>}
          </div>
          <div className="mz-actions">
            <button className="mz-btn" onClick={() => saveFile(`${F}/documents/export.csv`, token, 'Finanzbelege.csv').catch(e => toast(e.message, 'err'))}>导出 CSV</button>
            {canWrite && <button className="mz-btn mz-btn-p" onClick={() => chooseType('expense_voucher')}>新建费用/票据</button>}
          </div>
        </div>
        <div className="mz-hint" style={{ marginTop: 8 }}>费用、报销、进项发票、佣金和客户退款在此登记；配置税务师映射后可导出 DATEV。凭证不会自动改变工资、供应商结算或 UStVA，登记付款也不会触发银行转账。</div>
      </div>
      <div className="mz-card" style={{ padding: 0 }}>
        {!shown.length ? <div className="mz-empty">暂无凭证。点击“新建费用/票据”选择模板。</div> : (
          <div className="mz-scroll"><table className="mz-table">
            <thead><tr><th>凭证号</th>{entities.length > 0 && <th>公司</th>}<th>类型</th><th>日期</th><th>对方</th><th>原始单号/类别</th><th style={{ textAlign: 'right' }}>净额</th><th style={{ textAlign: 'right' }}>含税</th><th>状态</th><th /></tr></thead>
            <tbody>{shown.map(r => (
              <tr key={r.id} onClick={() => setActive(r)} style={{ cursor: 'pointer' }}>
                <td className="mz-num">{r.document_no || <span className="mz-muted">草稿 #{r.id}</span>}</td>
                {entities.length > 0 && <td>{r.entity_id ? entityName(r.entity_id) || `#${r.entity_id}`
                  : multiEntity ? <span className="mj-tag bad" title="有多家公司时，没选公司的凭证不会进任何一家公司的 DATEV 记账数据。草稿可以打开选公司；已登记的不能再改，请交给税务师手工记到对的公司。">未指定公司（不会进 DATEV）</span>
                    : <span className="mz-muted">—</span>}</td>}
                <td>{TYPES[r.doc_type] || r.doc_type}</td>
                <td className="mz-num">{r.document_date}</td><td>{r.party_name}</td>
                <td className="mz-muted">{r.source_doc_no || r.category || '—'}</td>
                <td className="mz-num" style={{ textAlign: 'right' }}>{eur(r.net)}</td>
                <td className="mz-num" style={{ textAlign: 'right', fontWeight: 600 }}>{eur(r.gross)}</td>
                <td><span className="mz-tag"><span className="mz-dot" style={{ background: r.status === 'paid' ? 'var(--gn)' : r.status === 'recorded' ? 'var(--ac)' : 'var(--tx3)' }} />{STATUS[r.status] || r.status}</span></td>
                <td style={{ textAlign: 'right' }}><button className="mz-btn mz-btn-s" onClick={e => { e.stopPropagation(); openFile(`${F}/documents/${r.id}/pdf`, token).catch(x => toast(x.message, 'err')); }}>PDF</button></td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </div>
      {createForm && <DocumentDrawer
        title={createForm.corrects_document_id ? `新建更正凭证 · 更正 ${createForm.corrects_document_no}` : '新建费用/票据草稿'} data={createForm} setData={setCreateForm} onClose={() => setCreateForm(null)}
        onSave={true} onRecord={null} canWrite employees={employees} invoices={invoices} refundDocuments={rows || []} token={token} toast={toast}
        entities={entities} onSaved={doc => { setCreateForm(null); setActive(doc); load(); }} />}
      {active && <DocumentDrawer
        key={active.id + '-' + active.status} title={TYPES[active.doc_type] || '财务凭证'} data={active} setData={setActive}
        onClose={() => setActive(null)} onSave={null} onRecord={active.status === 'draft' && canWrite ? async () => {
          if (multiEntity && !active.entity_id) { toast('先在上面「公司」里选这张票据属于哪家公司，点「保存草稿」，再登记——没有公司的票据不会进任何一家公司的 DATEV', 'err'); return; }
          const cashBox = active.doc_type === 'cash_receipt' ? pickBox(active) : null;
          if (cashBox === undefined) return;
          try { const doc = await api(`${F}/documents/${active.id}/record`, { method: 'POST', token, body: { cash_box_id: cashBox } }); toast(cashBox ? '凭证已登记，现金已记进现金账' : '凭证已登记'); setActive(doc); load(); }
          catch (e) { toast(e.message, 'err'); }
        } : null}
        onPay={active.status === 'recorded' && active.direction === 'payable' && canWrite ? async () => {
          const paidAt = window.prompt('付款日期（YYYY-MM-DD）', today());
          if (!paidAt) return;
          const cashBox = pickBox(active);
          if (cashBox === undefined) return;
          try { const doc = await api(`${F}/documents/${active.id}/paid`, { method: 'POST', token, body: { paid_at: paidAt, cash_box_id: cashBox } }); toast(cashBox ? '已付款，现金账已扣' : '已登记付款'); setActive(doc); load(); }
          catch (e) { toast(e.message, 'err'); }
        } : null}
        onCorrect={['recorded', 'paid'].includes(active.status) && canWrite ? () => startCorrection(active) : null}
        canWrite={canWrite} employees={employees} invoices={invoices} refundDocuments={rows || []} token={token} toast={toast}
        entities={entities} onSaved={doc => { setActive(doc); load(); }} />}
    </>
  );
}

function cleanPayload(data) {
  return {
    ...data,
    entity_id: data.entity_id ? Number(data.entity_id) : null,
    employee_id: data.employee_id ? Number(data.employee_id) : null,
    related_invoice_id: data.related_invoice_id ? Number(data.related_invoice_id) : null,
    corrects_document_id: data.corrects_document_id ? Number(data.corrects_document_id) : null,
    service_from: data.service_from || null, service_to: data.service_to || null, due_date: data.due_date || null,
    party_address: data.party_address || null, party_vat_id: data.party_vat_id || null,
    party_email: data.party_email || null, source_doc_no: data.source_doc_no || null,
    category: data.category || null, notes: data.notes || null, proof_explanation: data.proof_explanation || null,
  };
}

function DocumentDrawer({ title, data, setData, onClose, onSave, onRecord, onPay, onCorrect, canWrite, employees, invoices, refundDocuments, token, toast, onSaved, entities = [] }) {
  const draft = data.status === undefined || data.status === 'draft';
  const [saving, setSaving] = useState(false);
  const items = data.lines || [];
  const [lines, setLines] = useState(items.map(x => ({ ...x })));
  const activeEntities = entities.filter(e => e.status === 'active');
  const multiEntity = activeEntities.length > 1;
  // exactly one company → it is preselected (also for an old draft without one); several → the user must pick
  const [meta, setMeta] = useState({ ...newDocument(data.doc_type), ...data, lines: undefined,
    entity_id: data.entity_id || (draft && activeEntities.length === 1 ? activeEntities[0].id : null) });
  const onlyEntityId = activeEntities.length === 1 ? activeEntities[0].id : null;
  useEffect(() => { if (draft && onlyEntityId) setMeta(p => (p.entity_id ? p : { ...p, entity_id: onlyEntityId })); }, [onlyEntityId]); // eslint-disable-line react-hooks/exhaustive-deps
  const entityOf = id => entities.find(e => e.id === id);
  const needEntity = draft && multiEntity && !meta.entity_id;
  const taxable = lines.map(l => {
    const net = Math.round((Number(l.qty) || 0) * (Number(l.unit_price) || 0) * 100) / 100;
    const vat = Math.round(net * (Number(l.vat_rate) || 0) / 100 * 100) / 100;
    return { net, vat };
  });
  const net = taxable.reduce((a, x) => a + x.net, 0);
  const vat = taxable.reduce((a, x) => a + x.vat, 0);
  const gross = net + vat;
  const cash = meta.doc_type === 'cash_receipt';
  const refund = meta.doc_type === 'customer_refund';
  const refundRemaining = (invoice) => Math.max(0, Number(invoice.paid_amount || 0) - (refundDocuments || [])
    .filter(r => r.doc_type === 'customer_refund' && r.related_invoice_id === invoice.id && ['recorded', 'paid'].includes(r.status))
    .reduce((sum, r) => sum + Number(r.gross || 0), 0));
  const invoiceOptions = invoices.filter(i => refund
    ? i.status === 'cancelled' && refundRemaining(i) > 0.009
    : cash && ['issued', 'paid'].includes(i.status) && Number(i.gross || 0) - Number(i.paid_amount || 0) > 0.009);
  const updateMeta = (key, value) => setMeta(prev => ({ ...prev, [key]: value }));
  const updateLine = (i, key, value) => setLines(prev => prev.map((line, j) => j === i ? { ...line, [key]: value } : line));
  const upload = async (file) => {
    if (!file || !draft || !data.id) return;
    const form = new FormData(); form.append('file', file);
    const headers = token ? { Authorization: 'Bearer ' + token } : {};
    try {
      const response = await fetch(`${F}/documents/${data.id}/attachments`, { method: 'POST', headers, body: form, credentials: 'same-origin' });
      if (!response.ok) { const err = await response.json().catch(() => ({})); throw new Error(err.detail || '附件上传失败'); }
      const doc = await response.json(); setData(doc); toast('附件已上传');
    } catch (e) { toast(e.message, 'err'); }
  };
  const save = async () => {
    if (needEntity) { toast('请先选「公司」：这张票据是哪家公司的费用 / 收款（有多家公司时必须选，否则不会进 DATEV）', 'err'); return; }
    setSaving(true);
    try {
      const body = cleanPayload({ ...meta, lines });
      let doc;
      if (onSave) doc = await api(`${F}/documents`, { method: 'POST', token, body });
      else doc = await api(`${F}/documents/${data.id}`, { method: 'PUT', token, body });
      toast('草稿已保存');
      if (onSaved) onSaved(doc); else setData(doc);
    } catch (e) { toast(e.message, 'err'); }
    finally { setSaving(false); }
  };
  const uploadLabel = meta.doc_type === 'cash_receipt' ? '收款凭证附件' : '发票/收据原件';

  return (
    <div className="mz-drawer-bg" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="mz-drawer" style={{ width: 820 }}>
        <div className="mz-drawer-h"><div><div style={{ fontSize: 15, fontWeight: 600 }}>{title}</div><div className="mz-muted">{data.document_no || '草稿'} · {data.party_name || '对方信息'}{data.corrects_document_id ? ` · 更正凭证（更正 ${data.corrects_document_no || '#' + data.corrects_document_id}）` : ''}</div></div><button className="mz-link" onClick={onClose}>×</button></div>
        <div className="mz-drawer-b">
          {!draft && entities.length > 0 && <div className="mz-row" style={{ gap: 8 }}><span className="mz-muted">公司</span>
            {data.entity_id ? <b>{entityOf(data.entity_id)?.name || `#${data.entity_id}`}</b>
              : multiEntity ? <span className="mj-tag bad">未指定公司（不会进 DATEV）</span> : <span className="mz-muted">—</span>}</div>}
          {draft && <div className="mz-card" style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10, padding: 12 }}>
            {entities.length > 0 && <div className="mz-field" style={{ gridColumn: '1 / -1' }}><label>公司（这张票据记到哪家公司的账上）{multiEntity && <span style={{ color: 'var(--bad)' }}> *必选</span>}</label>
              <select className="mz-select" value={meta.entity_id || ''} onChange={e => updateMeta('entity_id', e.target.value ? Number(e.target.value) : null)}
                style={needEntity ? { borderColor: 'var(--bad)' } : undefined}>
                <option value="">{multiEntity ? '请选择公司' : '不指定公司'}</option>
                {activeEntities.map(e => <option key={e.id} value={e.id}>{e.name}</option>)}
                {meta.entity_id && !activeEntities.some(e => e.id === meta.entity_id) && <option value={meta.entity_id}>{entityOf(meta.entity_id)?.name || `#${meta.entity_id}`}（已停用）</option>}
              </select>
              {needEntity && <div className="mz-hint" style={{ color: 'var(--bad)' }}>有 {activeEntities.length} 家公司，每家公司的账分开交给税务师：没选公司的票据不会进任何一家公司的 DATEV。登记后不能再改公司。</div>}</div>}
            <div className="mz-field" style={{ gridColumn: '1 / -1' }}><label>选择票据模板</label><select className="mz-select" value={meta.doc_type} onChange={e => {
              const type = e.target.value; const wasCash = meta.doc_type === 'cash_receipt'; updateMeta('doc_type', type); updateMeta('direction', type === 'cash_receipt' ? 'receivable' : 'payable');
              if (type === 'cash_receipt') { updateMeta('payment_method', 'cash'); updateMeta('tax_treatment', 'no_vat'); updateMeta('related_invoice_id', null); setLines([initialLine(true)]); }
              else if (type === 'customer_refund') { updateMeta('payment_method', 'bank_transfer'); updateMeta('tax_treatment', 'no_vat'); updateMeta('category', '客户退款'); updateMeta('related_invoice_id', null); setLines([initialLine(true)]); }
              else if (wasCash || refund) { updateMeta('payment_method', 'bank_transfer'); updateMeta('tax_treatment', 'standard'); updateMeta('related_invoice_id', null); setLines([initialLine(false)]); }
            }}>{Object.entries(TYPES).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></div>
            <div className="mz-field"><label>{cash ? '付款方/收款方公司' : meta.doc_type === 'reimbursement_voucher' ? '报销员工' : '公司/供应商名称'}</label>
              {meta.doc_type === 'reimbursement_voucher'
                ? <select className="mz-select" value={meta.employee_id || ''} onChange={e => {
                  const emp = employees.find(x => x.id === Number(e.target.value));
                  updateMeta('employee_id', e.target.value ? Number(e.target.value) : null); updateMeta('party_name', emp?.name || '');
                }}><option value="">选择员工</option>{employees.map(e => <option key={e.id} value={e.id}>{e.name}（{e.emp_no}）</option>)}</select>
                : <input className="mz-input" value={meta.party_name || ''} readOnly={refund} onChange={e => updateMeta('party_name', e.target.value)} placeholder="公司或个人名称" />}</div>
            <div className="mz-field"><label>国家代码</label><input className="mz-input" maxLength={2} readOnly={refund} value={meta.party_country || 'DE'} onChange={e => updateMeta('party_country', e.target.value.toUpperCase())} /></div>
            <div className="mz-field"><label>地址</label><textarea className="mz-input" readOnly={refund} style={{ height: 54, padding: 8 }} value={meta.party_address || ''} onChange={e => updateMeta('party_address', e.target.value)} /></div>
            <div className="mz-field"><label>VAT ID</label><input className="mz-input" readOnly={refund} value={meta.party_vat_id || ''} onChange={e => updateMeta('party_vat_id', e.target.value.toUpperCase())} /></div>
            <div className="mz-field"><label>邮箱</label><input className="mz-input" readOnly={refund} value={meta.party_email || ''} onChange={e => updateMeta('party_email', e.target.value)} /></div>
            <div className="mz-field"><label>凭证日期</label><input className="mz-input" type="date" value={meta.document_date || today()} onChange={e => updateMeta('document_date', e.target.value)} /></div>
            <div className="mz-field"><label>原始发票/单据号码</label><input className="mz-input" readOnly={refund} value={meta.source_doc_no || ''} onChange={e => updateMeta('source_doc_no', e.target.value)} /></div>
            <div className="mz-field"><label>类别/科目</label><input className="mz-input" value={meta.category || ''} onChange={e => updateMeta('category', e.target.value)} placeholder="如：交通、PPE、住宿、招聘佣金" /></div>
            <div className="mz-field"><label>付款期限</label><input className="mz-input" type="date" value={meta.due_date || ''} onChange={e => updateMeta('due_date', e.target.value || null)} /></div>
            <div className="mz-field"><label>付款/收款方式</label><select className="mz-select" value={meta.payment_method || ''} onChange={e => updateMeta('payment_method', e.target.value)}>
              <option value="bank_transfer">银行转账</option><option value="cash">现金</option><option value="card">银行卡</option><option value="other">其他</option>
            </select></div>
            {meta.doc_type !== 'cash_receipt' && !refund && <div className="mz-field"><label>税务标记（明细可逐项设置 VAT）</label><select className="mz-select" value={meta.tax_treatment || 'standard'} onChange={e => updateMeta('tax_treatment', e.target.value)}>
              <option value="standard">常规进项/费用</option><option value="reverse_charge">反向征收（需会计核验）</option><option value="no_vat">无 VAT / 小票 / 不可抵扣</option><option value="mixed">混合税率</option>
            </select></div>}
            {(cash || refund) && <div className="mz-field" style={{ gridColumn: '1 / -1' }}><label>{refund ? '关联已作废账单（可退金额以已登记收款为限）' : '关联正式客户账单（可选）'}</label><select className="mz-select" value={meta.related_invoice_id || ''} onChange={e => {
              const invoice = invoices.find(x => x.id === Number(e.target.value));
              updateMeta('related_invoice_id', e.target.value ? Number(e.target.value) : null);
              if (invoice) {
                updateMeta('party_name', invoice.customer_name); updateMeta('party_address', invoice.customer_address || ''); updateMeta('party_vat_id', invoice.customer_vat_id || ''); updateMeta('source_doc_no', invoice.invoice_no || '');
                if (refund) { updateMeta('tax_treatment', 'no_vat'); updateMeta('category', '客户退款'); setLines([{ description: `退款：${invoice.invoice_no}`, qty: 1, unit: 'pauschal', unit_price: refundRemaining(invoice), vat_rate: 0 }]); }
              }
            }}><option value="">选择账单</option>{invoiceOptions.map(i => <option key={i.id} value={i.id}>{i.invoice_no} · {i.customer_name} · {refund ? `可退 ${eur(refundRemaining(i))}` : `未收 ${eur(Math.max(0, i.gross - i.paid_amount))}`}</option>)}</select></div>}
            {meta.doc_type === 'reimbursement_voucher' && <div className="mz-field"><label>服务起始日</label><input className="mz-input" type="date" value={meta.service_from || ''} onChange={e => updateMeta('service_from', e.target.value || null)} /></div>}
          </div>}
          <div className="mz-section">明细与 VAT</div>
          <div className="mz-scroll"><table className="mz-table">
            <thead><tr><th>费用/收款说明</th><th>数量</th><th>单位</th><th>单价 €</th><th>VAT %</th>{draft && <th />}</tr></thead>
            <tbody>{lines.map((line, i) => <tr key={i}>
              <td>{draft ? <input className="mz-input" value={line.description} onChange={e => updateLine(i, 'description', e.target.value)} placeholder="描述" /> : line.description}</td>
              <td>{draft ? <input className="mz-input" type="number" step="0.01" value={line.qty} onChange={e => updateLine(i, 'qty', e.target.value)} style={{ width: 72 }} /> : line.qty}</td>
              <td>{draft ? <input className="mz-input" value={line.unit || ''} onChange={e => updateLine(i, 'unit', e.target.value)} style={{ width: 70 }} /> : line.unit}</td>
              <td>{draft ? <input className="mz-input" type="number" step="0.01" value={line.unit_price} onChange={e => updateLine(i, 'unit_price', e.target.value)} style={{ width: 95 }} /> : eur(line.unit_price)}</td>
              <td>{draft && !refund ? <select className="mz-select" value={line.vat_rate} onChange={e => updateLine(i, 'vat_rate', Number(e.target.value))}><option value={0}>0</option><option value={7}>7</option><option value={19}>19</option></select> : line.vat_rate}</td>
              {draft && <td><button className="mz-link" onClick={() => setLines(lines.filter((_, j) => j !== i))}>×</button></td>}
            </tr>)}</tbody>
          </table></div>
          {draft && <button className="mz-btn mz-btn-s" onClick={() => setLines([...lines, initialLine(cash || refund)])}>+ 添加明细</button>}
          {refund && <div className="mz-hint">退款凭证只记录向客户退回的金额，不改变已登记收款；关联红字发票负责原账单更正。登记时会重新核对剩余可退金额。</div>}
          {draft && data.corrects_document_id && <div className="mz-hint">这是 {data.corrects_document_no || '#' + data.corrects_document_id} 的更正凭证：明细只填要补记的差额（金额要大于零），保留原始发票号，登记时不会因为同一张发票被拦下。要冲减已登记的金额（如供应商的 Gutschrift），系统还不能录负数，需和税务师确认处理方式。</div>}
          {draft && <div className="mz-field"><label>说明/合同或业务背景</label><textarea className="mz-input" style={{ height: 54, padding: 8 }} value={meta.notes || ''} onChange={e => updateMeta('notes', e.target.value)} /></div>}
          {draft && ['expense_voucher','reimbursement_voucher'].includes(meta.doc_type) && <div className="mz-field"><label>无原始票据时填写 Eigenbeleg 原因</label><textarea className="mz-input" style={{ height: 54, padding: 8 }} value={meta.proof_explanation || ''} onChange={e => updateMeta('proof_explanation', e.target.value)} placeholder="若已上传原始发票/收据，可留空" /></div>}
          <div className="mz-row" style={{ justifyContent: 'flex-end', gap: 22, fontWeight: 600 }}>
            <span>净额 {eur(net)}</span><span>VAT {eur(vat)}</span><span>总额 {eur(gross)}</span>
          </div>
          <div className="mz-field"><label>{uploadLabel}（PDF / 图片 / Office，单个文件最大 15 MB）</label>
            {draft ? <input className="mz-input" type="file" accept=".pdf,.png,.jpg,.jpeg,.webp,.heic,.doc,.docx,.xls,.xlsx,.csv,.txt" disabled={!data.id} onChange={e => upload(e.target.files?.[0])} /> : null}
            {!data.id && draft && <div className="mz-hint">先创建草稿，再上传原始票据。</div>}
            {(data.attachments || []).map(a => <div className="mz-row" key={a.id}><span className="mz-grow">{a.filename}</span><button className="mz-btn mz-btn-s" onClick={() => openFile(`${F}/documents/${data.id}/attachments/${a.id}`, token).catch(e => toast(e.message, 'err'))}>查看附件</button></div>)}
          </div>
          {!draft && <div className="mz-hint">凭证已登记并锁定。更改应通过独立更正凭证完成，避免改写历史记录{onCorrect ? '：点下面「新建更正凭证」' : ''}。</div>}
        </div>
        <div className="mz-drawer-f">
          {draft && canWrite && <button className="mz-btn" style={{ marginRight: 'auto' }} onClick={save} disabled={saving}>{onSave ? '创建草稿' : '保存草稿'}</button>}
          {data.id && <button className="mz-btn" onClick={() => openFile(`${F}/documents/${data.id}/pdf`, token).catch(e => toast(e.message, 'err'))}>PDF</button>}
          {onCorrect && <button className="mz-btn" onClick={onCorrect}>新建更正凭证</button>}
          {onPay && <button className="mz-btn mz-btn-p" onClick={onPay}>登记付款</button>}
          {onRecord && <button className="mz-btn mz-btn-p" onClick={onRecord}>{cash ? '签发收据并登记' : '登记凭证并锁定'}</button>}
          <button className="mz-btn" onClick={onClose}>关闭</button>
        </div>
      </div>
    </div>
  );
}
