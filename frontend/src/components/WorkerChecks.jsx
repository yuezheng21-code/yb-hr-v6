import { useCallback, useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { businessToday, formatDate, formatNumber } from '../i18n/locale.js';
import '../styles/corrections.css';   // the worker panels share one set of small classes (cards, chips, buttons, fields)

// 逐条核对 on the worker's phone (owner, 2026-11-21: 必须做). The office three-party page did not fit a phone: office tools,
// office instructions, ten columns. Here the worker sees their own records as short cards and confirms or disputes each one
// right there; the confirmation is evidence (三方核验), so a dispute needs the reason and, where it applies, the right number.
// Same interface as before (POST /api/v1/verifications/{id}/confirm). Texts: zh / de / en / ar; other languages read English.
import { DAYS_BACK, fill, reported, textFor, waitsForWorker } from './workerChecks.js';

function Card({ item, token, text, lang, onSaved }) {
  const s = item.source_snapshot || {};
  const [open, setOpen] = useState(false);
  const [values, setValues] = useState(() => reported(item));
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const send = async (decision) => {
    if (decision === 'dispute' && !reason.trim()) { setError(text.needReason); return; }
    setBusy(true); setError('');
    try {
      const payload = decision === 'confirm' ? reported(item) : Object.fromEntries(Object.entries(values).map(([k, v]) => [k, Number(v) || 0]));
      await api(`/api/v1/verifications/${item.id}/confirm`, { method: 'POST', token, body: { decision, payload, comment: decision === 'dispute' ? reason.trim() : null } });
      onSaved();
    } catch { setError(text.saveFailed); } finally { setBusy(false); }
  };
  const status = item.status === 'closed' ? text.closed : item.worker_status === 'disputed' ? text.disputed : item.worker_status === 'confirmed' ? text.confirmed : null;
  const tone = item.worker_status === 'disputed' && item.status !== 'closed' ? 'wait' : 'ok';
  return (
    <li className="cx-row" data-case={item.id}>
      <div className="cx-row-top">
        <b dir="auto"><bdi>{formatDate(item.work_date, lang)}</bdi> · <bdi>{item.warehouse_code}</bdi></b>
        <span className="cx-chip">{item.kind === 'time' ? text.time : text.piece}</span>
      </div>
      {item.kind === 'time' ? (
        <p className="cx-text" dir="auto" style={{ margin: '4px 0' }}>
          <bdi>{s.reported_start_time || '—'}–{s.reported_end_time || '—'}</bdi>
          {' · '}{fill(text.breakMin, formatNumber(s.break_minutes ?? 0, lang))}{' · '}<b>{fill(text.hours, formatNumber(s.reported_hours ?? s.hours ?? 0, lang, { maximumFractionDigits: 2 }))}</b>
        </p>
      ) : (
        <p className="cx-text" dir="auto" style={{ margin: '4px 0' }}>
          {s.operation && <><bdi>{s.operation}</bdi> · </>}<b><bdi>{formatNumber(s.reported_qty ?? s.qty ?? 0, lang)}</bdi> <bdi>{s.unit || ''}</bdi></b>
          {s.container_no && <> · {text.container} <bdi>{s.container_no}</bdi></>}
        </p>
      )}
      {status && <span className="cx-chip" data-tone={tone}>{status}</span>}
      {error && <p className="cx-note" data-tone="error" role="alert">{error}</p>}
      {waitsForWorker(item) && !open && (
        <div className="cx-actions">
          <button type="button" className="cx-btn" disabled={busy} onClick={() => send('confirm')}>{text.confirm}</button>
          <button type="button" className="cx-btn" data-quiet="true" disabled={busy} onClick={() => setOpen(true)}>{text.dispute}</button>
        </div>
      )}
      {waitsForWorker(item) && open && (
        <div style={{ display: 'grid', gap: 8, marginTop: 6 }}>
          {item.kind === 'time' ? <>
            <label className="cx-field"><span>{text.actualHours}</span>
              <input type="number" inputMode="decimal" min="0" max="24" step="0.25" value={values.actual_hours} onChange={e => setValues({ ...values, actual_hours: e.target.value })} /></label>
            <label className="cx-field"><span>{text.actualBreak}</span>
              <input type="number" inputMode="numeric" min="0" max="1440" step="1" value={values.break_minutes} onChange={e => setValues({ ...values, break_minutes: e.target.value })} /></label>
          </> : (
            <label className="cx-field"><span>{text.actualQty}</span>
              <input type="number" inputMode="decimal" min="0" value={values.completed_qty} onChange={e => setValues({ ...values, completed_qty: e.target.value })} /></label>
          )}
          <label className="cx-field"><span>{text.reason}</span>
            <textarea rows={3} maxLength={2000} dir="auto" value={reason} onChange={e => setReason(e.target.value)} /></label>
          <div className="cx-actions">
            <button type="button" className="cx-btn" disabled={busy} onClick={() => send('dispute')}>{text.send}</button>
            <button type="button" className="cx-btn" data-quiet="true" disabled={busy} onClick={() => { setOpen(false); setError(''); }}>{text.cancel}</button>
          </div>
        </div>
      )}
    </li>
  );
}

export default function WorkerChecks({ token }) {
  const { lang } = useLang();
  const text = textFor(lang);
  const [items, setItems] = useState(null);
  const [error, setError] = useState('');
  const load = useCallback(() => {
    const from = new Date(`${businessToday()}T12:00:00Z`);
    from.setUTCDate(from.getUTCDate() - DAYS_BACK);
    return api(`/api/v1/verifications?date_from=${from.toISOString().slice(0, 10)}`, { token })
      .then(out => { setItems(Array.isArray(out) ? out : (out?.items || [])); setError(''); })   // {total, items}
      .catch(() => { setItems([]); setError(text.loadFailed); });
  }, [token]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { load(); }, [load]);
  if (items === null) return <p className="cx-empty" role="status" data-no-i18n>{text.loading}</p>;
  const byDate = (a, b) => String(b.work_date).localeCompare(String(a.work_date)) || b.id - a.id;
  const waiting = items.filter(waitsForWorker).sort(byDate);
  const done = items.filter(i => !waitsForWorker(i)).sort(byDate).slice(0, 30);
  return (
    <div data-no-i18n className="wk-checks">
      {error && <p className="cx-note" data-tone="error" role="alert">{error}</p>}
      <h2 className="cx-h" style={{ fontSize: 16 }}>{text.waiting}{waiting.length ? ` · ${formatNumber(waiting.length, lang)}` : ''}</h2>
      {waiting.length ? <ul className="cx-list">{waiting.map(item => <Card key={item.id} item={item} token={token} text={text} lang={lang} onSaved={load} />)}</ul>
        : <p className="cx-empty">{text.none}</p>}
      {done.length > 0 && <>
        <h2 className="cx-h" style={{ fontSize: 16, marginTop: 16 }}>{text.done}</h2>
        <ul className="cx-list">{done.map(item => <Card key={item.id} item={item} token={token} text={text} lang={lang} onSaved={load} />)}</ul>
      </>}
    </div>
  );
}
