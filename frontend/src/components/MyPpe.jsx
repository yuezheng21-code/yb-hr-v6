import { useCallback, useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { formatDate } from '../i18n/locale.js';

// 安全用品签收 on the worker's phone (owner, 2026-11-21: the person confirms on the phone; who cannot use the phone has
// the site manager confirm in person, routers/hr_management.acknowledge_ppe). Shown only while something waits for the
// person's confirmation. Texts: zh / de / en / ar; the other languages read English.
const TEXT = {
  zh: { title: '安全用品：请确认已领到', hint: '领到了就点「确认已领到」。还没领到，请找驻仓经理。', confirm: '确认已领到', done: '已确认，谢谢', size: '尺码', from: '发放日期', failed: '没有保存成功，请再试一次。' },
  de: { title: 'Schutzausrüstung: Erhalt bestätigen', hint: 'Erhalten? Dann „Erhalt bestätigen“ tippen. Noch nicht erhalten: bitte an die Standortleitung wenden.', confirm: 'Erhalt bestätigen', done: 'Bestätigt, danke', size: 'Größe', from: 'Ausgegeben am', failed: 'Das Speichern hat nicht geklappt. Bitte noch einmal versuchen.' },
  en: { title: 'Protective equipment: confirm receipt', hint: 'Received it? Tap “Confirm receipt”. Not received yet: please ask the site manager.', confirm: 'Confirm receipt', done: 'Confirmed, thank you', size: 'Size', from: 'Issued on', failed: 'It could not be saved. Please try again.' },
  ar: { title: 'معدات الحماية: أكّد الاستلام', hint: 'هل استلمتها؟ اضغط «تأكيد الاستلام». إذا لم تستلمها بعد، راجع مدير الموقع.', confirm: 'تأكيد الاستلام', done: 'تم التأكيد، شكرًا', size: 'المقاس', from: 'تاريخ الصرف', failed: 'تعذر الحفظ. حاول مرة أخرى.' },
};
const textFor = lang => (Object.hasOwn(TEXT, lang) ? TEXT[lang] : TEXT.en);

export default function MyPpe({ token }) {
  const { lang } = useLang();
  const text = textFor(lang);
  const [rows, setRows] = useState([]);
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState('');
  const load = useCallback(() => api('/api/v1/hr/my/ppe-issues', { token }).then(setRows).catch(() => setRows([])), [token]);
  useEffect(() => { load(); }, [load]);
  const waiting = rows.filter(r => !r.acknowledged_at);
  if (!waiting.length) return null;
  const confirm = async id => {
    setBusy(id); setError('');
    try { await api(`/api/v1/hr/ppe-issues/${id}/acknowledge`, { method: 'POST', token }); await load(); }
    catch { setError(text.failed); } finally { setBusy(null); }
  };
  return (
    <section className="cx-card" data-no-i18n style={{ margin: '0 0 12px', padding: 12, border: '1px solid var(--og, #ea580c)', borderRadius: 12, display: 'grid', gap: 8 }}>
      <b dir="auto">{text.title}</b>
      <p className="cx-text" dir="auto" style={{ margin: 0, fontSize: 13 }}>{text.hint}</p>
      {error && <p className="cx-note" data-tone="error" role="alert">{error}</p>}
      {waiting.map(r => (
        <div key={r.id} style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap', borderTop: '1px solid var(--bd)', paddingTop: 8 }}>
          <span dir="auto"><bdi>{r.item_name}</bdi>{r.size ? <> · {text.size} <bdi>{r.size}</bdi></> : null} × <bdi>{r.quantity}</bdi>
            <span className="cx-meta" style={{ display: 'block' }}>{text.from} <bdi>{formatDate(r.issued_on, lang)}</bdi></span></span>
          <button type="button" className="cx-btn" disabled={busy === r.id} onClick={() => confirm(r.id)}>{text.confirm}</button>
        </div>
      ))}
    </section>
  );
}
