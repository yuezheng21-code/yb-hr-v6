import { useEffect, useState } from 'react';
import { useLang } from '../context/LangContext.jsx';
import { api } from '../services/api.js';
import DataModal from './DataModal.jsx';

const labels = {
  prior: '往期未结，交财务核对|Frühere Abrechnung prüfen|Prior period · finance review|مراجعة مالية لفترة سابقة',
  priorTitle: '查往期未结工时（全仓）|Offene Vorperioden aller Standorte|Check prior periods across sites|فحص الفترات السابقة لجميع المواقع',
  before: '工作日早于|Arbeitstag vor|Work date before|تاريخ العمل قبل',
  note: '只列待核对记录，不触发补发。|Nur Prüfung, keine Auszahlung.|Review only. No payment is triggered.|للمراجعة فقط دون صرف.',

  draft: '草稿待提交|Entwurf einreichen|Submit draft|تقديم المسودة',
  wh_pending: '驻仓待审|Standortfreigabe fehlt|Site approval pending|بانتظار الموقع',
  fin_pending: '财务待入账|Buchung ausstehend|Finance booking pending|بانتظار الترحيل المالي',
  rejected: '退回待核对|Zurückgewiesen|Rejected · review|مرفوض للمراجعة',
  unknown: '状态待核对|Status prüfen|Check status|تحقق من الحالة',
  ready: '满足汇总条件|Für Abrechnung geeignet|Eligible for aggregation|مؤهل للتجميع',
  floor: '保底已计，差额待核|Grundbetrag erfasst, Rest offen|Floor recorded, balance pending|سُجل الحد الأدنى، الفرق قيد التحقق',
  quantity: '计件量待确认|Menge prüfen|Confirm quantity|تأكيد الكمية',
  supplier_missing: '核对供应商绑定|Lieferant fehlt|Check supplier link|تحقق من ربط المورد',
  verification: '核对工时及计件确认|Zeit und Menge prüfen|Verify hours and units|تحقق من الساعات والكمية',
  acceptance: '核对甲方确认或交付证明|Kundenfreigabe oder Nachweis prüfen|Check acceptance or delivery proof|تحقق من القبول أو إثبات التسليم',
  dispute: '员工异议，单独复核|Einwand separat prüfen|Review employee objection separately|راجع اعتراض الموظف بشكل مستقل',
  title: '月结前核对|Monatsprüfung|Month-end checks|مراجعة نهاية الشهر',
  records: '工时单|Zeitnachweise|Timesheets|سجلات الوقت',
  attention: '需跟进|Prüfen|Needs attention|تحتاج متابعة',
  empty: '本月无对应工时单|Keine Einträge im Monat|No matching timesheets this month|لا توجد سجلات لهذا الشهر',
  sites: '全部仓库|Alle Standorte|All sites|جميع المستودعات',
  failed: '核对未完成，请重试|Prüfung fehlgeschlagen|Check unavailable. Retry.|تعذرت المراجعة، أعد المحاولة',
  refresh: '重新核对|Neu prüfen|Recheck|إعادة التحقق',
  history: '修改历史|Verlauf|History|السجل',
  prev: '上一页|Zurück|Previous|السابق',
  next: '下一页|Weiter|Next|التالي',
  own: '甲方确认不影响自有员工工资核对。异议另行跟进。|Kundenfreigaben beeinflussen die eigene Lohnprüfung nicht. Einwände separat klären.|Client confirmation does not gate employee pay. Review objections separately.|لا يرتبط فحص أجور الموظفين بتأكيد العميل. تراجع الاعتراضات منفصلة.',
  supplier: '按合同模式核对甲方确认或交付证明。|Kundenfreigabe oder Nachweis je Vertragsart prüfen.|Check acceptance or proof according to the contract type.|تحقق من القبول أو الإثبات حسب نوع العقد.',
};
export const closeText = (lang, key) => labels[key].split('|')[({zh:0, de:1, en:2, ar:3})[lang] ?? 2];
export const checkUrl = (period, source, site = '', offset = 0) =>
  '/api/v1/settlements/preflight?' + new URLSearchParams({period, source, offset, ...(site ? {site} : {})});

function Details({ rows, t, show, wrap }) {
  return <>{rows.map(row => <div key={row.id} style={{...wrap, paddingBlock:10, borderBottom:'1px solid var(--bd)'}}>
    <bdi>{row.number}</bdi><bdi>{row.day}</bdi><span>{row.site} · {row.line}</span>
    <span>{t(row.reason)}{row.disputed && ' · ' + t('dispute')}</span>
    <button type="button" className="mz-btn mz-btn-s" onClick={() => show(row)}>{t('history')}</button>
  </div>)}</>;
}

function PriorCheck({ period, t, token, show, wrap }) {
  const [offset, setOffset] = useState(null);
  const [report, setReport] = useState(null);
  const [error, setError] = useState(false);
  useEffect(() => {
    if (offset == null) return;
    let live = true;
    setError(false);
    setReport(null);
    const query = new URLSearchParams({period, offset});
    api('/api/v1/settlements/preflight/prior?' + query, {token})
      .then(data => { if (live) setReport(data); })
      .catch(() => { if (live) setError(true); });
    return () => { live = false; };
  }, [offset, period, token]);
  return <div style={{marginTop:12}}>
    <button type="button" className="mz-btn" aria-expanded={offset !== null}
      onClick={() => setOffset(offset == null ? 0 : null)}>{t('priorTitle')}</button>
    {offset !== null && (error ? <p role="alert">{t('failed')}</p> : !report ? <p role="status">…</p> : <>
      <p>{t('before')} <bdi>{report.before}</bdi> · {t('prior')} {report.prior} · {t('quantity')} {report.quantity}</p>
      <p className="tm">{t('note')}</p>
      <Details rows={report.details} t={t} show={show} wrap={wrap} />
      {offset > 0 && <button className="mz-btn" onClick={() => setOffset(Math.max(0, offset-report.limit))}>{t('prev')}</button>}
      {offset + report.limit < report.total && <button className="mz-btn" onClick={() => setOffset(offset+report.limit)}>{t('next')}</button>}
    </>)}
  </div>;
}

export default function SettlementCheck({ snapshot, token, retry, loading, prior }) {
  const { lang } = useLang();
  const t = key => closeText(lang, key);
  const [site, setSite] = useState('');
  const [offset, setOffset] = useState(0);
  const [view, setView] = useState(snapshot);
  const [history, setHistory] = useState(null);
  const [error, setError] = useState(false);
  useEffect(() => {
    let live = true;
    setError(false);
    if (!snapshot || (!site && !offset)) { setView(snapshot); return; }
    setView(null);
    api(checkUrl(snapshot.period, snapshot.source, site, offset), { token })
      .then(data => { if (live) setView(data); }).catch(() => { if (live) setError(true); });
    return () => { live = false; };
  }, [site, offset, snapshot, token]);
  const wrap = {display:'flex', alignItems:'center', flexWrap:'wrap', gap:10};
  return <section className="mz-card" data-no-i18n style={{marginBottom:12, padding:14}}>
    <div style={wrap}>
      <strong>{t('title')}</strong>
      {snapshot && <select className="fs" aria-label={t('sites')} value={site} onChange={e => {setSite(e.target.value); setOffset(0);}}>
        <option value="">{t('sites')}</option>
        {snapshot.sites.map(s => <option key={s}>{s}</option>)}
      </select>}
      <button type="button" className="mz-btn mz-btn-s" disabled={loading} onClick={retry}>{t('refresh')}</button>
    </div>
    {!snapshot || error ? <p role="alert">{t('failed')}</p> : !view ? <p role="status">…</p> : <>
      {!view.total ? <p>{t('empty')}</p> : <>
        <div style={{...wrap, marginBlock:12}}>
          <span>{t('records')} <b>{view.total}</b></span>
          <span>{t('ready')} <b>{view.counts.ready || 0}</b></span>
          <span style={{color:view.affected ? 'var(--og)' : 'inherit'}}>{t('attention')} <b>{view.affected}</b></span>
        </div>
        <p className="tm">{t(view.source === 'employee' ? 'own' : 'supplier')}</p>
        <div style={wrap}>{Object.entries(view.counts).filter(([k]) => k !== 'ready').map(([key,n]) =>
          <span className="mz-badge" key={key}>{t(key)} · {n}</span>)}
          {!!view.worker_disputes && <span>{t('dispute')} · {view.worker_disputes}</span>}
        </div>
        {view.affected > 0 && <details open={offset > 0 || undefined} style={{marginTop:10}}>
          <summary style={{cursor:'pointer'}}>{t('attention')} · {view.affected}</summary>
          <Details rows={view.details} t={t} show={setHistory} wrap={wrap} />
        </details>}
      </>}
      {(offset > 0 || view.affected > view.limit) && <div style={{...wrap, marginTop:10}}>
        <button type="button" className="mz-btn" disabled={!offset} onClick={() => setOffset(Math.max(0,offset-view.limit))}>{t('prev')}</button>
        <bdi>{offset + (view.details.length ? 1 : 0)}–{offset + view.details.length} / {view.affected}</bdi>
        <button type="button" className="mz-btn" disabled={offset + view.limit >= view.affected} onClick={() => setOffset(offset + view.limit)}>{t('next')}</button>
      </div>}
    </>}
    {prior && snapshot && <PriorCheck period={snapshot.period} token={token} show={setHistory} wrap={wrap} t={t} />}
    {history && <DataModal token={token} title={t('history') + ' · ' + history.number}
      path={'/api/v1/timesheets/' + history.id + '/history'} onClose={() => setHistory(null)}
      labels={{id:null, entry_hash:null, action:'操作', actor:'操作人', actor_role:'角色', recorded_at:'时间', changes:'改动'}} />}
  </section>;
}
