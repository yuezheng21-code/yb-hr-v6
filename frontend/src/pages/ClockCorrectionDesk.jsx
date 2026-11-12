import { useEffect, useRef, useState } from 'react';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { businessToday, formatDate, formatDateTime, formatNumber } from '../i18n/locale.js';
import { uiText } from '../i18n/uiText.js';
import { DESK, deskText } from '../components/clockDeskText.js';
import {
  PAGE, SEARCH_MAX, dayPunchesUrl, dayStateKey, earliestDate, employeeSearchUrl, failureKey, isOwn, isRealDate, mayNeedFold, mayUseDesk, ownBefore, pageOf, pageUrl,
  pendingBadge, pendingUrl, foldMark, reasonOk, recentPeople, refusalText, rowLabelKey, rowStatus, scrollBehavior, sendDesk, siteSuggestion,
  tabTarget, usablePunches,
} from '../components/clockCorrectionForm.js';
import '../styles/corrections.css';

// 打卡更正 · 审批与直接更正：给现场负责人（组长、驻仓经理…）和 HR。工人的申请在这里批准或驳回，漏打卡、打错卡也可以直接替工人更正。
// 范围、窗口和时间线规则都由服务端裁决（services/clock_corrections.py）；这里只拦明显的错误，并把结果和「这一天现在是什么样」讲清楚。
// where an expired request went → the desk text that says so (default: the case of its own site, handled by the site manager)
const EXPIRED_WHERE = { other_site: 'expiredWhereOther', no_manager: 'expiredWhereNoManager' };
const TONE = { pending_approval: 'wait', applied: 'ok', rejected: 'bad', withdrawn: '', expired: '', moot: '' };
const initialForm = today => ({ person: null, kind: 'add', clock_type: 'out', work_date: today, clock_time: '', warehouse_code: '', day_offset: '0', time_fold: '', punch: null, reason: '' });
const emptyDay = { state: 'idle', list: [] };

// A different account gets a fresh subtree at once, including what was typed and callbacks still on their way.
export default function ClockCorrectionDesk({ token, user }) {
  const { lang } = useLang();
  if (!mayUseDesk(user)) return <main className="cx-desk" lang={Object.hasOwn(DESK, lang) ? lang : 'en'} dir={lang === 'ar' ? 'rtl' : 'ltr'} data-no-i18n><p className="cx-note" data-tone="warn" role="status">{deskText(lang).noAccess}</p></main>;
  return <Desk key={`${token ?? ''}:${user?.id}:${user?.username}`} token={token} />;
}

function Desk({ token }) {
  const { lang } = useLang();
  const text = deskText(lang);
  const own = Object.hasOwn(DESK, lang);   // tr, pl, hu, vi have no desk texts of their own and read English
  const today = businessToday();
  const [tab, setTab] = useState('pending');
  const [lists, setLists] = useState({ pending: { rows: [], more: false, skip: 0, state: 'loading' }, history: { rows: [], more: false, skip: 0, state: 'idle' } });
  const [days, setDays] = useState({}), [rejecting, setRejecting] = useState({});
  const [busy, setBusy] = useState(false), [message, setMessage] = useState(null);
  const active = useRef(false), locked = useRef(false), shown = useRef(null), where = useRef('direct');
  // which read of a list / of a request's day is the current one: an answer of an older read (or one a decision has made stale) is dropped
  const reads = useRef({ pending: 0, history: 0 }), dayReads = useRef({});
  const ownPages = useRef({});   // {skip of a page of the pending list that was read: how many of its rows are the lead's own} — for the count on the tab
  const pendingFocus = useRef(null), tabRefs = useRef({});   // where the keyboard focus goes once the element it was on is gone
  // direct correction
  const [form, setForm] = useState(() => initialForm(today)), [query, setQuery] = useState(''), [found, setFound] = useState({ state: 'idle', list: [] });
  const [formDay, setFormDay] = useState(emptyDay);
  const [reload, setReload] = useState(0);   // read the punches of the chosen day again (after a failed read)
  const seq = useRef(0), searchSeq = useRef(0), autoCode = useRef(null);

  const say = (tone, key, extra, at = where.current) => setMessage({ tone, at, key, ...(extra || {}) });
  // { tone, at, key } (the desk's own text) or { tone, at, source } (the server's refusal in its original words: it is put in the
  // page's language when it is shown, so a change of language reads it again)
  const fail = e => { const key = failureKey(e); setMessage({ tone: 'error', at: where.current, ...(key ? { key } : { source: typeof e?.sourceMessage === 'string' ? e.sourceMessage : String(e?.message ?? '') }) }); };
  const messageText = m => (m.key ? text[m.key] : (refusalText({ sourceMessage: m.source }, { lang, own, translate: uiText }) ?? text.refused));
  const setList = (name, patch) => setLists(l => ({ ...l, [name]: { ...l[name], ...patch } }));
  // null: this answer is not the current state any more (a newer read, or a decision, came after it) or the page is gone
  const load = async (name, skip = 0) => {
    const mine = reads.current[name] = (reads.current[name] || 0) + 1;
    let page;
    try { page = pageOf(await api(name === 'pending' ? pendingUrl(skip) : pageUrl(skip), { token })); }
    catch (e) { if (mine !== reads.current[name]) return null; throw e; }
    if (!active.current || mine !== reads.current[name]) return null;
    if (!page.rows.length && skip > 0) return load(name, Math.max(0, skip - PAGE));   // the last row of a later page is gone
    if (name === 'pending') ownPages.current[skip] = page.rows.filter(isOwn).length;
    setList(name, { ...page, skip, state: 'ready', ...(name === 'pending' ? { ownBefore: ownBefore(ownPages.current, skip) } : {}) });
    return page;
  };
  // a decision made the list stale: what was read before is not shown as it stands, and a read still on its way is dropped
  const stale = name => { reads.current[name] = (reads.current[name] || 0) + 1; setList(name, { state: 'idle' }); };
  useEffect(() => { active.current = true; return () => { active.current = false; }; }, []);
  // a list is read again whenever its tab is opened (others decide requests and workers answer meanwhile); what was read before stays
  // on screen until the new answer comes. A read that was started and fails ends as 'failed' (with a button to read it again), however
  // many rows an earlier read left behind; a list that is only being refreshed in the background keeps what it shows.
  const show = name => {
    setLists(l => (l[name].state === 'ready' ? l : { ...l, [name]: { ...l[name], state: 'loading' } }));
    load(name).catch(() => { if (active.current) setLists(l => (l[name].state === 'loading' ? { ...l, [name]: { ...l[name], state: 'failed' } } : l)); });
  };
  useEffect(() => { if (tab !== 'direct' && lists[tab].state !== 'idle') show(tab); }, [tab, token]);   // eslint-disable-line react-hooks/exhaustive-deps
  // a list on screen that a decision made stale ('idle') is read again — the direct form shows the history's people, so it counts as showing it
  useEffect(() => {
    const name = tab === 'direct' ? 'history' : tab;
    if (lists[name].state === 'idle') show(name);
  }, [tab, lists.history.state, lists.pending.state]);   // eslint-disable-line react-hooks/exhaustive-deps
  // what was done or refused is shown where the eye is: scrolled into view, and read out (a pressed button that is disabled while it
  // works would otherwise take the focus with it)
  useEffect(() => {
    const el = shown.current;
    if (message && el) { el.scrollIntoView?.({ block: 'nearest', behavior: scrollBehavior() }); el.focus?.({ preventScroll: true }); }
  }, [message]);
  useEffect(() => {   // after a render: the element the keyboard was on may be gone (Reject → the reason field, Cancel → Reject, a person picked)
    const id = pendingFocus.current;
    if (id) { pendingFocus.current = null; document.getElementById(id)?.focus?.(); }
  });

  // the day of the person chosen for a direct correction: the punches to void, and the site
  const windowOk = isRealDate(form.work_date) && form.work_date <= today && form.work_date >= earliestDate(today);
  useEffect(() => {
    const mine = ++seq.current;   // also when nobody is chosen (any more): a read still on its way is not wanted
    if (!form.person || !windowOk) { setFormDay(emptyDay); return undefined; }
    setFormDay({ state: 'loading', list: [] });   // the punches of the day before are not offered for the new one
    api(dayPunchesUrl(form.work_date, form.person.id), { token })
      .then(r => {
        if (!active.current || mine !== seq.current) return;
        const list = usablePunches(r);
        setFormDay({ state: 'ready', list });
        // the punch that was picked is gone or voided meanwhile (someone else voided it): it is not picked any more
        setForm(f => (f.punch && !list.some(p => p.id === f.punch.id && !p.voided) ? { ...f, punch: null } : f));
      })
      .catch(() => { if (active.current && mine === seq.current) { setFormDay({ state: 'failed', list: [] }); setForm(f => (f.punch ? { ...f, punch: null } : f)); } });
    return undefined;
  }, [form.person?.id, form.work_date, windowOk, token, reload]);   // eslint-disable-line react-hooks/exhaustive-deps
  const codes = [...new Set(formDay.list.map(p => p.warehouse_code).filter(Boolean))];
  useEffect(() => { // one warehouse that day: that is the site of the missing punch; it follows the day until a code is typed
    if (formDay.state !== 'ready') return;
    const next = siteSuggestion({ current: form.warehouse_code, auto: autoCode.current, codes });
    autoCode.current = next.auto;
    if (next.value !== form.warehouse_code) setForm(f => ({ ...f, warehouse_code: next.value }));
  }, [formDay.state, form.person?.id, form.work_date]);   // eslint-disable-line react-hooks/exhaustive-deps
  // searching for the person: the correction's own people route (the reach of the correction, services/clock_corrections.correction_people)
  useEffect(() => {
    const q = query.trim();
    const mine = ++searchSeq.current;   // an answer still on its way for a longer text is not wanted any more
    if (q.length < 2) { setFound({ state: 'idle', list: [] }); return undefined; }
    const timer = setTimeout(() => {
      setFound(f => ({ ...f, state: 'loading' }));
      api(employeeSearchUrl(q), { token })
        .then(r => { if (active.current && mine === searchSeq.current) setFound({ state: 'ready', q, list: Array.isArray(r) ? r.filter(x => Number.isSafeInteger(x?.id)).slice(0, 8) : [] }); })
        .catch(() => { if (active.current && mine === searchSeq.current) setFound({ state: 'failed', list: [] }); });
    }, 300);
    return () => clearTimeout(timer);
  }, [query, token]);

  const update = (key, value) => {
    setForm(f => ({ ...f, [key]: value, ...(key === 'work_date' || key === 'kind' || key === 'person' ? { punch: null } : {}) }));
    if (key === 'kind' && value === 'void' && formDay.state === 'failed') setReload(n => n + 1);
  };
  const run = async (action, row, at) => {
    if (locked.current) return;
    locked.current = true; setBusy(true); setMessage(null); where.current = at;
    try {
      if (action === 'page') { await load(row.list, row.skip); pendingFocus.current = `cxd-panel-${row.list}`; }   // the pressed button is disabled while it works: the keyboard stays in the panel
      else {
        const result = await sendDesk(api, token, action, { form, row, reason: rejecting[row?.id] || '', today });
        if (!active.current) return;
        // the request leaves the list once it is decided: its answer is shown above the list, where it stays
        say('ok', action === 'approve' ? 'approvedDone' : action === 'reject' ? (result.notified === false ? 'rejectedDoneNoLogin' : 'rejectedDone') : result.notified === false ? 'directDoneNoLogin' : 'directDone', { dayState: result.day_state }, row ? 'list' : at);
        if (action === 'direct') { setForm(initialForm(today)); setQuery(''); setFormDay(emptyDay); }
        if (row) {
          dayReads.current[row.id] = (dayReads.current[row.id] || 0) + 1;
          setRejecting(r => ({ ...r, [row.id]: undefined })); setDays(d => ({ ...d, [row.id]: undefined }));
        }
        stale('history');
        try { await load('pending', lists.pending.skip); } catch { if (active.current) setList('pending', { state: 'failed' }); }
      }
    } catch (e) {
      if (!active.current) return;
      // a failed READ (paging) saved nothing: it says so, instead of the texts for an action whose answer did not come
      if (action === 'page') setMessage({ tone: 'error', at: where.current, key: 'loadFailed' }); else fail(e);
      // the day changed under the lead (the punch to void was voided meanwhile, the person's sites changed): read it again, so that the
      // list shows how it stands and a repeated attempt does not meet the same refusal
      if (action === 'direct' && [403, 404, 409].includes(e?.status)) setReload(n => n + 1);
      // the request changed under the lead (someone else decided it, the day was submitted): show how the list stands now; the refusal
      // stays — next to the request if it is still there, above the list if it is gone
      if (action !== 'page' && row && ([403, 404, 409].includes(e?.status) || ['network', 'server', 'unknown'].includes(failureKey(e)))) {
        load('pending', lists.pending.skip).then(page => { if (page && !page.rows.some(r => r.id === row.id)) setMessage(m => (m && m.at === where.current ? { ...m, at: 'list' } : m)); }).catch(() => {});
      }
    }
    finally { if (active.current) setBusy(false); locked.current = false; }
  };
  // closing the panel while its read is on its way must not let the answer open it again
  const toggleDay = row => {
    if (!days[row.id]) return readDay(row);
    dayReads.current[row.id] = (dayReads.current[row.id] || 0) + 1;
    return setDays(d => ({ ...d, [row.id]: undefined }));
  };
  const readDay = async row => {
    const mine = dayReads.current[row.id] = (dayReads.current[row.id] || 0) + 1;
    setDays(d => ({ ...d, [row.id]: { state: 'loading', list: [] } }));
    try {
      const r = await api(dayPunchesUrl(row.work_date, row.employee_id), { token });
      if (active.current && dayReads.current[row.id] === mine) setDays(d => ({ ...d, [row.id]: { state: 'ready', list: usablePunches(r) } }));
    } catch { if (active.current && dayReads.current[row.id] === mine) setDays(d => ({ ...d, [row.id]: { state: 'failed', list: [] } })); }
  };

  const noteAt = at => message && message.at === at && <>
    <p ref={shown} tabIndex={-1} className="cx-note" data-tone={message.tone} role={message.tone === 'error' ? 'alert' : 'status'}>{messageText(message)}</p>
    {message.dayState && dayStateKey(message.dayState) && <p className="cx-note" data-tone={message.dayState === 'unpaired' ? 'warn' : 'ok'} role="status">{text[dayStateKey(message.dayState)]}</p>}
  </>;
  const field = (label, control) => <label className="cx-field"><span>{label}</span>{control}</label>;
  const punchLine = p => <><b dir="ltr">{p.clock_time}</b> · {text[p.clock_type]} · <bdi>{p.warehouse_code}</bdi>{p.day_offset === 1 && <small> · {text.nextDayMark}</small>}{p.voided && <small> · {text.voided}</small>}</>;
  const about = row => `cxd-t${row.id} cxd-m${row.id}`;   // what a button of the row is about, for a screen reader
  const who = row => <><bdi>{row.emp_name || `#${row.employee_id}`}</bdi>{row.emp_no && <small> · <bdi>{row.emp_no}</bdi></small>}</>;
  const meta = row => <div className="cx-meta" id={`cxd-m${row.id}`}><bdi lang={lang}>{formatDate(row.work_date, lang)}</bdi> · <bdi dir="ltr">{row.clock_time}</bdi> · <bdi>{row.warehouse_code}</bdi>{row.day_offset === 1 && <> · {text.nextDayMark}</>}{foldMark(row, text)}{row.created_at && <> · {text.filedAt} <bdi lang={lang}>{formatDateTime(`${row.created_at}Z`, lang)}</bdi></>}</div>;
  const badge = pendingBadge(lists.pending);
  const showFold = form.kind === 'add' && mayNeedFold(form.work_date, form.day_offset);

  const pendingCard = row => {
    const day = days[row.id], reject = rejecting[row.id], mine = isOwn(row);
    return <li key={row.id} className="cx-row">
      <div className="cx-row-top"><b id={`cxd-t${row.id}`}>{who(row)}</b><span className="cx-chip" data-tone="wait">{text[rowLabelKey(row)]}</span></div>
      {meta(row)}
      <p className="cx-text" dir="auto">{row.reason}</p>
      {day && <div className="cx-punches" id={`cxd-d${row.id}`} tabIndex={-1}>
        <span className="cx-lab">{text.dayPunches}</span>
        {day.state === 'loading' && <p className="cx-hint" role="status">{text.punchesLoading}</p>}
        {day.state === 'failed' && <>
          <p className="cx-hint" role="alert">{text.punchesFailed}</p>
          <div className="cx-actions"><button type="button" className="cx-btn" data-quiet="true" onClick={() => { pendingFocus.current = `cxd-d${row.id}`; readDay(row); }}>{text.refresh}</button></div>
        </>}
        {day.state === 'ready' && !day.list.length && <p className="cx-hint">{text.noPunchesDay}</p>}
        {day.list.map(p => <div key={p.id} className="cx-punch" data-voided={p.voided ? 'true' : 'false'} style={row.event_id === p.id ? { borderColor: 'var(--rd)' } : undefined}><span>{punchLine(p)}{row.event_id === p.id && <small> · {text.thisOne}</small>}</span></div>)}
      </div>}
      {/* the server never lets anyone decide their own punch (a colleague has to): no buttons that can only be refused */}
      {mine && <p className="cx-hint">{text.ownRequest}</p>}
      {mine || reject === undefined ? <div className="cx-actions">
        {!mine && <button type="button" className="cx-btn" data-primary="true" aria-describedby={about(row)} disabled={busy} onClick={() => run('approve', row, `row:${row.id}`)}>{text.approve}</button>}
        {!mine && <button type="button" id={`cxd-rj${row.id}`} className="cx-btn" aria-describedby={about(row)} disabled={busy} onClick={() => { pendingFocus.current = `cxd-rs${row.id}`; setRejecting(r => ({ ...r, [row.id]: '' })); }}>{text.reject}</button>}
        <button type="button" className="cx-btn" data-quiet="true" aria-describedby={about(row)} disabled={busy && !day} onClick={() => toggleDay(row)}>{day ? text.hideDay : text.showDay}</button>
      </div> : <div className="cx-reply">
        <label className="cx-field"><span>{text.rejectReason}</span><textarea id={`cxd-rs${row.id}`} dir="auto" aria-describedby={about(row)} value={reject} onChange={e => setRejecting(r => ({ ...r, [row.id]: e.target.value }))} /></label>
        <div className="cx-actions">
          <button type="button" className="cx-btn" data-primary="true" aria-describedby={about(row)} disabled={busy || !reasonOk(reject)} onClick={() => run('reject', row, `row:${row.id}`)}>{text.rejectConfirm}</button>
          <button type="button" className="cx-btn" data-quiet="true" disabled={busy} onClick={() => { pendingFocus.current = `cxd-rj${row.id}`; setRejecting(r => ({ ...r, [row.id]: undefined })); }}>{text.cancel}</button>
        </div></div>}
      {noteAt(`row:${row.id}`)}
    </li>;
  };
  // a person without a login cannot confirm or object: HR checks the correction instead
  const wsKey = row => (row.has_login === false && row.worker_status === 'pending' ? 'ws_nologin' : `ws_${row.worker_status}`);
  const historyRow = row => <li key={row.id} className="cx-row">
    <div className="cx-row-top"><b>{who(row)}</b><span className="cx-chip" data-tone={TONE[rowStatus(row)]}>{text[rowStatus(row)] || rowStatus(row)}</span></div>
    <div className="cx-meta">{text[rowLabelKey(row)]} · <bdi lang={lang}>{formatDate(row.work_date, lang)}</bdi> · <bdi dir="ltr">{row.clock_time}</bdi> · <bdi>{row.warehouse_code}</bdi>{row.day_offset === 1 && <> · {text.nextDayMark}</>}{foldMark(row, text)}</div>
    <p className="cx-text" dir="auto">{row.reason}</p>
    {row.status === 'rejected' && !row.withdrawn && row.reject_reason && <><span className="cx-lab">{text.rejectReason}</span><p className="cx-text" dir="auto">{row.reject_reason}</p></>}
    {row.expired && <div className="cx-meta">{text[EXPIRED_WHERE[row.expired_into] || 'expiredWhere']} {row.worker_reached === false ? text.expiredToldNoLogin : text.expiredTold}</div>}
    {row.moot && <div className="cx-meta">{text.mootLead}</div>}
    {row.worker_objection && <><span className="cx-lab">{text.objection}</span><p className="cx-text" dir="auto">{row.worker_objection}</p></>}
    {row.status === 'applied' && text[wsKey(row)] && <div className="cx-meta">{text[wsKey(row)]}</div>}
  </li>;
  const pager = name => { const waiting = lists[name].state === 'loading' || lists[name].state === 'idle'; return <div className="cx-pager">
    <button type="button" className="cx-btn" data-quiet="true" disabled={busy || waiting || lists[name].skip === 0} onClick={() => run('page', { list: name, skip: Math.max(0, lists[name].skip - PAGE) }, 'pager')}>{text.prev}</button>
    <button type="button" className="cx-btn" data-quiet="true" disabled={busy || waiting} onClick={() => run('page', { list: name, skip: lists[name].skip }, 'pager')}>{text.refresh}</button>
    <button type="button" className="cx-btn" data-quiet="true" disabled={busy || waiting || !lists[name].more} onClick={() => run('page', { list: name, skip: lists[name].skip + PAGE }, 'pager')}>{text.pageNext}</button>
  </div>; };
  const listBody = (name, render, empty) => { const l = lists[name]; return l.state === 'loading' || l.state === 'idle' ? <p className="cx-empty" role="status">{text.loading}</p>
    : l.state === 'failed' ? <>
      <p className="cx-note" data-tone="error" role="alert">{text.loadFailed}</p>
      <div className="cx-actions"><button type="button" className="cx-btn" data-quiet="true" disabled={busy} onClick={() => { pendingFocus.current = `cxd-panel-${name}`; show(name); }}>{text.refresh}</button></div>
    </>
    : !l.rows.length ? <p className="cx-empty">{empty}</p> : <ul className="cx-list">{l.rows.map(render)}</ul>; };
  const recents = recentPeople([...lists.pending.rows, ...lists.history.rows]).slice(0, 6);
  const choose = person => { pendingFocus.current = 'cx-desk-who'; setForm(f => ({ ...f, person, punch: null })); setQuery(''); setFound({ state: 'idle', list: [] }); };
  const pick = p => choose({ id: p.id, name: p.name, emp_no: p.emp_no, left: p.status !== undefined && p.status !== 'active' });
  const tabs = [['pending', text.tabPending], ['direct', text.tabDirect], ['history', text.tabHistory]];
  const tabKey = (e, index) => {   // arrows move the focus between the tabs (mirrored in a right-to-left page), Enter / Space opens the one in focus
    const to = tabTarget(e.key, index, tabs.length, lang === 'ar', e.altKey || e.ctrlKey || e.metaKey);
    if (to === null) return;
    e.preventDefault();
    tabRefs.current[tabs[to][0]]?.focus();
  };

  return <main className="cx-desk" lang={own ? lang : 'en'} dir={lang === 'ar' ? 'rtl' : 'ltr'} data-no-i18n>
    <header><h1 className="cx-h1">{text.title}</h1><p className="cx-help">{text.lead}</p></header>
    <div className="cx-tabs" role="tablist" aria-label={text.title}>
      {tabs.map(([key, label], i) =>
        <button key={key} id={`cxd-tab-${key}`} ref={el => { tabRefs.current[key] = el; }} type="button" role="tab" aria-selected={tab === key} aria-controls={tab === key ? `cxd-panel-${key}` : undefined}
          tabIndex={tab === key ? 0 : -1} className="cx-tab" onKeyDown={e => tabKey(e, i)} onClick={() => { setTab(key); setMessage(null); }}>
          {label}{key === 'pending' && (badge.count > 0 || badge.more) && <span className="cx-badge" dir="ltr">{formatNumber(badge.count, lang)}{badge.more ? '+' : ''}</span>}
        </button>)}
    </div>

    {tab === 'pending' && <section role="tabpanel" id="cxd-panel-pending" aria-labelledby="cxd-tab-pending" tabIndex={0} className="cx-panel">
      {noteAt('list')}
      {listBody('pending', pendingCard, text.pendingEmpty)}
      {noteAt('pager')}
      {(lists.pending.more || lists.pending.skip > 0) && pager('pending')}
    </section>}

    {tab === 'direct' && <section role="tabpanel" id="cxd-panel-direct" aria-labelledby="cxd-tab-direct" className="cx-panel">
      <form className="cx-form" onSubmit={e => { e.preventDefault(); run('direct', null, 'direct'); }}>
        <fieldset disabled={busy}>
          {form.person ? <div className="cx-row-top"><b id="cx-desk-who" tabIndex={-1}>{text.forPerson} <bdi>{form.person.name}</bdi>{form.person.emp_no && <small> · <bdi>{form.person.emp_no}</bdi></small>}{form.person.left && <small> · {text.personLeft}</small>}</b>
            <button type="button" className="cx-btn" data-quiet="true" onClick={() => { pendingFocus.current = 'cx-desk-search'; update('person', null); }}>{text.personChange}</button></div>
            : <div className="cx-punches">
              {/* Enter here must not send the whole form: with exactly one result — for the text that is in the box now, not for an earlier one — it picks that person, otherwise it does nothing */}
              {field(text.person, <input id="cx-desk-search" type="search" dir="auto" autoComplete="off" value={query} placeholder={text.personSearch} onChange={e => setQuery(e.target.value)}
                maxLength={SEARCH_MAX} onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent?.isComposing && e.keyCode !== 229) { e.preventDefault(); if (found.state === 'ready' && found.q === query.trim() && found.list.length === 1) pick(found.list[0]); } }} />)}
              {found.state === 'loading' && <p className="cx-hint" role="status">{text.loading}</p>}
              {found.state === 'failed' && <p className="cx-hint">{text.searchFailed}</p>}
              {found.state === 'ready' && !found.list.length && <p className="cx-hint">{text.personNone}</p>}
              {found.list.map(p => <button key={p.id} type="button" className="cx-punch" onClick={() => pick(p)}><span><bdi>{p.name}</bdi> <small>· <bdi>{p.emp_no}</bdi>{p.status !== 'active' && <> · {text.personLeft}</>}</small></span></button>)}
              {!found.list.length && recents.length > 0 && <><span className="cx-lab">{text.personRecent}</span>{recents.map(p => <button key={p.id} type="button" className="cx-punch" onClick={() => choose(p)}><span><bdi>{p.name}</bdi> <small>· <bdi>{p.emp_no}</bdi></small></span></button>)}</>}
            </div>}
          <div className="cx-seg" role="radiogroup" aria-label={text.tabDirect}>
            {[['add', 'kindAdd'], ['void', 'kindVoid']].map(([value, key]) => <label key={value}><input type="radio" name="cx-desk-kind" value={value} checked={form.kind === value} onChange={() => update('kind', value)} /><span>{text[key]}</span></label>)}
          </div>
          {field(text.date, <input type="date" required value={form.work_date} min={earliestDate(today)} max={today} onChange={e => update('work_date', e.target.value)} />)}
          {form.kind === 'void' ? <div className="cx-punches" id="cx-desk-punches" tabIndex={-1} role="radiogroup" aria-label={text.pickPunch}>
            <span className="cx-lab">{text.pickPunch}</span>
            {!form.person && <p className="cx-hint">{text.personInvalid}</p>}
            {form.person && formDay.state === 'loading' && <p className="cx-hint" role="status">{text.punchesLoading}</p>}
            {form.person && formDay.state === 'failed' && <>
              <p className="cx-hint" role="alert">{text.punchesFailed}</p>
              <div className="cx-actions"><button type="button" className="cx-btn" data-quiet="true" onClick={() => { pendingFocus.current = 'cx-desk-punches'; setReload(n => n + 1); }}>{text.refresh}</button></div>
            </>}
            {form.person && formDay.state === 'ready' && !formDay.list.some(p => !p.voided) && <p className="cx-hint">{text.noPunches}</p>}
            {form.person && formDay.list.map(p => <label key={p.id} className="cx-punch" data-voided={p.voided ? 'true' : 'false'}>
              <input type="radio" name="cx-desk-punch" disabled={p.voided} checked={form.punch?.id === p.id} onChange={() => setForm(f => ({ ...f, punch: p }))} /><span>{punchLine(p)}</span></label>)}
          </div> : <>
            <div className="cx-grid">
              {field(text.direction, <select value={form.clock_type} onChange={e => update('clock_type', e.target.value)}><option value="in">{text.in}</option><option value="out">{text.out}</option></select>)}
              {field(text.time, <input type="time" required value={form.clock_time} onChange={e => update('clock_time', e.target.value)} />)}
            </div>
            {field(text.offset, <select value={form.day_offset} onChange={e => update('day_offset', e.target.value)}><option value="0">{text.same}</option><option value="1">{text.nextDay}</option></select>)}
            {showFold && field(text.fold, <select value={form.time_fold} onChange={e => update('time_fold', e.target.value)}><option value="">{text.foldAuto}</option><option value="0">{text.foldFirst}</option><option value="1">{text.foldSecond}</option></select>)}
            {field(text.site, <input dir="ltr" list="cx-desk-codes" required maxLength={10} autoCapitalize="characters" value={form.warehouse_code} onChange={e => { autoCode.current = null; update('warehouse_code', e.target.value.toUpperCase()); }} />)}
            <datalist id="cx-desk-codes">{codes.map(c => <option key={c} value={c} />)}</datalist>
          </>}
          {field(text.reason, <textarea dir="auto" required value={form.reason} onChange={e => update('reason', e.target.value)} />)}
          <button type="submit" className="cx-btn" data-primary="true" disabled={busy}>{busy ? text.sending : text.directSubmit}</button>
        </fieldset>
        {noteAt('direct')}
      </form>
    </section>}

    {tab === 'history' && <section role="tabpanel" id="cxd-panel-history" aria-labelledby="cxd-tab-history" tabIndex={0} className="cx-panel">
      {listBody('history', historyRow, text.empty)}
      {noteAt('pager')}
      {(lists.history.more || lists.history.skip > 0) && pager('history')}
    </section>}
  </main>;
}
