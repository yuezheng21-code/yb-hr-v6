import { useEffect, useState } from 'react';
import { api, fetchBlob } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { canApprove, hasPermission } from '../services/permissions.js';

const root = '/api/v1/personnel-corrections';
const wrap = {display:'flex', alignItems:'center', flexWrap:'wrap', gap:10};
const stack = {display:'grid', gap:10, minWidth:0};
const btn = 'mz-btn mz-btn-s';
const labels = {
  title:'人事纠错中心|Personalkorrekturen|Personnel corrections|تصحيح سجلات الموظفين',
  pending:'待处理|Offen|Open|قيد المعالجة', closed:'已办结|Erledigt|Closed|مغلق',
  request:'发起纠错|Korrektur beantragen|Request correction|طلب تصحيح',
  contract:'合同误生效|Vertrag irrtümlich aktiviert|Contract activated in error|تفعيل عقد بالخطأ',
  termination:'离职变更|Austritt ändern|Change departure|تعديل المغادرة',
  archive:'归档更正|Akte berichtigen|Correct archive|تصحيح الأرشيف',
  misactivated:'误录，未签署且尚未开始|Fehleintrag, nicht unterschrieben und noch nicht begonnen|Unsigned future entry made in error|سجل مستقبلي خاطئ وغير موقّع',
  entry_error:'仅内部误录，无有效离职通知|Nur Erfassungsfehler, keine wirksame Kündigung|Internal error, no effective notice|خطأ إدخال دون إشعار إنهاء نافذ',
  continuation:'双方已确认继续履约|Fortsetzung beidseitig bestätigt|Continuation agreed by both parties|اتفاق الطرفين على الاستمرار',
  replacement:'替换独立附件，保留原件|Einzeldatei ersetzen, Original sichern|Replace standalone file, preserve original|استبدال مرفق مستقل وحفظ الأصل',
  manual:'人工办理，仅记录结果|Manuell, nur Ergebnis erfassen|Manual handling, record outcome only|معالجة يدوية وتسجيل النتيجة فقط',
  warning:'审批一经通过立即执行。请先核实原件与双方意愿。已签合同、已离职、旧记录缺少依据或涉及已发工资时走人工办理。|Freigabe wirkt sofort. Originale und Parteiwillen prüfen. Unterschriebene Verträge, vollzogene Austritte, fehlende Nachweise und abgerechnete Monate manuell klären.|Approval takes effect immediately. Check originals and intent. Handle signed contracts, completed departures, missing history or paid periods manually.|ينفذ الاعتماد فورًا. تحقق من الأصل وإرادة الطرفين. عالج العقود الموقعة والمغادرة المكتملة ونقص السجلات والأجور المصروفة يدويًا.',
  fileHint:'仅替换扫描件。有效期和花名册不变。关联凭证或错归他人请人工处理。|Nur der Scan ändert sich. Gültigkeit und Stammdaten bleiben. Verknüpfte oder falsch zugeordnete Belege manuell klären.|Only the scan changes. Expiry and roster stay unchanged. Handle linked or misfiled documents manually.|يتغير الملف فقط دون الصلاحية أو البيانات. عالج المستندات المرتبطة أو الخاطئة يدويًا.',
  date:'业务日期（非预约执行）|Vorgangsdatum (kein Zeitplan)|Record date, not a schedule|تاريخ المعاملة وليس موعد التنفيذ',
  target:'原记录|Originaleintrag|Source record|السجل الأصلي',
  reason:'原因和拟更正内容|Grund und Änderung|Reason and proposed change|السبب والتغيير المطلوب',
  evidence:'凭证编号（请勿填敏感号码）|Belegreferenz ohne sensible Daten|Evidence reference, no sensitive IDs|مرجع الإثبات دون أرقام حساسة',
  noSource:'没有可选记录|Keine passenden Einträge|No eligible records|لا توجد سجلات مناسبة',
  reject:'驳回|Ablehnen|Reject|رفض', withdraw:'撤回|Zurückziehen|Withdraw|سحب',
  finance:'财务复核|Abrechnung prüfen|Payroll review|مراجعة مالية',
  operations:'运营复核|Einsatz prüfen|Operations review|مراجعة التشغيل',
  confirm_manual:'核验人工办理结果|Manuelle Erledigung bestätigen|Confirm manual outcome|تأكيد النتيجة اليدوية',
  apply:'批准并执行|Freigeben und ausführen|Approve and apply|اعتماد وتنفيذ',
  applied:'已执行|Ausgeführt|Applied|تم التنفيذ', confirmed:'人工结果已核验|Manuell bestätigt|Manual result confirmed|تم التحقق يدويًا',
  withdrawn:'已撤回|Zurückgezogen|Withdrawn|مسحوب', rejected:'已驳回|Abgelehnt|Rejected|مرفوض',
  original:'下载原件|Original herunterladen|Download original|تنزيل الأصل',
  proposed:'下载待审件|Neue Datei herunterladen|Download proposed file|تنزيل الملف المقترح',
  check:'我已核实上述事项和办理依据|Angaben und Nachweise geprüft|I checked the details and supporting evidence|راجعت البيانات والأدلة',
  note:'复核意见或办理结果编号|Prüfvermerk oder Ergebnisreferenz|Review note or outcome reference|ملاحظة أو مرجع النتيجة',
  tasks:'核对工资、申报、假期及工时账户；核对排班、派驻、工牌及系统权限。|Abrechnung, Meldungen, Urlaub, Zeitkonto, Schichten, Einsätze, Ausweis und Zugänge prüfen.|Check payroll, filings, leave, time account, shifts, assignments, badge and access.|راجع الرواتب والإقرارات والإجازات والساعات والمناوبات والتكليفات والبطاقة والصلاحيات.',
  none:'暂无记录|Keine Einträge|No records|لا توجد سجلات', refresh:'刷新|Aktualisieren|Refresh|تحديث',
  prev:'上一页|Zurück|Previous|السابق', next:'下一页|Weiter|Next|التالي',
  cancel:'取消误录合同|Fehleintrag stornieren|Cancel erroneous entry|إلغاء السجل الخاطئ',
  end:'结束日|Enddatum|End date|تاريخ الانتهاء', clear:'清除离职日|Austrittsdatum entfernen|Clear departure date|مسح تاريخ المغادرة',
  restorePay:'同时恢复原薪酬记录，取消误录产生的薪酬安排。|Vorherige Vergütung wiederherstellen und irrtümliche Vergütung stornieren.|Restore prior pay records and cancel the pay entry created by mistake.|استعادة سجلات الأجر السابقة وإلغاء الأجر المضاف بالخطأ.',
  blocked:'请改选人工办理，核查签署、起始日、工资锁定、关联文件和历史记录。|Bitte manuell bearbeiten. Unterschrift, Beginn, Abrechnung, Dokumente und Verlauf prüfen.|Choose manual handling. Verify signature, dates, payroll, linked files and history.|اختر المعالجة اليدوية وراجع التوقيع والتواريخ والرواتب والوثائق والسجل.',
  done:'保存成功|Gespeichert|Saved|تم الحفظ', paid:'已锁工资月|Abgerechnete Monate|Paid periods|فترات رواتب مغلقة',
};
const options = {termination:['continuation','entry_error','manual'], contract:['misactivated','manual'], archive:['replacement','manual']};

function NewCase({employeeId, t, token, execute, busy, sources}) {
  const [kind, choose] = useState('termination');
  const [basis, setBasis] = useState('continuation');
  const rows = sources[kind];
  const submit = e => {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    form.set('employee_id', employeeId);
    execute(async () => {
      const r = await fetch(root, {method:'POST', body:form, credentials:'same-origin',
        headers:token ? {Authorization:'Bearer '+token} : {}});
      if (!r.ok) {
        const error = await r.json().catch(() => ({}));
        if (error.detail?.code === 'manual_required') throw new Error(t('blocked')+' · '+error.detail.message);
        throw new Error(typeof error.detail === 'string' ? error.detail : r.statusText);
      }
    });
  };
  return <form onSubmit={submit} style={stack}>
    <div style={wrap}>
      <select className="mz-input" name="kind" aria-label={t('request')} value={kind} onChange={e=>{
        choose(e.target.value); setBasis(options[e.target.value][0]);
      }}>{Object.keys(options).map(k=><option key={k} value={k}>{t(k)}</option>)}</select>
      <select className="mz-input" name="basis" aria-label={t('reason')} value={basis} onChange={e=>setBasis(e.target.value)} style={{maxWidth:'100%'}}>
        {options[kind].map(k=><option key={k} value={k}>{t(k)}</option>)}
      </select>
    </div>
    <div className="mz-hint">{t(kind==='archive'?'fileHint':'warning')}</div>
    {!rows.length ? t('noSource') : <fieldset key={kind} disabled={busy} style={{...stack,border:0,padding:0,margin:0}}>
      <div style={wrap}>
        <label style={stack}>{t('target')}<select name="target" className="mz-input" required style={{maxWidth:'100%'}} defaultValue="">
          <option value="">—</option>{rows.map(r=><option key={r.id} value={r.id}>#{r.id} · {r.label}</option>)}
        </select></label>
        <label style={stack}>{t('date')}<input className="mz-input" type="date" name="effective_date" required defaultValue={sources.today}/></label>
      </div>
      <label style={stack}>{t('reason')}<textarea className="mz-input" name="reason" required minLength={3} maxLength={500}/></label>
      <label style={stack}>{t('evidence')}<input className="mz-input" name="evidence" required minLength={3} maxLength={160} autoComplete="off"/></label>
      {basis==='replacement' && <label style={stack}>PDF / JPEG / PNG · ≤ 15 MB<input style={{maxWidth:"100%"}} name="file" type="file" accept=".pdf,.jpg,.jpeg,.png" required/></label>}
      <label key={basis}><input type="checkbox" required/> {t('check')} · {t(basis)}</label>
      <button className={btn+' mz-btn-p'}>{t('request')}</button>
    </fieldset>}
  </form>;
}

function Record({row:r, t, token, busy, execute, user, error}) {
  const [note, setNote] = useState('');
  const [verified, setVerified] = useState(false);
  const p = r.preview;
  const manual = r.basis==='manual';
  const actions = [];
  if (r.state==='pending' && (!r.subject || r.mine)) {
    if (r.mine) actions.push('withdraw');
    else if (r.check) actions.push(r.check);
    else {
      if (user.role==='admin') actions.push(...r.due);
      if (r.kind==='termination' ? canApprove(user,'termination') : hasPermission(user,'personnel.approve')) {
        actions.push('reject');
        if (!r.due.length) actions.push(manual?'confirm_manual':'apply');
      }
    }
  }
  const download = async proposed => {
    try {
      const blob = await fetchBlob(proposed ? root+'/'+r.id+'/attachment' : '/api/v1/personnel/documents/'+r.target+'/file', token);
      const a = document.createElement('a');
      a.href=URL.createObjectURL(blob);
      a.download='review-'+r.id+(proposed?'-new':'-old')+({'application/pdf':'.pdf','image/jpeg':'.jpg','image/png':'.png'}[blob.type] || '.bin');
      a.click(); setTimeout(()=>URL.revokeObjectURL(a.href),30000);
    } catch (e) { error(e.message); }
  };
  return <article className="mz-card" style={{...stack,padding:14,overflowWrap:'anywhere'}}>
    <div style={wrap}><b>#{r.id} · {t(r.kind)}</b><bdi>{r.name} · {r.number}</bdi>
      <span className="mz-tag">{t(r.state)}</span><bdi>{r.effective_date}</bdi>
      {r.state==='pending' && r.due.map(k=><span className="mz-tag" key={k}>{t(k)}</span>)}
    </div>
    {r.kind!=='archive' && <div className="mz-hint">{t('tasks')}</div>}
    {r.source_day && <div>{t('target')} · {r.source_day}</div>}
    {p && <>
      <div>{t(r.basis)} · #{r.target} <bdi>{p.title}</bdi>{r.new_document && ' → #'+r.new_document}</div>
      <div><bdi>{r.reason}</bdi> · <bdi>{r.evidence}</bdi></div>
      {p.paid.length>0 && <strong>{t('paid')} · {p.paid.join(', ')}</strong>}
      {!manual && r.kind==='termination' && <strong>{t('clear')} · {p.day}</strong>}
      {!manual && r.kind==='contract' && <strong>{t('restorePay')}</strong>}
      {!manual && p.changes.map(c=><div key={c.number}>{c.number} · {c.status==='cancelled' ? t('cancel') :
        t('end')+' '+(c.current||'∞')+' → '+(c.restore||'∞')+' · '+c.status}</div>)}
      {r.attachment && r.state==='pending' && <div style={wrap}>
        <button type="button" className={btn} onClick={()=>download(false)}>{t('original')}</button>
        <button type="button" className={btn} onClick={()=>download(true)}>{t('proposed')}</button>
      </div>}
      {r.steps.map(s=><small className="mz-muted" key={s.action}>
        {new Date(s.at+'Z').toLocaleString('de-DE',{timeZone:'Europe/Berlin'})} · {s.actor} · {t(s.action)} {s.action!=='request' && s.note}
      </small>)}
    </>}
    {actions.length>0 && <>
      <input className="mz-input" placeholder={t('note')} aria-label={t('note')} maxLength={500} value={note} onChange={e=>setNote(e.target.value)}/>
      {!r.mine && <label><input type="checkbox" checked={verified} onChange={e=>setVerified(e.target.checked)}/> {t('check')}</label>}
      <div style={wrap}>{actions.map(action=><button type="button" key={action} className={btn}
        disabled={busy || note.trim().length<3 || (!verified && !['withdraw','reject'].includes(action))}
        onClick={()=>{
          if (['apply','confirm_manual'].includes(action) && !window.confirm(t(action)+' · '+r.name+' #'+r.id+'?')) return;
          execute(()=>api(root+'/'+r.id+'/decision',{token,method:'POST',body:{action,verified,note,revision:r.revision}}));
        }}>{t(action)}</button>)}</div>
    </>}
  </article>;
}

export default function PersonnelCorrections({employeeId, user, token, onChanged}) {
  const {lang} = useLang();
  const t = key => labels[key]?.split('|')[({zh:0,de:1,en:2,ar:3})[lang] ?? 2] || key;
  const [open, expand] = useState(!employeeId);
  const [closed, history] = useState(false);
  const [page, selectPage] = useState(1);
  const [creating, create] = useState(false);
  const [sources, setSources] = useState(null);
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [saved, success] = useState(false);
  const [version, reload] = useState(0);
  const hr = ['hr','admin'].includes(user.role);
  useEffect(()=>{
    if (!open) return;
    let current = true;
    setError(''); setData(null); setSources(null);
    const query = new URLSearchParams({page,closed});
    if (employeeId) query.set('employee_id', employeeId);
    api(creating ? root+'/targets/'+employeeId : root+'?'+query, {token})
      .then(result=>{
        if (!current || !result) return;
        if (creating) setSources(result);
        else if (!result.items.length && page>1) selectPage(page-1);
        else setData(result);
      })
      .catch(e=>{ if (current) setError(e.message); });
    return ()=>{current=false;};
  },[token, employeeId, version, page, open, closed, creating]);
  const execute = async work => {
    setBusy(true); setError(''); success(false);
    try {
      await work();
      success(true); setData(null); create(false); history(false); reload(v=>v+1);
      onChanged?.();
    } catch (e) { setError(e.message); }
    finally { setBusy(false); }
  };
  return <section className="mz-card" data-no-i18n="" style={{...stack,marginBottom:14, padding:12}}>
    <div style={wrap}>
      <button type="button" className={btn} aria-expanded={open} disabled={busy}
        onClick={()=>{expand(!open); success(false);}}>{open?'▾':'▸'} {t('title')}</button>
      {open && <>
        {hr && employeeId && <button type="button" className={btn+' mz-btn-p'} disabled={busy || creating}
          onClick={()=>{create(true); selectPage(1); success(false);}}>{t('request')}</button>}
        {hr && [false,true].map(value=><button type="button" key={String(value)} className={btn}
          disabled={busy} aria-pressed={!creating && closed===value}
          onClick={()=>{history(value); create(false); selectPage(1); success(false);}}>
          {t(value?'closed':'pending')}</button>)}
        {!creating && <button type="button" className={btn} disabled={busy}
          onClick={()=>{reload(v=>v+1); success(false);}}>{t('refresh')}</button>}
      </>}
    </div>
    {open && <>
      {error && <div role="alert" style={{color:'var(--danger,#ac2525)'}}>{error}</div>}
      {saved && <div role="status">{t('done')}</div>}
      {!error && !(creating?sources:data) && <span aria-busy="true">…</span>}
      {creating && sources && <NewCase {...{employeeId,t,token,execute,busy,sources}}/>}
      {!creating && data && <>
        {!data.items.length && <div className="mz-hint">{t('none')}</div>}
        {data.items.map(row=><Record key={row.id+':'+row.revision} {...{row,t,token,busy,execute,user}} error={setError}/>)}
        {(page>1 || data.more) && <div style={wrap}>
          <button type="button" className={btn} disabled={busy || page===1} onClick={()=>selectPage(page-1)}>{t('prev')}</button>
          {page}
          <button type="button" className={btn} disabled={busy || !data.more} onClick={()=>selectPage(page+1)}>{t('next')}</button>
        </div>}
      </>}
    </>}
  </section>;
}
