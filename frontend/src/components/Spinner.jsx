import { useEffect, useState } from 'react';
import { useLang } from '../context/LangContext.jsx';
import { Loader2 } from 'lucide-react';
import { stalledNote, stopsLoading, STILL_LOADING_AFTER, FAILED_GRACE } from '../services/stalledLoad.js';

export function Spinner() {
  return <span className="spin" style={{ display: 'inline-flex' }}><Loader2 size={16} strokeWidth={1.75} /></span>;
}

/** "Loading" for a page or a panel.
 *  Most pages show this until their first request has answered and only put a failure into a toast. A request that
 *  was refused or lost then left the page on "loading" for good (patrol 2026-11-20: 企业研究 for 行政, 集团公司 for a
 *  manager). So the spinner itself notices: a request failed while it was up and it is still up a moment later ->
 *  say that it did not load and why; nothing failed but it is up for long -> say so and offer a reload. */
export function Loading() {
  const { t, ui } = useLang();
  const [note, setNote] = useState(null);
  useEffect(() => {
    let timer = null;
    const failed = event => {
      if (!stopsLoading(event.detail)) return;
      clearTimeout(timer);
      timer = setTimeout(() => setNote(stalledNote(event.detail)), FAILED_GRACE);
    };
    window.addEventListener('hr:api-error', failed);
    const slow = setTimeout(() => setNote(current => current || stalledNote(null)), STILL_LOADING_AFTER);
    return () => { window.removeEventListener('hr:api-error', failed); clearTimeout(timer); clearTimeout(slow); };
  }, []);
  if (note?.failed) {
    return (
      <div className="loading" role="alert" style={{ flexDirection: 'column', textAlign: 'center' }}>
        <b style={{ color: 'var(--tx)' }}>{ui(note.title)}</b>
        <span>{ui(note.text)}</span>
        <button type="button" className="mz-btn" onClick={() => window.location.reload()}>{ui('刷新页面')}</button>
      </div>
    );
  }
  return (
    <div className="loading" style={note ? { flexDirection: 'column', textAlign: 'center' } : undefined}>
      <span><Spinner /> {t('c.loading')}</span>
      {note && <>
        <span>{ui(note.text)}</span>
        <button type="button" className="mz-btn" onClick={() => window.location.reload()}>{ui('刷新页面')}</button>
      </>}
    </div>
  );
}
