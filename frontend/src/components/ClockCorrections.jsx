import { useEffect, useRef, useState } from 'react';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { businessToday, formatDate, formatNumber } from '../i18n/locale.js';
import { canAcknowledge, sendCorrection } from './clockCorrectionForm.js';

export const TEXT = {
  zh: { title:'打卡更正', help:'申请由组长或HR审核后生效。已提交、已入账或锁期工时不会在此覆盖；请联系驻仓经理。确认或异议限生效后48小时，最终由服务端校验。', request:'申请更正', add:'补卡', void:'作废原卡', date:'班次工作日', time:'实际打卡时间', site:'仓库代码', type:'打卡方向', in:'上班／返岗', out:'下班／离岗', offset:'实际时间所在日期', same:'工作日当天', next:'工作日次日（夜班）', fold:'冬令时重复小时', auto:'非重复小时', first:'第一次（夏令时）', second:'第二次（标准时）', event:'原打卡编号（不是更正编号）', reason:'原因（5–500字）', submit:'提交申请', refresh:'刷新本人更正', more:'下一页', previous:'上一页', empty:'暂无更正', loading:'加载中…', confirm:'确认更正', object:'提出异议', saved:'操作已保存。', refreshFailed:'操作已保存，但列表刷新失败。请刷新核对，勿重复提交。', unknown:'请求未确认成功。请先刷新核对，再决定是否重试。', pending_approval:'待审批', applied:'已生效', rejected:'已驳回', pending:'待本人确认', confirmed:'已确认', objected:'已提异议', deemed:'已视为确认', 'n/a':'无需确认', reasonInvalid:'原因须为5–500字。', timeInvalid:'请核对日期、时间和夜班选项。', siteInvalid:'请填写不超过10个字符的仓库代码。', eventInvalid:'请填写有效的原打卡编号。', stateInvalid:'当前更正不能操作，请刷新。', voidHelp:'按原卡填写同一工作日、方向、时间、仓库和编号；系统会核对原记录，拒绝不匹配项。', history:'本人更正记录', status:'处理状态', response:'本人反馈', id:'更正编号' },
  de: { title:'Stempelzeit korrigieren', help:'Anträge werden erst nach Prüfung durch Teamleitung oder HR wirksam. Eingereichte, gebuchte oder gesperrte Zeiten werden hier nicht überschrieben; bitte die Standortleitung kontaktieren. Bestätigung oder Einwand innerhalb von 48 Stunden nach Wirksamkeit; der Server prüft die Frist.', request:'Korrektur beantragen', add:'Stempelzeit ergänzen', void:'Originalstempel entwerten', date:'Arbeitstag der Schicht', time:'Tatsächliche Stempelzeit', site:'Standortcode', type:'Stempelrichtung', in:'Arbeitsbeginn / Rückkehr', out:'Arbeitsende / Verlassen', offset:'Datum der tatsächlichen Zeit', same:'Am Arbeitstag', next:'Am Folgetag (Nachtschicht)', fold:'Doppelte Stunde bei Zeitumstellung', auto:'Keine doppelte Stunde', first:'Erstes Vorkommen (Sommerzeit)', second:'Zweites Vorkommen (Normalzeit)', event:'Originalstempel-ID (keine Korrektur-ID)', reason:'Begründung (5–500 Zeichen)', submit:'Antrag senden', refresh:'Eigene Korrekturen aktualisieren', more:'Nächste Seite', previous:'Vorherige Seite', empty:'Keine Korrekturen', loading:'Wird geladen…', confirm:'Korrektur bestätigen', object:'Einwand einreichen', saved:'Vorgang gespeichert.', refreshFailed:'Gespeichert, aber die Liste konnte nicht geladen werden. Bitte aktualisieren und nicht erneut senden.', unknown:'Erfolg nicht bestätigt. Bitte zuerst aktualisieren und prüfen, bevor Sie erneut senden.', pending_approval:'Prüfung ausstehend', applied:'Wirksam', rejected:'Abgelehnt', pending:'Bestätigung ausstehend', confirmed:'Bestätigt', objected:'Einwand eingereicht', deemed:'Als bestätigt behandelt', 'n/a':'Keine Bestätigung erforderlich', reasonInvalid:'Die Begründung muss 5–500 Zeichen enthalten.', timeInvalid:'Datum, Uhrzeit und Nachtschicht prüfen.', siteInvalid:'Standortcode mit höchstens 10 Zeichen angeben.', eventInvalid:'Gültige Originalstempel-ID angeben.', stateInvalid:'Aktion nicht verfügbar. Bitte aktualisieren.', voidHelp:'Arbeitstag, Richtung, Uhrzeit, Standort und ID müssen dem Original entsprechen. Der Server lehnt Abweichungen ab.', history:'Eigene Korrekturen', status:'Bearbeitung', response:'Eigene Rückmeldung', id:'Korrektur-ID' },
  en: { title:'Clock corrections', help:'Requests take effect after team leader or HR review. Submitted, booked or locked hours are not overwritten here; contact your site manager. Confirm or object within 48 hours of application; the server checks the deadline.', request:'Request a correction', add:'Add a missing punch', void:'Void an original punch', date:'Shift work date', time:'Actual punch time', site:'Warehouse code', type:'Punch direction', in:'Clock in / return', out:'Clock out / leave', offset:'Date of actual time', same:'On the work date', next:'Next day (night shift)', fold:'Repeated hour at clock change', auto:'Not a repeated hour', first:'First occurrence (summer time)', second:'Second occurrence (standard time)', event:'Original punch ID (not correction ID)', reason:'Reason (5–500 characters)', submit:'Submit request', refresh:'Refresh my corrections', more:'Next page', previous:'Previous page', empty:'No corrections', loading:'Loading…', confirm:'Confirm correction', object:'Submit objection', saved:'Action saved.', refreshFailed:'Saved, but the list could not refresh. Refresh to check; do not submit again.', unknown:'Success was not confirmed. Refresh and check before retrying.', pending_approval:'Awaiting approval', applied:'Applied', rejected:'Rejected', pending:'Awaiting your confirmation', confirmed:'Confirmed', objected:'Objection submitted', deemed:'Deemed confirmed', 'n/a':'No confirmation required', reasonInvalid:'Reason must contain 5–500 characters.', timeInvalid:'Check the date, time and night shift options.', siteInvalid:'Enter a warehouse code of at most 10 characters.', eventInvalid:'Enter a valid original punch ID.', stateInvalid:'Action unavailable. Refresh the list.', voidHelp:'Use the original work date, direction, time, warehouse and ID. The server rejects mismatches.', history:'My correction history', status:'Processing status', response:'My response', id:'Correction ID' },
  ar: { title:'تصحيح تسجيل الحضور', help:'يسري الطلب بعد مراجعة قائد الفريق أو الموارد البشرية. لا تُستبدل هنا الساعات المقدمة أو المرحلة محاسبياً أو المقفلة؛ تواصل مع مدير الموقع. التأكيد أو الاعتراض خلال 48 ساعة من السريان، ويتحقق الخادم من المهلة.', request:'طلب تصحيح', add:'إضافة تسجيل مفقود', void:'إبطال تسجيل أصلي', date:'يوم عمل الوردية', time:'وقت التسجيل الفعلي', site:'رمز المستودع', type:'اتجاه التسجيل', in:'بدء العمل / العودة', out:'نهاية العمل / المغادرة', offset:'تاريخ الوقت الفعلي', same:'يوم العمل نفسه', next:'اليوم التالي (وردية ليلية)', fold:'الساعة المكررة عند تغيير التوقيت', auto:'ليست ساعة مكررة', first:'المرة الأولى (التوقيت الصيفي)', second:'المرة الثانية (التوقيت القياسي)', event:'معرّف التسجيل الأصلي (وليس معرّف التصحيح)', reason:'السبب (5–500 حرف)', submit:'إرسال الطلب', refresh:'تحديث تصحيحاتي', more:'الصفحة التالية', previous:'الصفحة السابقة', empty:'لا توجد تصحيحات', loading:'جارٍ التحميل…', confirm:'تأكيد التصحيح', object:'تقديم اعتراض', saved:'تم حفظ الإجراء.', refreshFailed:'تم الحفظ، لكن تعذر تحديث القائمة. حدّث للتحقق ولا ترسل مرة أخرى.', unknown:'لم يتأكد نجاح الطلب. حدّث وتحقق قبل إعادة المحاولة.', pending_approval:'بانتظار الموافقة', applied:'سارٍ', rejected:'مرفوض', pending:'بانتظار تأكيدك', confirmed:'مؤكد', objected:'تم تقديم اعتراض', deemed:'اعتُبر مؤكداً', 'n/a':'لا يلزم تأكيد', reasonInvalid:'يجب أن يتكون السبب من 5 إلى 500 حرف.', timeInvalid:'تحقق من التاريخ والوقت وخيارات الوردية الليلية.', siteInvalid:'أدخل رمز مستودع لا يتجاوز 10 أحرف.', eventInvalid:'أدخل معرّف تسجيل أصلي صالحاً.', stateInvalid:'الإجراء غير متاح. حدّث القائمة.', voidHelp:'استخدم يوم العمل والاتجاه والوقت والمستودع والمعرّف المطابقة للتسجيل الأصلي. يرفض الخادم أي اختلاف.', history:'سجل تصحيحاتي', status:'حالة المعالجة', response:'ردّي', id:'معرّف التصحيح' },
};
const initialForm = () => ({ kind:'add', clock_type:'out', work_date:businessToday(), clock_time:'', warehouse_code:'', day_offset:'0', time_fold:'', event_id:'', reason:'' });

// A different account gets a fresh subtree immediately, including form text and outstanding callbacks.
export default function ClockCorrections({ token, user }) {
  return user?.role === 'worker' ? <WorkerCorrections key={`${token ?? ''}:${user.id}:${user.username}`} token={token} /> : null;
}
export function WorkerCorrections({ token }) {
  const { lang } = useLang(), text = TEXT[lang] || TEXT.zh;
  const [rows, setRows] = useState([]), [form, setForm] = useState(initialForm), [notes, setNotes] = useState({});
  const [busy, setBusy] = useState(false), [loading, setLoading] = useState(true), [error, setError] = useState(''), [notice, setNotice] = useState('');
  const [skip, setSkip] = useState(0);
  const active = useRef(false), locked = useRef(false);
  const load = async (offset = skip) => {
    const result = await api(`/api/v1/clock/corrections?skip=${offset}&limit=50`, { token });
    if (active.current) { setRows(result); setSkip(offset); }
  };
  useEffect(() => {
    let live = true; active.current = true;
    api('/api/v1/clock/corrections?skip=0&limit=50', { token })
      .then(result => { if (live) setRows(result); })
      .catch(e => { if (live) setError(e.message); })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; active.current = false; };
  }, [token]);
  const run = async (action, row, offset) => {
    if (locked.current || loading) return;
    locked.current = true; setBusy(true); setError(''); setNotice('');
    try {
      if (action === 'refresh') await load(offset);
      else {
        await sendCorrection(api, token, action, { form, row, reason:notes[row?.id] || '' });
        if (!active.current) return;
        setNotice(text.saved);
        if (action === 'request') setForm(initialForm());
        if (row) setNotes(n => ({ ...n, [row.id]:'' }));
        try { await load(0); } catch { if (active.current) setError(text.refreshFailed); }
      }
    } catch (e) {
      if (active.current) setError(text[e.message] || (e.status ? e.message : text.unknown));
    } finally { if (active.current) setBusy(false); locked.current = false; }
  };
  const update = (key, value) => setForm(f => ({ ...f, [key]:value }));
  const input = (key, type = 'text', extra = {}) => <label style={{ display:'grid',gap:4 }}>{text[key === 'work_date' ? 'date' : key === 'clock_time' ? 'time' : key === 'warehouse_code' ? 'site' : key === 'event_id' ? 'event' : key]}<input className="fi" type={type} required value={form[key]} onChange={e => update(key, e.target.value)} {...extra} /></label>;
  const select = (key, label, choices) => <label style={{ display:'grid',gap:4 }}>{text[label]}<select className="fi" value={form[key]} onChange={e => update(key,e.target.value)}>{choices.map(([v, k]) => <option key={v} value={v}>{text[k]}</option>)}</select></label>;
  return <section dir={lang === 'ar' ? 'rtl' : 'ltr'} style={{ padding:16,marginBlock:16,border:'1px solid var(--bd)',borderRadius:12,background:'var(--bg2)',color:'var(--tx)' }}>
    <h2>{text.title}</h2><p>{text.help}</p>
    {error && <p role="alert">{error}</p>}{notice && <p role="status">{notice}</p>}
    <details><summary>{text.request}</summary><form onSubmit={e => { e.preventDefault(); run('request'); }}>
      <fieldset disabled={busy || loading} style={{ border:0,padding:0,display:'grid',gap:12,gridTemplateColumns:'repeat(auto-fit,minmax(min(100%,220px),1fr))' }}>
        {select('kind','request',[['add','add'],['void','void']])}
        {input('work_date','date')}{input('clock_time','time')}{input('warehouse_code','text',{ maxLength:10,dir:'ltr' })}
        {select('clock_type','type',[['in','in'],['out','out']])}{select('day_offset','offset',[['0','same'],['1','next']])}
        {select('time_fold','fold',[['','auto'],['0','first'],['1','second']])}
        {form.kind === 'void' && <>{input('event_id','number',{ min:1,step:1 })}<p>{text.voidHelp}</p></>}
        <label>{text.reason}<textarea className="fi" required minLength={5} maxLength={500} value={form.reason} onChange={e => update('reason',e.target.value)} /></label>
        <button className="mz-btn mz-btn-primary" type="submit">{text.submit}</button>
      </fieldset>
    </form></details>
    <h3>{text.history}</h3><button type="button" className="mz-btn" disabled={busy || loading} onClick={() => run('refresh',null,0)}>{text.refresh}</button>
    {loading ? <p role="status">{text.loading}</p> : !rows.length ? <p>{text.empty}</p> : <ul style={{ listStyle:'none',padding:0 }}>{rows.map(row => <li key={row.id} style={{ paddingBlock:12,borderBottom:'1px solid var(--bd)' }}>
      <div>{text.id}: <bdi>{formatNumber(row.id,lang)}</bdi> · <bdi>{formatDate(row.work_date,lang)}</bdi> · <bdi>{row.clock_time}</bdi> · <bdi>{row.warehouse_code}</bdi> · {text[row.day_offset === 1 ? 'next' : 'same']}</div>
      <div>{text[row.kind]} · {text[row.clock_type]} · {text.status}: {text[row.status] || row.status} · {text.response}: {text[row.worker_status] || row.worker_status}</div>
      <p dir="auto">{row.reason}</p>{row.worker_objection && <p dir="auto">{row.worker_objection}</p>}
      {canAcknowledge(row) && <fieldset disabled={busy || loading} style={{ border:0,padding:0 }}>
        <button type="button" className="mz-btn" onClick={() => run('confirm',row)}>{text.confirm}</button>
        <label>{text.reason}<textarea className="fi" minLength={5} maxLength={500} value={notes[row.id] || ''} onChange={e => setNotes(n => ({ ...n,[row.id]:e.target.value }))} /></label>
        <button type="button" className="mz-btn" onClick={() => run('object',row)}>{text.object}</button>
      </fieldset>}
    </li>)}</ul>}
    <div style={{ display:'flex',gap:12,flexWrap:'wrap' }}>
      <button className="mz-btn" type="button" disabled={busy || loading || skip === 0} onClick={() => run('refresh',null,Math.max(0,skip-50))}>{text.previous}</button>
      <button className="mz-btn" type="button" disabled={busy || loading || rows.length < 50} onClick={() => run('refresh',null,skip+50)}>{text.more}</button>
    </div>
  </section>;
}
