import { useEffect, useRef, useState } from 'react';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { formatDateTime } from '../i18n/locale.js';
import { uiText } from '../i18n/uiText.js';
import '../styles/corrections.css';   // the worker panels share one set of small classes (cards, chips, buttons, notes)

// F-17: the worker's inbox. Corrections, their answers and case notices are sent as system messages; until now a worker had
// no door to them. Texts: zh / de / en / ar; the other languages read English.
const TEXT = {
  zh: { title: '消息', empty: '还没有消息。', unread: '未读', markRead: '标为已读', markAll: '全部标为已读', refresh: '刷新', more: '更早的消息', loading: '加载中…', loadFailed: '消息没有加载出来，请点「刷新」。', saveFailed: '没有保存成功，请再试一次。', from: '来自' },
  de: { title: 'Nachrichten', empty: 'Noch keine Nachrichten.', unread: 'Ungelesen', markRead: 'Als gelesen markieren', markAll: 'Alle als gelesen markieren', refresh: 'Aktualisieren', more: 'Ältere Nachrichten', loading: 'Wird geladen…', loadFailed: 'Die Nachrichten konnten nicht geladen werden. Bitte „Aktualisieren“ tippen.', saveFailed: 'Das Speichern hat nicht geklappt. Bitte noch einmal versuchen.', from: 'Von' },
  en: { title: 'Messages', empty: 'No messages yet.', unread: 'Unread', markRead: 'Mark as read', markAll: 'Mark all as read', refresh: 'Refresh', more: 'Older messages', loading: 'Loading…', loadFailed: 'The messages could not be loaded. Tap “Refresh”.', saveFailed: 'It could not be saved. Please try again.', from: 'From' },
  ar: { title: 'الرسائل', empty: 'لا توجد رسائل بعد.', unread: 'غير مقروءة', markRead: 'تعليم كمقروءة', markAll: 'تعليم الكل كمقروء', refresh: 'تحديث', more: 'رسائل أقدم', loading: 'جارٍ التحميل…', loadFailed: 'تعذر تحميل الرسائل. اضغط «تحديث».', saveFailed: 'تعذر الحفظ. حاول مرة أخرى.', from: 'من' },
};
const textFor = lang => (Object.hasOwn(TEXT, lang) ? TEXT[lang] : TEXT.en);
const PAGE = 30;

/** The number of unread messages, for the badge on the tab. */
export function useUnreadCount(token, refreshKey) {
  const [count, setCount] = useState(0);
  useEffect(() => {
    let live = true;
    api('/api/v1/messages/unread-count', { token }).then(r => { if (live && Number.isSafeInteger(r?.unread)) setCount(r.unread); }).catch(() => {});
    return () => { live = false; };
  }, [token, refreshKey]);
  return count;
}

/** An automatic message names the function it comes from (打卡, 入职材料, 替岗 ...): shown in the reader's language.
 *  A person's name stays as it is. */
export const senderName = (m, lang) => m.sender === 'system' ? uiText(m.sender_display, lang) : m.sender_display;

export default function WorkerMessages({ token, onChange }) {
  const { lang } = useLang();
  const text = textFor(lang);
  const [items, setItems] = useState([]), [more, setMore] = useState(false), [state, setState] = useState('loading'), [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const live = useRef(true);
  const load = async (skip = 0) => {
    const result = await api(`/api/v1/messages?skip=${skip}&limit=${PAGE + 1}`, { token });
    if (!live.current) return;
    const list = Array.isArray(result) ? result : [];   // a 401 answers nothing
    setItems(skip ? prev => [...prev, ...list.slice(0, PAGE)] : list.slice(0, PAGE));
    setMore(list.length > PAGE);
    setState('ready'); setError('');
  };
  useEffect(() => {
    live.current = true;
    load(0).catch(() => { if (live.current) { setState('failed'); setError(text.loadFailed); } });
    return () => { live.current = false; };
  }, [token]);   // eslint-disable-line react-hooks/exhaustive-deps
  const run = async fn => {
    if (busy) return;
    setBusy(true); setError('');
    try { await fn(); onChange?.(); } catch { if (live.current) setError(text.saveFailed); } finally { if (live.current) setBusy(false); }
  };
  const markRead = id => run(async () => { await api(`/api/v1/messages/${id}/read`, { method: 'POST', token }); if (live.current) setItems(list => list.map(m => (m.id === id ? { ...m, is_read: true } : m))); });
  const markAll = () => run(async () => { await api('/api/v1/messages/read-all', { method: 'POST', token }); if (live.current) setItems(list => list.map(m => ({ ...m, is_read: true }))); });
  const refresh = () => run(() => load(0).catch(() => { if (live.current) { setState('failed'); setError(text.loadFailed); } }));
  const unread = items.filter(m => !m.is_read).length;

  return <section className="cx" style={{ margin: '0 auto', maxWidth: 560, borderRadius: 14 }} dir={lang === 'ar' ? 'rtl' : 'ltr'} aria-label={text.title}>
    <div className="cx-body" style={{ paddingTop: 16 }}>
      <div className="cx-row-top"><h2 className="cx-h" style={{ fontSize: 17 }}>{text.title}</h2>
        <div className="cx-actions">
          <button type="button" className="cx-btn" data-quiet="true" disabled={busy} onClick={refresh}>{text.refresh}</button>
          <button type="button" className="cx-btn" data-quiet="true" disabled={busy || !unread} onClick={markAll}>{text.markAll}</button>
        </div></div>
      {error && <p className="cx-note" data-tone="error" role="alert">{error}</p>}
      {state === 'loading' ? <p className="cx-empty" role="status">{text.loading}</p>
        : !items.length && state === 'ready' ? <p className="cx-empty">{text.empty}</p>
        : <ul className="cx-list">{items.map(m => <li key={m.id} className="cx-row" style={m.is_read ? undefined : { borderColor: 'var(--ac)' }}>
          <div className="cx-row-top"><b dir="auto">{m.subject}</b>{!m.is_read && <span className="cx-chip" data-tone="wait">{text.unread}</span>}</div>
          <div className="cx-meta"><bdi>{formatDateTime(m.created_at, lang)}</bdi>{m.sender_display && <> · {text.from} <bdi>{senderName(m, lang)}</bdi></>}</div>
          {m.body && <p className="cx-text" dir="auto">{m.body}</p>}
          {!m.is_read && <div className="cx-actions"><button type="button" className="cx-btn" data-quiet="true" disabled={busy} onClick={() => markRead(m.id)}>{text.markRead}</button></div>}
        </li>)}</ul>}
      {more && <div className="cx-pager"><button type="button" className="cx-btn" data-quiet="true" disabled={busy} onClick={() => run(() => load(items.length))}>{text.more}</button></div>}
    </div>
  </section>;
}
