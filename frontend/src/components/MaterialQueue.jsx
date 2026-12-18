import { useEffect, useState } from 'react';
import { useLang } from '../context/LangContext.jsx';
import { api } from '../services/api.js';
import { formatDate } from '../i18n/locale.js';

const labels = {
  all: '进行中|Offen|Open|قيد المتابعة',
  missing: '缺必交材料|Pflichtangaben fehlen|Required items missing|نواقص إلزامية',
  draft: '已上传未提交|Hochgeladen, nicht eingereicht|Uploaded only|مرفوع دون إرسال',
  returned: '退回补交|Zur Korrektur|Returned|مطلوب تصحيح',
  waiting: '待人事核对|Prüfung durch HR|HR review|بانتظار المراجعة',
  stale: '待核对 ≥ 48 小时|Seit ≥ 48 Std. ungeprüft|Waiting ≥ 48 h|بانتظار المراجعة ≥ 48 ساعة',
  late: '逾期缺件|Überfällig|Overdue|متأخر',
  assisted: '缺件且无账号|Ohne Zugang, Hilfe nötig|Missing, no login|نواقص دون حساب',
  closed: '已结束|Abgeschlossen|Closed|منتهٍ',
  sites: '全部主仓|Alle Stammlager|All home sites|كل المستودعات الرئيسية',
  types: '全部材料|Alle Unterlagen|All items|كل المستندات',
  help: '按人数统计，同一人可能有多项待办。缺件仅统计必交项。|Pro Person gezählt. Mehrfachnennungen möglich. Nur Pflichtangaben zählen als fehlend.|Counts may overlap. Only required items count as missing.|قد يظهر الشخص في أكثر من فئة. تُحسب النواقص الإلزامية فقط.',
  retry: '重新加载|Erneut laden|Reload|تحديث',
  empty: '没有符合条件的记录|Keine passenden Einträge|No matching records|لا توجد نتائج مطابقة',
  clear: '清空筛选|Zurücksetzen|Reset filters|مسح الفلاتر',
  due: '截止|Fällig|Due|الموعد النهائي',
  handle: '办理|Bearbeiten|Review|مراجعة',
  next: '下一页|Weiter|Next|التالي',
  prev: '上一页|Zurück|Previous|السابق',
  noAccount: '请协助代交|Einreichung unterstützen|Assist with submission|مساعدة في التقديم',
  start: '发起材料收集|Unterlagen anfordern|Request documents|طلب المستندات',
  search: '姓名或工号|Name oder Personalnummer|Name or staff ID|الاسم أو الرقم الوظيفي',
  joined: '入职|Eintritt|Start|البدء',
  checked: '已核对|Geprüft|Checked|تمت المراجعة',
  complete: '已齐|Vollständig|Complete|مكتمل',
  cancelled: '已取消|Abgebrochen|Cancelled|ملغى',
  reminders: '自动提醒|Automatische Erinnerungen|Automatic reminders|التذكيرات التلقائية',
  nextReminder: '下次提醒|Nächste Erinnerung|Next reminder|التذكير التالي',
  schedule: '截止前 {before} 天和当天提醒。逾期后每 {every} 天提醒一次，最多 {times} 次。待审满 48 小时提醒人事。|Erinnerung {before} Tage vor und am Stichtag. Danach alle {every} Tage, bis zu {times} Mal. HR wird nach 48 Stunden informiert.|Reminders {before} days before and on the due date. Then every {every} days up to {times} times. HR is alerted after 48 hours of waiting.|تذكير قبل الموعد بـ {before} أيام وفي يوم الموعد، ثم كل {every} أيام حتى {times} مرات. يتم تنبيه الموارد البشرية بعد 48 ساعة من الانتظار.',
  tip: '员工、驻仓经理或人事可提交材料。人事核对通过后，信息写入花名册，文件归入人事档案。|Beschäftigte, Standortleitung oder HR reichen Unterlagen ein. Nach Prüfung übernimmt HR Angaben und Dateien in die Personalakte.|Workers, site managers or HR can submit. Once HR approves, details update the roster and files go into the personnel record.|يمكن للموظف أو مدير المستودع أو الموارد البشرية التقديم. تُحدّث البيانات وتُحفظ الملفات بعد اعتماد الموارد البشرية.',
};
const stages = ['all', 'missing', 'draft', 'returned', 'waiting', 'stale', 'late', 'assisted', 'closed'];
const initial = { page: 1, code: '', stage: 'all', warehouse: '', q: '' };
const rowStyle = { display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 8 };
const button = 'mz-btn mz-btn-s';

export default function MaterialQueue({ token, revision, show, start }) {
  const { ui, lang } = useLang();
  const t = key => labels[key].split('|')[({ zh: 0, de: 1, en: 2, ar: 3 })[lang] ?? 2];
  const [filter, setFilter] = useState(initial);
  const [query, setQuery] = useState('');
  const [result, setResult] = useState(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const data = result?.owner === token ? result.data : null;
  const change = patch => setFilter(prev => ({ ...prev, page: 1, ...patch }));
  useEffect(() => {
    if (filter.q === query.trim()) return;
    const timer = setTimeout(() => change({ q: query.trim() }), 300);
    return () => clearTimeout(timer);
  }, [query, filter.q]);
  useEffect(() => {
    let current = true;
    setLoading(true);
    setError('');
    api('/api/v1/onboarding-docs/queue', { token, method: 'POST', body: filter })
      .then(next => { if (current && next) setResult({ owner: token, data: next }); })
      .catch(e => { if (current) { setResult(null); setError(e.message || t('retry')); } })
      .finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, [filter, token, revision]); // eslint-disable-line react-hooks/exhaustive-deps
  const updating = loading || filter.q !== query.trim();
  return <section data-no-i18n style={{ display: 'grid', gap: 14, minWidth: 0 }}>
    <header style={{ ...rowStyle, justifyContent: 'space-between' }}>
      <h2 style={{ margin: 0 }}>{ui('入职材料')}</h2>
      <button type="button" className={button + ' mz-btn-primary'} onClick={start}>{t('start')}</button>
    </header>
    <div className="mz-hint">{t('tip')}</div>
    {data?.rules && <details className="mz-muted">
      <summary style={{ cursor: 'pointer' }}>{t('reminders')}</summary>
      {t('schedule').replace('{before}', data.rules.before.filter(Boolean).join(' / '))
        .replace('{every}', data.rules.every).replace('{times}', data.rules.times)}
    </details>}
    <div style={rowStyle}>
      <input className="fi" dir="auto" type="search" autoComplete="off" maxLength={60}
        aria-label={t('search')} placeholder={t('search')} value={query} onChange={e => setQuery(e.target.value)} />
      <select className="fi" aria-label={t('sites')} value={filter.warehouse} onChange={e => change({ warehouse: e.target.value })}>
        <option value="">{t('sites')}</option>
        {data?.warehouses.map(site => <option key={site}>{site}</option>)}
      </select>
      <select className="fi" aria-label={t('types')} value={filter.code} onChange={e => change({ code: e.target.value })}>
        <option value="">{t('types')}</option>
        {Object.entries(data?.materials || {}).map(([code, label]) => <option key={code} value={code}>{ui(label)}</option>)}
      </select>
      <button className={button} type="button" onClick={() => { setQuery(''); setFilter({ ...initial }); }}>{t('clear')}</button>
    </div>
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(150px, 100%), 1fr))', gap: 6 }}>
      {stages.map(stage => <button key={stage} type="button" data-stage={stage} aria-pressed={filter.stage === stage}
        onClick={() => change({ stage })} className={button + (filter.stage === stage ? ' mz-btn-primary' : '')}
        style={{ ...rowStyle, justifyContent: 'space-between', whiteSpace: 'normal', textAlign: 'start', height: 'auto', minHeight: 40 }}>
        {t(stage)} <b>{updating ? '…' : data?.summary[stage] ?? '–'}</b>
      </button>)}
    </div>
    <div className="mz-muted">{t('help')}</div>
    {error ? <div role="alert">{error} <button type="button" className={button} onClick={() => change({})}>{t('retry')}</button></div>
      : updating ? <div role="status">{ui('加载中…')}</div>
      : !data?.total ? <div className="mz-empty">{t('empty')}</div>
      : <>
        <div style={{ display: 'grid', gap: 8 }}>
          {data.items.map(row => {
            const closed = row.status === 'complete' || row.status === 'cancelled';
            const tags = row.items.filter(i => i.draft || i.status === 'submitted' || i.status === 'returned' || (i.required && i.status === 'pending'));
            return <article className="mz-card" key={row.id} data-status={row.status}
              style={{ ...rowStyle, gap: 14, padding: 14, overflowWrap: 'anywhere' }}>
              <div style={{ flex: '1 1 155px' }}>
                <bdi><strong>{row.name}</strong> · {row.emp_no}</bdi>
                <div className="mz-muted"><bdi>{row.warehouse || '—'}</bdi>{row.join_date && <> · {t('joined')} {formatDate(row.join_date, lang)}</>}</div>
              </div>
              <div style={{ flex: '2 1 240px', minWidth: 0 }}>
                {closed ? t(row.status) : <div style={rowStyle}>
                  {tags.map(item => <span className="mz-tag" key={item.code}
                    style={{ whiteSpace: 'normal', fontWeight: filter.code === item.code ? 700 : 400 }}>
                    {ui(data.materials[item.code])} · {t(item.draft ? 'draft' : item.status === 'submitted' ? 'waiting' : item.status === 'returned' ? 'returned' : 'missing')}
                  </span>)}
                  {!row.has_login && row.progress.missing > 0 && <strong>{t('noAccount')}</strong>}
                </div>}
              </div>
              <div style={{ flex: '1 1 110px', fontSize: 13 }}>
                <div style={{ color: row.overdue_days ? 'var(--rd, #b43625)' : undefined }}>{t('due')} {formatDate(row.due_date, lang)}</div>
                {row.overdue_days > 0 && <b>{t('late') + ' +' + row.overdue_days}</b>}
                {row.next_reminder && row.has_login && <div>{t('nextReminder')} {formatDate(row.next_reminder, lang)}</div>}
                <div>{t('checked')} {row.progress.done}/{row.progress.required}</div>
              </div>
              <button type="button" className={button} onClick={() => show(row.id)}>{closed ? ui('查看') : t('handle')}</button>
            </article>;
          })}
        </div>
        <nav style={{ ...rowStyle, justifyContent: 'center' }}>
          <button type="button" className={button} disabled={data.page <= 1} onClick={() => change({ page: data.page - 1 })}>{t('prev')}</button>
          <bdi>{(data.page - 1) * data.size + 1}–{Math.min(data.page * data.size, data.total)} / {data.total}</bdi>
          <button type="button" className={button} disabled={data.page * data.size >= data.total} onClick={() => change({ page: data.page + 1 })}>{t('next')}</button>
        </nav>
      </>}
  </section>;
}
