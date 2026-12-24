import { useEffect, useRef, useState } from 'react';
import { useLang } from '../context/LangContext.jsx';
import { businessToday, formatDateTime } from '../i18n/locale.js';
import { api } from '../services/api.js';
import { reviewText } from './reviewText.js';
import './managementReviews.css';

const base = '/api/v1/management/reviews/';
const tracks = ['monthly', 'assessment'];

function ReviewForm({ row, track, weights, text, send, busy }) {
  const { t, questions } = text;
  const { lang } = useLang();
  const { data, actions, warning } = row[track];
  const [action, choose] = useState(actions[0]);
  const assessment = track === 'assessment';
  const score = data.evaluation;
  const fields = data.policy?.weights || weights;
  const writing = action === 'evaluate' && !assessment;
  const labels = { plan: 'goal', reflect: 'reflection', answer: 'reflection', evaluate: 'evaluation',
    return: 'returned', approve: 'approval', acknowledge: 'receipt' };
  const submit = e => {
    e.preventDefault();
    const values = new FormData(e.currentTarget);
    const body = { action, version: row[track].version, grade: row.grade, note: values.get('note').trim() };
    if (action === 'answer') body.answers = values.getAll('answers');
    if (writing) {
      body.ratings = {};
      body.observations = {};
      for (const key of Object.keys(fields)) {
        body.ratings[key] = Number(values.get(key));
        body.observations[key] = values.get(key + '-source');
      }
    }
    send(row.id, body);
  };
  return <section className="mr-detail">
    {warning && <p className="mr-alert">{t(warning)}</p>}
    {row.no_manager && !warning && <p className="mr-alert">{t('boss')}</p>}
    {data.goal && <p><b>{t('goal')}</b><br/><bdi>{data.goal}</bdi></p>}
    <form onSubmit={submit}>
      <fieldset disabled={busy}>
        {assessment && questions(row.grade).map((question, i) =>
          <label key={i}>{question}
            {action === 'answer' ? <textarea name="answers" dir="auto" minLength={2} maxLength={1200} required />
              : <bdi>{data.answers?.[i]}</bdi>}
          </label>)}
        {data.reflection && <p><b>{t('reflection')}</b><br/><bdi>{data.reflection}</bdi></p>}
        {data.dispute && <p><b>{t('objection')}</b><br/><bdi>{data.dispute}</bdi></p>}
        {data.returned && <p><b>{t('returned')}</b><br/><bdi>{data.returned}</bdi></p>}
        {actions.length > 1 && <select aria-label={t(track)} value={action} onChange={e => choose(e.target.value)}>
          {actions.map(a => <option value={a} key={a}>{t(a)}</option>)}
        </select>}
        {!assessment && <div className="mr-ratings">
          {Object.entries(fields).map(([key, weight]) => <div key={key}>
            <strong>{t(key)} · {weight}%</strong>
            {writing ? <>
              <input aria-label={t(key)} type="number" placeholder="0–100" min="0" max="100" step="1" name={key} required/>
              <textarea aria-label={t(key) + ' · ' + t('evidence')} placeholder={t('evidence')} name={key + '-source'}
                minLength={2} maxLength={1200} dir="auto" required />
            </> : score?.ratings && <><strong>{score.ratings[key]}/100</strong><bdi>{score.observations[key]}</bdi></>}
          </div>)}
        </div>}
        {score?.total && <p><b>{t('total')} · {score.total} / 100</b><br/>{t('time')} · {score.time?.hours ?? '—'}</p>}
        {score && <p><b>{t(score.deferred ? 'defer' : 'evaluation')}</b><br/><bdi>{score.note}</bdi></p>}
        {['approval', 'receipt'].map(k => data[k] && <p key={k}><b>{t(k)}</b><br/><bdi>{data[k]}</bdi></p>)}
        {action && <>
          <label>{t(labels[action] || 'note')}
            <textarea key={action} name="note" dir="auto" minLength={2} maxLength={1200} required />
          </label>
          <button type="submit" className="mz-btn mz-btn-primary">{t(action)}</button>
        </>}
      </fieldset>
    </form>
    {row[track].history.length > 0 && <details style={{ marginTop: 16 }}>
      <summary>{t('history')}</summary>
      {row[track].history.map(entry => <div key={entry.version}>
        <time dateTime={entry.when}>{formatDateTime(entry.when, lang)}</time> · {t(entry.action)}
      </div>)}
    </details>}
  </section>;
}

export default function ManagementReviews({ token, user, compact = false }) {
  const { lang } = useLang();
  const text = reviewText(lang);
  const { t } = text;
  const current = businessToday().slice(0, 7);
  const [period, setPeriod] = useState(current);
  const [track, setTrack] = useState('monthly');
  const [search, setSearch] = useState('');
  const [todo, setTodo] = useState(false);
  const [open, setOpen] = useState(false);
  const [selected, select] = useState(null);
  const [board, setBoard] = useState(null);
  const [version, reload] = useState(0);
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(false);
  const saving = useRef(false);
  const allowed = !['client', 'sup'].includes(user.role);
  useEffect(() => {
    if (!allowed || (!open && !compact) || !period) return;
    let active = true;
    setBoard(null);
    api(base + period, { token }).then(result => { if (active) setBoard(result); })
      .catch(() => { if (active) setStatus('error'); });
    return () => { active = false; };
  }, [period, token, user.id, allowed, compact, open, version]);
  if (!allowed || (compact && !open && !board?.rows?.length)) return null;
  const rows = board?.period === period ? board.rows : [];
  const pending = rows.filter(r => r[track].actions.length);
  const visible = (todo ? pending : rows).filter(r =>
    [r.name, r.grade, r.site].join(' ').toLowerCase().includes(search.trim().toLowerCase()));
  const active = visible.find(r => r.id === selected) || visible[0];
  const send = async (id, body) => {
    if (saving.current) return;
    saving.current = true;
    setBusy(true);
    setStatus('');
    try {
      await api(base + period + '/' + id + '/' + track, { token, method: 'POST', body });
      setStatus('saved');
      setBoard(null);
      reload(v => v + 1);
    } catch (error) { setStatus(error.sourceMessage === 'review_time_changed' ? 'changed' : 'error'); }
    finally { saving.current = false; setBusy(false); }
  };
  return <section data-no-i18n className="mz-card mr-panel">
    <button type="button" className="mr-trigger" disabled={busy} aria-expanded={open} onClick={() => setOpen(!open)}>
      {t('title')} · P4–P9 <span aria-hidden="true">{open ? '−' : '+'}</span>
    </button>
    {open && <>
      <fieldset disabled={busy} className="mr-tools">
        {tracks.map(k => <button key={k} type="button" aria-pressed={track === k}
          className={'mz-btn ' + (track === k ? 'mz-btn-primary' : '')}
          onClick={() => {setTrack(k); setStatus('');}}>{t(k)}</button>)}
        <input aria-label={t('month')} type="month" min="2000-01" max={current} value={period}
          onChange={e => { setPeriod(e.target.value); setStatus(''); setBoard(null); }}/>
        <button type="button" className="mz-btn" onClick={() => {setStatus(''); reload(v => v + 1);}}>{t('reload')}</button>
      </fieldset>
      {status && <p role={status === 'saved' ? 'status' : 'alert'}>{t(status)}</p>}
      {!board && !status && period && <p role="status">{t('loading')}</p>}
      {board && <>
        {!compact && <fieldset disabled={busy} className="mr-tools">
          <input type="search" value={search} placeholder={t('roster')} aria-label={t('roster')} onChange={e => setSearch(e.target.value)} />
          <label><input type="checkbox" checked={todo} onChange={e => setTodo(e.target.checked)} /> {t('actions')} · {pending.length}/{rows.length}</label>
        </fieldset>}
        {active ? <div className="mr-columns">
          <div className="mr-list">{visible.map(r =>
            <button type="button" key={r.id} disabled={busy} aria-pressed={r.id === active.id} onClick={() => {select(r.id); setStatus('');}}>
              <bdi>{r.name} · {r.grade} {t(r.grade)}</bdi>
              <small>{r.site || '—'} · {t(r[track].warning || r[track].state)}</small>
            </button>)}</div>
          <ReviewForm key={[active.id, track, period, active[track].version].join('/')} row={active} track={track}
            weights={board.weights[active.grade]} text={text} send={send} busy={busy} />
        </div> : <p>{t('empty')}</p>}
      </>}
    </>}
  </section>;
}
