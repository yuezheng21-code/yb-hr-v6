import { useRef } from 'react';
import { Camera } from 'lucide-react';
import { useLang } from '../context/LangContext.jsx';

const words = {
  limit: '每份最多 15 MB，可多选|Mehrfachauswahl, max. 15 MB je Datei|Select multiple files, up to 15 MB each|يمكن اختيار عدة ملفات، بحد أقصى 15 ميغابايت لكل ملف',
  draft: '文件已上传，请提交本项供人事核对|Hochgeladen. Bitte zur Prüfung einreichen.|Uploaded. Submit this item for HR review.|تم الرفع. أرسل هذا البند لمراجعة الموارد البشرية',
  tooMany: '超出本项文件数量上限|Zu viele Dateien für diesen Punkt|Too many files for this item|تجاوزت الحد الأقصى للملفات لهذا البند',
  size: '单个文件不能超过 15 MB|Maximal 15 MB je Datei|Maximum 15 MB per file|الحد الأقصى 15 ميغابايت لكل ملف',
  duplicate: '同一项材料中有重复文件|Doppelte Datei für diesen Punkt|Duplicate file for this item|ملف مكرر في هذا البند',
  format: '文件为空或与格式不符|Datei ist leer oder hat ein falsches Format|Empty file or incorrect format|الملف فارغ أو تنسيقه غير صحيح',
  failed: '上传未确认，请刷新核对|Upload nicht bestätigt. Bitte aktualisieren und prüfen.|Upload unconfirmed. Refresh and check.|لم يتم تأكيد الرفع. حدّث الصفحة وتحقق',
};

export default function MaterialUpload({ item, token, endpoint, busy, run, label }) {
  const { lang, ui } = useLang();
  const picker = useRef(null);
  const position = ({ zh: 0, de: 1, en: 2, ar: 3 })[lang] ?? 2;
  const t = key => words[key].split('|')[position];
  const count = item.files?.length || 0;
  const upload = files => run(async () => {
    if (files.length + count > item.max_files) throw new Error(t('tooMany'));
    const form = new FormData();
    for (const file of files) {
      if (file.size > 15 * 1024 * 1024) throw new Error(t('size'));
      if (!file.size || !/\.(pdf|png|jpe?g|webp|heic)$/i.test(file.name)) throw new Error(t('format'));
      form.append('file', file);
    }
    const result = await fetch(endpoint, { method: 'POST', credentials: 'same-origin', body: form,
      headers: token ? { Authorization: 'Bearer ' + token } : {} }).catch(() => null);
    const payload = await result?.json().catch(() => null);
    if (!result?.ok || !payload?.items) {
      const message = payload?.detail;
      const key = Object.keys(words).find(k => words[k].split('|')[0] === message);
      throw new Error(key ? t(key) : typeof message === 'string' ? ui(message) : t('failed'));
    }
    return payload;
  });
  return <div data-no-i18n style={{ display: 'grid', gap: 5, justifyItems: 'start', minWidth: 0 }}>
    {count < item.max_files && <>
      <input type="file" ref={picker} multiple hidden accept=".jpg,.jpeg,.png,.heic,.webp,.pdf,image/jpeg,image/png,image/webp,image/heic,application/pdf"
        onChange={event => {
          const files = Array.from(event.target.files || []);
          event.target.value = '';
          if (files.length && !busy) upload(files);
        }} />
      <button type="button" className="mz-btn mz-btn-s" disabled={busy} onClick={() => picker.current?.click()}>
        <Camera size={14} /> {label}
      </button>
    </>}
    <span className="mz-muted" style={{ fontSize: 12 }}><bdi>{count} / {item.max_files}</bdi> · {t('limit')} · PDF / JPG / PNG / WebP / HEIC</span>
    {count > 0 && ['pending', 'returned'].includes(item.status) && <span role="status" style={{ fontSize: 12, color: 'var(--ac)' }}>{t('draft')}</span>}
  </div>;
}
