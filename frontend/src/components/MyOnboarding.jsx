import { useCallback, useEffect, useRef, useState } from 'react';
import { Camera, CheckCircle2, ChevronRight, Clock3, FileText, Trash2, Undo2 } from 'lucide-react';
import { api, fetchBlob } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { useToast } from '../context/ToastContext.jsx';
import { formatDate } from '../i18n/locale.js';

/** 入职材料 (F-47, services/onboarding_docs): what a new hire hands in before the first day — typed data and photos —
 *  item by item. HR checks each one; what comes back shows HR's note. Shown in the worker app and, for office staff,
 *  on /my-onboarding. Texts are translated explicitly (ui): the page is read by the person in their own language. */

export const ITEM_STATUS = { pending: '待提交', submitted: '等人事核对', accepted: '已通过', returned: '被退回', not_applicable: '不需要' };
export const PERMIT_TYPES = {
  not_required: '不需要（欧盟 / 欧洲经济区 / 瑞士公民）', residence_permit: '居留许可', blue_card: '欧盟蓝卡', settlement_permit: '永久居留',
  visa: '签证', fiktion: '过渡证明（Fiktionsbescheinigung）', toleration: '容忍居留（Duldung）', other: '其他',
};
const HINTS = {
  identity: '护照或身份证。拍照上传可以让人事核对得更快（可选）。',
  permit: '不是欧盟 / 欧洲经济区 / 瑞士公民的，请拍居留许可的正反面。',
  tax: '税号是 11 位数字，在税务局寄来的信或工资单上。',
  social: '社保号在社保证（Sozialversicherungsausweis）或以前的工资单上。',
  health: '写医保公司的名字，例如 AOK、TK、Barmer。有会员证明可以一起上传（可选）。',
  bank: '发工资用的账户。',
  certificates: '叉车证等资格证书，有的话请上传（可选）。',
};
const day = (iso, lang) => (iso ? formatDate(iso, lang) : '');

/** What the entry card needs to know; null when there is nothing to hand in. */
export function useMyOnboarding(token, enabled = true) {
  const [data, setData] = useState(null);
  const load = useCallback(() => (enabled ? api('/api/v1/onboarding-docs/mine', { token }).then(setData).catch(() => setData(null)) : Promise.resolve()),
    [token, enabled]);
  useEffect(() => { load(); }, [load]);
  return [data, load, setData];
}

/** The entry: a line that says how much is still owed and until when. Hidden when nothing is owed. */
export function OnboardingBanner({ data, onOpen }) {
  const { ui, lang } = useLang();
  const info = data?.case;
  if (!info || info.status === 'complete') return null;
  if (!(info.progress.missing > 0)) {      // everything is handed in: the way to the list stays, without the urgency
    return (
      <button type="button" data-no-i18n className="ob-banner" onClick={onOpen} style={{
        width: '100%', display: 'flex', alignItems: 'center', gap: 10, textAlign: 'start', font: 'inherit', cursor: 'pointer',
        padding: '10px 14px', margin: '10px 0 2px', borderRadius: 12, color: 'var(--tx2)', border: '1px solid var(--bd)', background: 'var(--bg2)',
      }}>
        <Clock3 size={18} style={{ flex: '0 0 auto' }} />
        <span style={{ flex: 1, minWidth: 0, fontSize: 12 }}>{ui('入职材料已提交，等人事核对')}</span>
        <ChevronRight size={18} style={{ flex: '0 0 auto', color: 'var(--tx3)' }} />
      </button>
    );
  }
  const late = info.overdue_days > 0;
  return (
    <button type="button" data-no-i18n className="ob-banner" onClick={onOpen} style={{
      width: '100%', display: 'flex', alignItems: 'center', gap: 10, textAlign: 'start', font: 'inherit', cursor: 'pointer',
      padding: '12px 14px', margin: '10px 0 2px', borderRadius: 12, color: 'var(--tx)',
      border: '1px solid ' + (late ? 'var(--rd, #c0392b)' : 'var(--ac)'),
      background: `color-mix(in srgb, ${late ? 'var(--rd, #c0392b)' : 'var(--ac)'} 8%, var(--bg))`,
    }}>
      <FileText size={20} style={{ flex: '0 0 auto', color: late ? 'var(--rd, #c0392b)' : 'var(--ac)' }} />
      <span style={{ flex: 1, minWidth: 0 }}>
        <b style={{ display: 'block', fontSize: 13 }}>{ui('入职材料还差 {n} 项', { n: info.progress.missing })}</b>
        <span style={{ fontSize: 12, color: 'var(--tx2)' }}>
          {late ? ui('已过期 {n} 天，请今天提交', { n: info.overdue_days }) : ui('请在 {date} 前提交', { date: day(info.due_date, lang) })}
        </span>
      </span>
      <ChevronRight size={18} style={{ flex: '0 0 auto', color: 'var(--tx3)' }} />
    </button>
  );
}

function Field({ field, value, onChange, disabled }) {
  const { ui } = useLang();
  const common = { className: 'fi', value: value ?? '', disabled, onChange: e => onChange(e.target.value), style: { width: '100%', boxSizing: 'border-box' } };
  const label = <span style={{ fontSize: 12, color: 'var(--tx2)' }}>{ui(field.label)}{!field.required && <> · {ui('可选')}</>}</span>;
  if (field.kind === 'choice') {
    return <label style={{ display: 'grid', gap: 4 }}>{label}
      <select {...common}>
        <option value="">{ui('请选择')}</option>
        {field.options.map(option => <option key={option} value={option}>{field.name === 'permit_type' ? ui(PERMIT_TYPES[option] || option) : option}</option>)}
      </select></label>;
  }
  return <label style={{ display: 'grid', gap: 4 }}>{label}
    <input {...common} type={field.kind === 'date' ? 'date' : 'text'} dir="auto" autoComplete="off"
      inputMode={field.name === 'tax_id' ? 'numeric' : undefined} maxLength={field.kind === 'date' ? undefined : 300} /></label>;
}

function Item({ item, token, base, onChange, forPerson }) {
  const { ui } = useLang();
  const toast = useToast();
  const [values, setValues] = useState(item.values || {});
  const [remark, setRemark] = useState(item.remark || '');
  const [busy, setBusy] = useState(false);
  const picker = useRef(null);
  useEffect(() => { setValues(item.values || {}); setRemark(item.remark || ''); setAgain(false); }, [item.status, item.submitted_at]); // eslint-disable-line react-hooks/exhaustive-deps
  const done = item.status === 'accepted' || item.status === 'not_applicable';
  // handed in for somebody: what is with HR is not shown again, so it is not re-entered by accident either
  const [again, setAgain] = useState(false);
  const waiting = !!forPerson && item.status === 'submitted' && !again;
  const noPermit = item.code === 'permit' && values.permit_type === 'not_required';
  const fields = item.fields.filter(field => !(noPermit && field.name !== 'permit_type'));
  const run = async work => { setBusy(true); try { onChange(await work()); } catch (e) { toast(e.message, 'err'); } finally { setBusy(false); } };
  const upload = file => run(async () => {
    const form = new FormData(); form.append('file', file);
    const r = await fetch(`${base}/items/${item.code}/files`, { method: 'POST', body: form, credentials: 'same-origin', headers: token ? { Authorization: 'Bearer ' + token } : {} });
    if (!r.ok) throw new Error(ui((await r.json().catch(() => ({}))).detail || '上传失败，请再试一次'));
    return r.json();
  });
  // said in the person's language before the request goes out (the server checks again)
  const submit = () => {
    const lacking = fields.filter(field => field.required && !String(values[field.name] ?? '').trim());
    if (lacking.length && !(item.lenient && remark.trim().length >= 3)) {
      toast(ui('还没填：{fields}', { fields: lacking.map(field => ui(field.label)).join(', ') })
        + (item.lenient ? ' ' + ui('没有这个号码的话，请在备注里说明。') : ''), 'err');
      return;
    }
    if (!item.fields.length && !(item.files || []).length) { toast(ui('请先上传文件'), 'err'); return; }
    run(() => api(`${base}/items/${item.code}`, { method: 'PUT', token, body: { values, remark } }));
  };
  const view = file => fetchBlob(`${base}/files/${file.id}`, token).then(blob => window.open(URL.createObjectURL(blob), '_blank')).catch(e => toast(e.message, 'err'));
  const color = { accepted: 'var(--ok, #2e7d32)', not_applicable: 'var(--tx3)', returned: 'var(--rd, #c0392b)', submitted: 'var(--ac)' }[item.status] || 'var(--tx2)';
  const StatusIcon = { accepted: CheckCircle2, submitted: Clock3, returned: Undo2 }[item.status];
  return (
    <section className="mz-card ob-item" data-code={item.code} data-status={item.status} style={{ padding: 14, display: 'grid', gap: 10 }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
        <b style={{ fontSize: 14 }}>{ui(item.label)}{!item.required && <span className="mz-muted"> · {ui('可选')}</span>}</b>
        <span className="mz-tag" style={{ color, flex: '0 0 auto' }}>{StatusIcon && <StatusIcon size={13} />}{ui(ITEM_STATUS[item.status] || item.status)}</span>
      </div>
      {item.status === 'returned' && item.return_reason && (
        <div role="alert" style={{ padding: '8px 10px', borderRadius: 8, fontSize: 12, background: 'color-mix(in srgb, var(--rd, #c0392b) 9%, var(--bg))' }}>
          {ui('人事的说明：')}<bdi>{item.return_reason}</bdi></div>
      )}
      {done ? (
        <div className="mz-muted">{item.status === 'accepted' ? ui('人事已经核对通过。要改的话请联系人事。') : ui(forPerson ? '这一项不用交。' : '这一项你不用交。')}</div>
      ) : waiting ? (
        <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
          <span className="mz-muted">{ui('已经交了，等人事核对。')}{item.submitted_by && <> <bdi>{item.submitted_by}</bdi></>}</span>
          {/* only what this reader handed in can be corrected from here; the server refuses the rest (409) */}
          {item.mine ? <button type="button" className="mz-btn mz-btn-s" onClick={() => setAgain(true)}>{ui('交错了，重新填')}</button>
            : <span className="mz-muted">{ui('要改的话，请人事退回这一项。')}</span>}
        </div>
      ) : <>
        {HINTS[item.code] && <div className="mz-hint">{ui(HINTS[item.code])}</div>}
        {fields.map(field => <Field key={field.name} field={field} value={values[field.name]} disabled={busy}
          onChange={value => setValues(current => ({ ...current, [field.name]: value }))} />)}
        {item.files_mode && !noPermit && (
          <div style={{ display: 'grid', gap: 6 }}>
            {(item.files || []).map(file => (
              <div key={file.id} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12 }}>
                <FileText size={14} />{!forPerson && <button type="button" className="mz-btn mz-btn-s" onClick={() => view(file)}>{ui('查看')}</button>}
                <bdi style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{file.name}</bdi>
                <button type="button" className="mz-btn mz-btn-s" disabled={busy} aria-label={ui('删除')}
                  onClick={() => run(() => api(`${base}/items/${item.code}/files/${file.id}`, { method: 'DELETE', token }))}><Trash2 size={13} /></button>
              </div>
            ))}
            {(item.files || []).length < item.max_files && <>
              <input ref={picker} type="file" accept="image/*,application/pdf" hidden
                onChange={e => { const file = e.target.files?.[0]; e.target.value = ''; if (file) upload(file); }} />
              <button type="button" className="mz-btn mz-btn-s" disabled={busy} onClick={() => picker.current?.click()}
                style={{ justifySelf: 'start', display: 'inline-flex', alignItems: 'center', gap: 6 }}><Camera size={14} />{ui('拍照 / 选文件')}</button>
            </>}
          </div>
        )}
        <label style={{ display: 'grid', gap: 4 }}>
          <span style={{ fontSize: 12, color: 'var(--tx2)' }}>{ui(item.lenient ? '给人事的备注（没有这个号码的话，请在这里说明）' : '给人事的备注')} · {ui('可选')}</span>
          <textarea className="fi" dir="auto" value={remark} disabled={busy} maxLength={500} onChange={e => setRemark(e.target.value)} style={{ width: '100%', minHeight: 44, boxSizing: 'border-box' }} />
        </label>
        <button type="button" className="mz-btn mz-btn-primary" disabled={busy} style={{ justifySelf: 'start' }} onClick={submit}>
          {ui(busy ? '提交中…' : item.status === 'pending' ? '提交' : '重新提交')}</button>
      </>}
    </section>
  );
}

/** forPerson ({ name }) and base: the same list handed in for somebody by the site manager or HR (components/HandInFor) —
 *  the entries go to HR and are not shown here again. */
export default function MyOnboarding({ token, data: given, onChange, base = '/api/v1/onboarding-docs/mine', forPerson = null }) {
  const { ui, lang } = useLang();
  const [own, , setOwn] = useMyOnboarding(token, given === undefined);   // the worker app passes what its entry card loaded
  const data = given === undefined ? own : given;
  const update = next => { if (given === undefined) setOwn(next); onChange?.(next); };
  if (data === null) return <div data-no-i18n className="mz-empty">{ui('加载中…')}</div>;
  const info = data.case;
  if (!info) return <div data-no-i18n className="mz-empty">{ui('你没有要交的入职材料。')}</div>;
  const order = { returned: 0, pending: 1, submitted: 2, accepted: 3, not_applicable: 4 };
  const items = [...data.items].sort((a, b) => (order[a.status] - order[b.status]) || (Number(b.required) - Number(a.required)));
  return (
    <div data-no-i18n className="ob-mine" style={{ display: 'grid', gap: 12 }}>
      <div className="mz-card" style={{ padding: 14 }}>
        <h3 style={{ margin: '0 0 6px' }}>{forPerson ? <>{ui('入职材料')} · <bdi>{forPerson.name}</bdi></> : ui('入职材料')}</h3>
        <div style={{ fontSize: 13 }}>
          {info.status === 'complete' ? ui(forPerson ? '入职材料人事都核对通过了。' : '你的入职材料人事都核对通过了。')
            : !(info.progress.missing > 0) ? ui(forPerson ? '要交的都交了，等人事核对。' : '你要交的都交了，等人事核对。')
            : ui('已交 {done} / {all} 项，请在 {date} 前交齐。', { done: info.progress.handed_in, all: info.progress.required, date: day(info.due_date, lang) })}
        </div>
        <div className="mz-hint" style={{ marginTop: 6 }}>{ui(forPerson ? '你替本人录入和拍照。提交后的内容只有人事能看，这里不会再显示。' : '这些资料只给人事看，用于办理雇佣和工资。')}</div>
      </div>
      {items.map(item => <Item key={item.code} item={item} token={token} base={base} onChange={update} forPerson={forPerson} />)}
    </div>
  );
}
