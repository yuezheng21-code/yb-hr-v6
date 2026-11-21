// 逐条核对 on the worker's phone: texts and the small rules of components/WorkerChecks.jsx, kept in plain JavaScript so the
// unit tests (scripts/test-worker-checks.mjs) can read them.
export const TEXT = {
  zh: {
    waiting: '等你确认', done: '最近处理过的', none: '现在没有要你确认的记录。', loading: '加载中…', loadFailed: '记录没有加载出来，请刷新。',
    time: '工时', piece: '计件', breakMin: '休息 {n} 分钟', hours: '{n} 小时', confirm: '对的，确认', dispute: '不对，提出异议',
    actualHours: '实际工时（小时）', actualBreak: '实际休息（分钟）', actualQty: '实际完成数量', reason: '哪里不对（必填）',
    send: '提交异议', cancel: '取消', confirmed: '你已确认', disputed: '你提出了异议，等公司核实', closed: '公司已处理',
    needReason: '请写明哪里不对。', saveFailed: '没有保存成功，请再试一次。', container: '柜号', hint: '确认表示这条记录对；不对就提出异议并写明原因，公司会核实。',
  },
  de: {
    waiting: 'Zu bestätigen', done: 'Zuletzt bearbeitet', none: 'Im Moment gibt es nichts zu bestätigen.', loading: 'Wird geladen…', loadFailed: 'Die Einträge konnten nicht geladen werden. Bitte neu laden.',
    time: 'Arbeitszeit', piece: 'Stückzahl', breakMin: '{n} Min. Pause', hours: '{n} Std.', confirm: 'Stimmt, bestätigen', dispute: 'Stimmt nicht, Einwand',
    actualHours: 'Tatsächliche Arbeitszeit (Std.)', actualBreak: 'Tatsächliche Pause (Min.)', actualQty: 'Tatsächlich erledigte Menge', reason: 'Was stimmt nicht? (Pflichtfeld)',
    send: 'Einwand senden', cancel: 'Abbrechen', confirmed: 'Von dir bestätigt', disputed: 'Einwand erhoben, die Firma prüft', closed: 'Von der Firma abgeschlossen',
    needReason: 'Bitte schreib, was nicht stimmt.', saveFailed: 'Das Speichern hat nicht geklappt. Bitte noch einmal versuchen.', container: 'Container', hint: 'Bestätigen heißt: der Eintrag stimmt. Stimmt er nicht, Einwand mit Grund senden – die Firma prüft das.',
  },
  en: {
    waiting: 'To confirm', done: 'Recently handled', none: 'Nothing to confirm right now.', loading: 'Loading…', loadFailed: 'The records could not be loaded. Please reload.',
    time: 'Hours', piece: 'Pieces', breakMin: '{n} min break', hours: '{n} h', confirm: 'Correct, confirm', dispute: 'Not correct, dispute',
    actualHours: 'Actual hours', actualBreak: 'Actual break (min)', actualQty: 'Actual quantity done', reason: 'What is wrong? (required)',
    send: 'Send dispute', cancel: 'Cancel', confirmed: 'Confirmed by you', disputed: 'You disputed it, the company is checking', closed: 'Closed by the company',
    needReason: 'Please write what is wrong.', saveFailed: 'It could not be saved. Please try again.', container: 'Container', hint: 'Confirm means the record is right. If it is not, send a dispute with the reason – the company checks it.',
  },
  ar: {
    waiting: 'بانتظار تأكيدك', done: 'تمت معالجتها مؤخرًا', none: 'لا توجد سجلات تحتاج إلى تأكيدك الآن.', loading: 'جارٍ التحميل…', loadFailed: 'تعذر تحميل السجلات. أعد تحميل الصفحة.',
    time: 'ساعات العمل', piece: 'بالقطعة', breakMin: 'استراحة {n} دقيقة', hours: '{n} ساعة', confirm: 'صحيح، تأكيد', dispute: 'غير صحيح، اعتراض',
    actualHours: 'ساعات العمل الفعلية', actualBreak: 'الاستراحة الفعلية (دقيقة)', actualQty: 'الكمية المنجزة فعليًا', reason: 'ما الخطأ؟ (إلزامي)',
    send: 'إرسال الاعتراض', cancel: 'إلغاء', confirmed: 'أكدته أنت', disputed: 'اعترضت عليه، والشركة تراجعه', closed: 'أغلقته الشركة',
    needReason: 'يرجى كتابة ما هو الخطأ.', saveFailed: 'تعذر الحفظ. حاول مرة أخرى.', container: 'الحاوية', hint: 'التأكيد يعني أن السجل صحيح. إذا لم يكن صحيحًا فأرسل اعتراضًا مع السبب، وستراجعه الشركة.',
  },
};
export const textFor = lang => (Object.hasOwn(TEXT, lang) ? TEXT[lang] : TEXT.en);
export const fill = (s, n) => s.replace('{n}', n);
export const DAYS_BACK = 62;

/** What the worker confirms for a record: the numbers as reported (an unchanged confirmation), or theirs in a dispute. */
export function reported(item) {
  const s = item.source_snapshot || {};
  return item.kind === 'time'
    ? { actual_hours: Number(s.reported_hours ?? s.hours ?? 0), break_minutes: Number(s.break_minutes ?? 0) }
    : { completed_qty: Number(s.reported_qty ?? s.qty ?? 0) };
}

export function waitsForWorker(item) {
  return item.status !== 'closed' && item.worker_status === 'pending';
}
