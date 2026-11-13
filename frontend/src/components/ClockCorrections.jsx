import { useEffect, useRef, useState } from 'react';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { businessToday, formatDate, formatNumber } from '../i18n/locale.js';
import { uiText } from '../i18n/uiText.js';
import { TEXT, expiredNoteKey, fill, textFor } from './clockCorrectionText.js';
import {
  PAGE, canWithdraw, earliestDate, failureKey, isRealDate, mayNeedFold, needsAnswer, openCount, pageOf, pageUrl, punchesUrl,
  foldMark, reasonOk, refusalText, rowLabelKey, rowStatus, scrollBehavior, sendCorrection, siteSuggestion, usablePunches,
} from './clockCorrectionForm.js';
import '../styles/corrections.css';

const initialForm = today => ({ kind: 'add', clock_type: 'out', work_date: today, clock_time: '', warehouse_code: '', day_offset: '0', time_fold: '', punch: null, reason: '' });
/** Under an expired request in the worker's panel: what expiry means and who to turn to (see expiredNoteKey). */
export const ExpiredNote = ({ row, text }) => <div className="cx-meta">{text[expiredNoteKey(row)]}</div>;
const TONE = { pending_approval: 'wait', applied: 'ok', rejected: 'bad', withdrawn: '', expired: '', moot: '' };

// A different account gets a fresh subtree at once, including what was typed and callbacks still on their way.
export default function ClockCorrections({ token, user }) {
  return user?.role === 'worker' ? <WorkerCorrections key={`${token ?? ''}:${user.id}:${user.username}`} token={token} /> : null;
}

export function WorkerCorrections({ token }) {
  const { lang } = useLang();
  const text = textFor(lang);
  const own = Object.hasOwn(TEXT, lang);   // tr, pl, hu, vi have no panel texts of their own and read English
  const today = businessToday();
  const [rows, setRows] = useState([]), [more, setMore] = useState(false), [skip, setSkip] = useState(0);
  const [loading, setLoading] = useState(true), [busy, setBusy] = useState(false);
  const [form, setForm] = useState(() => initialForm(today)), [notes, setNotes] = useState({});
  const [day, setDay] = useState({ date: '', state: 'idle', list: [] });
  const [reload, setReload] = useState(0);   // read the punches of the day again (after a request, or after a failed read)
  // { tone, at, key } (the panel's own text) or { tone, at, source } (the server's refusal, in its original words: it is put in the
  // page's language when it is shown, so a change of language reads it again); at: where the action was taken — the form, one row,
  // or the pager — so the answer appears next to the buttons that were pressed
  const [message, setMessage] = useState(null);
  const active = useRef(false), locked = useRef(false), shown = useRef(null), seq = useRef(0), where = useRef('form'), autoCode = useRef(null);

  const say = (tone, key) => setMessage({ tone, at: where.current, key });
  const fail = e => { const key = failureKey(e); setMessage({ tone: 'error', at: where.current, ...(key ? { key } : { source: typeof e?.sourceMessage === 'string' ? e.sourceMessage : String(e?.message ?? '') }) }); };
  const messageText = m => (m.key ? text[m.key] : (refusalText({ sourceMessage: m.source }, { lang, own, translate: uiText }) ?? text.refused));
  const loadPage = async offset => {
    const page = pageOf(await api(pageUrl(offset), { token }));
    if (!active.current) return;
    if (!page.rows.length && offset > 0) return loadPage(Math.max(0, offset - PAGE));   // the last row of a later page is gone
    setRows(page.rows); setMore(page.more); setSkip(offset);
  };
  useEffect(() => {
    active.current = true;
    api(pageUrl(0), { token })
      .then(result => { if (active.current) { const page = pageOf(result); setRows(page.rows); setMore(page.more); } })
      .catch(() => { if (active.current) { where.current = 'pager'; say('error', 'loadFailed'); } })
      .finally(() => { if (active.current) setLoading(false); });
    return () => { active.current = false; };
  }, [token]);
  // what was done or refused is shown where the eye is: scrolled into view next to the buttons, and read out (a pressed button that
  // is disabled while it works would otherwise take the focus with it)
  useEffect(() => {
    const el = shown.current;
    if (message && el) { el.scrollIntoView?.({ block: 'nearest', behavior: scrollBehavior() }); el.focus?.({ preventScroll: true }); }
  }, [message]);

  // the punches of the chosen day: the list to pick a punch to void from, and the warehouse codes the worker was at
  const windowOk = isRealDate(form.work_date) && form.work_date <= today && form.work_date >= earliestDate(today);
  useEffect(() => {
    const mine = ++seq.current;   // an answer for another day, or for a date that is gone, is never shown
    if (!windowOk) { setDay({ date: '', state: 'idle', list: [] }); return undefined; }
    setDay({ date: form.work_date, state: 'loading', list: [] });
    api(punchesUrl(form.work_date), { token })
      .then(result => { if (active.current && mine === seq.current) setDay({ date: form.work_date, state: 'ready', list: usablePunches(result) }); })
      .catch(() => { if (active.current && mine === seq.current) setDay({ date: form.work_date, state: 'failed', list: [] }); });
    return undefined;
  }, [form.work_date, windowOk, token, reload]);
  const codes = [...new Set(day.list.map(p => p.warehouse_code).filter(Boolean))];
  useEffect(() => { // one warehouse that day: that is the site of the missing punch; it follows the day until the worker types one
    if (day.state !== 'ready') return;
    const next = siteSuggestion({ current: form.warehouse_code, auto: autoCode.current, codes });
    autoCode.current = next.auto;
    if (next.value !== form.warehouse_code) setForm(f => ({ ...f, warehouse_code: next.value }));
  }, [day.date, day.state]);   // eslint-disable-line react-hooks/exhaustive-deps

  const update = (key, value) => {
    setForm(f => ({ ...f, [key]: value, ...(key === 'work_date' || key === 'kind' ? { punch: null } : {}) }));
    if (key === 'kind' && value === 'void' && day.state === 'failed') setReload(n => n + 1);
  };
  const run = async (action, row) => {
    if (locked.current || loading) return;
    locked.current = true; setBusy(true); setMessage(null);
    where.current = action === 'request' ? 'form' : (action === 'page' || action === 'refresh') ? 'pager' : `row:${row.id}`;
    try {
      if (action === 'refresh') { if (day.state === 'failed') setReload(n => n + 1); await loadPage(skip); }
      else if (action === 'page') await loadPage(row);
      else {
        await sendCorrection(api, token, action, { form, row, reason: notes[row?.id] || '', today });
        if (!active.current) return;
        say('ok', 'saved');
        if (action === 'request') { setForm(initialForm(today)); setReload(n => n + 1); }
        if (row) setNotes(n => ({ ...n, [row.id]: '' }));
        try { await loadPage(action === 'request' ? 0 : skip); } catch { if (active.current) say('warn', 'refreshFailed'); }
      }
    } catch (e) {
      if (!active.current) return;
      fail(e);
      // the row changed under the worker (decided, withdrawn, expired): show how it stands now, the refusal stays
      if (row && [403, 404, 409].includes(e?.status)) loadPage(skip).catch(() => {});
    }
    finally { if (active.current) setBusy(false); locked.current = false; }
  };

  const showFold = form.kind === 'add' && mayNeedFold(form.work_date, form.day_offset);
  const pickable = day.list.filter(p => !p.voided);
  const noteAt = at => message && message.at === at && <p ref={shown} tabIndex={-1} className="cx-note" data-tone={message.tone} role={message.tone === 'error' ? 'alert' : 'status'}>{messageText(message)}</p>;
  const field = (label, control) => <label className="cx-field"><span>{label}</span>{control}</label>;
  const n = openCount(rows);

  return <details className="cx" lang={own ? lang : 'en'} dir={lang === 'ar' ? 'rtl' : 'ltr'} data-no-i18n>
    <summary className="cx-sum"><span>{text.title}</span>{n > 0 && <span className="cx-badge">{fill(text.pendingN, { n: formatNumber(n, lang) })}</span>}</summary>
    <div className="cx-body">
      <p className="cx-help">{text.help}</p>
      <form className="cx-form" onSubmit={e => { e.preventDefault(); run('request'); }}>
        <fieldset disabled={busy || loading}>
          <div className="cx-seg" role="radiogroup" aria-label={text.open}>
            {[['add', 'kindAdd'], ['void', 'kindVoid']].map(([value, key]) => <label key={value}>
              <input type="radio" name="cx-kind" value={value} checked={form.kind === value} onChange={() => update('kind', value)} /><span>{text[key]}</span>
            </label>)}
          </div>
          {field(text.date, <input type="date" required value={form.work_date} min={earliestDate(today)} max={today} onChange={e => update('work_date', e.target.value)} />)}
          {form.kind === 'void' ? <div className="cx-punches" role="radiogroup" aria-label={text.pickPunch}>
            <span className="cx-lab">{text.pickPunch}</span>
            {day.state === 'loading' && <p className="cx-hint" role="status">{text.punchesLoading}</p>}
            {day.state === 'failed' && <>
              <p className="cx-hint" role="alert">{text.punchesFailed}</p>
              <div className="cx-actions"><button type="button" className="cx-btn" data-quiet="true" onClick={() => setReload(n => n + 1)}>{text.refresh}</button></div>
            </>}
            {day.state === 'ready' && !day.list.length && <p className="cx-hint">{text.noPunches}</p>}
            {day.state === 'ready' && day.list.length > 0 && !pickable.length && <p className="cx-hint">{text.noPunches}</p>}
            {day.list.map(p => <label key={p.id} className="cx-punch" data-voided={p.voided ? 'true' : 'false'}>
              <input type="radio" name="cx-punch" disabled={p.voided} checked={form.punch?.id === p.id} onChange={() => setForm(f => ({ ...f, punch: p }))} />
              <span><b dir="ltr">{p.clock_time}</b> · {text[p.clock_type]} · <bdi>{p.warehouse_code}</bdi>{p.day_offset === 1 && <small> · {text.nextDayMark}</small>}{p.voided && <small> · {text.voided}</small>}</span>
            </label>)}
          </div> : <>
            <div className="cx-grid">
              {field(text.direction, <select value={form.clock_type} onChange={e => update('clock_type', e.target.value)}><option value="in">{text.in}</option><option value="out">{text.out}</option></select>)}
              {field(text.time, <input type="time" required value={form.clock_time} onChange={e => update('clock_time', e.target.value)} />)}
            </div>
            {field(text.offset, <select value={form.day_offset} onChange={e => update('day_offset', e.target.value)}><option value="0">{text.same}</option><option value="1">{text.nextDay}</option></select>)}
            {showFold && field(text.fold, <select value={form.time_fold} onChange={e => update('time_fold', e.target.value)}><option value="">{text.foldAuto}</option><option value="0">{text.foldFirst}</option><option value="1">{text.foldSecond}</option></select>)}
            {field(text.site, <input dir="ltr" list="cx-codes" required maxLength={10} autoCapitalize="characters" value={form.warehouse_code} onChange={e => { autoCode.current = null; update('warehouse_code', e.target.value.toUpperCase()); }} />)}
            <datalist id="cx-codes">{codes.map(c => <option key={c} value={c} />)}</datalist>
            {!codes.length && <p className="cx-hint">{text.siteHint}</p>}
          </>}
          {field(text.reason, <textarea dir="auto" required value={form.reason} onChange={e => update('reason', e.target.value)} />)}
          <button type="submit" className="cx-btn" data-primary="true" disabled={busy || loading}>{busy ? text.sending : text.submit}</button>
        </fieldset>
        {noteAt('form')}
      </form>

      <h3 className="cx-h">{text.history}</h3>
      {loading ? <p className="cx-empty" role="status">{text.loading}</p> : !rows.length ? <p className="cx-empty">{text.empty}</p> : <ul className="cx-list">
        {rows.map(row => <li key={row.id} className="cx-row">
          <div className="cx-row-top"><b id={`cx-t${row.id}`}>{text[rowLabelKey(row)]}</b><span className="cx-chip" data-tone={TONE[rowStatus(row)]}>{text[rowStatus(row)] || rowStatus(row)}</span></div>
          <div className="cx-meta" id={`cx-m${row.id}`}><bdi lang={lang}>{formatDate(row.work_date, lang)}</bdi> · <bdi dir="ltr">{row.clock_time}</bdi> · <bdi>{row.warehouse_code}</bdi>{row.day_offset === 1 && <> · {text.nextDayMark}</>}{foldMark(row, text)}</div>
          <p className="cx-text" dir="auto">{row.reason}</p>
          {row.status === 'rejected' && !row.withdrawn && row.reject_reason && <><span className="cx-lab">{text.rejectReason}</span><p className="cx-text" dir="auto">{row.reject_reason}</p></>}
          {row.expired && <ExpiredNote row={row} text={text} />}
          {row.moot && <div className="cx-meta">{text.mootNote}</div>}
          {row.worker_objection && <><span className="cx-lab">{text.objection}</span><p className="cx-text" dir="auto">{row.worker_objection}</p></>}
          {row.status === 'applied' && text[row.worker_status] && <div className="cx-meta">{text[row.worker_status]}</div>}
          {canWithdraw(row) && <div className="cx-actions"><button type="button" className="cx-btn" data-quiet="true" aria-describedby={`cx-t${row.id} cx-m${row.id}`} disabled={busy || loading} onClick={() => run('withdraw', row)}>{text.withdraw}</button></div>}
          {noteAt(`row:${row.id}`)}
          {needsAnswer(row) && <div className="cx-reply">
            <div className="cx-actions"><button type="button" className="cx-btn" data-primary="true" aria-describedby={`cx-t${row.id} cx-m${row.id}`} disabled={busy || loading} onClick={() => run('confirm', row)}>{text.confirm}</button></div>
            <label className="cx-field"><span>{text.objectionReason}</span><textarea dir="auto" aria-describedby={`cx-t${row.id} cx-m${row.id}`} value={notes[row.id] || ''} onChange={e => setNotes(m => ({ ...m, [row.id]: e.target.value }))} /></label>
            <div className="cx-actions"><button type="button" className="cx-btn" aria-describedby={`cx-t${row.id} cx-m${row.id}`} disabled={busy || loading || !reasonOk(notes[row.id])} onClick={() => run('object', row)}>{text.sendObjection}</button></div>
          </div>}
        </li>)}
      </ul>}
      {noteAt('pager')}
      <div className="cx-pager">
        <button type="button" className="cx-btn" data-quiet="true" disabled={busy || loading || skip === 0} onClick={() => run('page', Math.max(0, skip - PAGE))}>{text.prev}</button>
        <button type="button" className="cx-btn" data-quiet="true" disabled={busy || loading} onClick={() => run('refresh')}>{text.refresh}</button>
        <button type="button" className="cx-btn" data-quiet="true" disabled={busy || loading || !more} onClick={() => run('page', skip + PAGE)}>{text.pageNext}</button>
      </div>
    </div>
  </details>;
}
