// Texts of the correction desk (pages/ClockCorrectionDesk.jsx), on top of the worker panel's shared texts (clockCorrectionText.js).
// zh / de / en / ar are complete; the other languages read English.
import { textFor as workerText } from './clockCorrectionText.js';

const zh = {
  title: '打卡更正', lead: '工人提交的更正申请在这里批准或驳回；发现漏打卡、打错卡时，也可以直接替工人更正。批准或更正后工人会收到通知，48 小时内可以确认或提出异议。这一天的工时如果已经提交或批准，这里改不了：请走「工时更正案件」；已锁定期间的工时不会被修改，只能在下一个财务周期针对那一条另做修正。',
  tabPending: '待审批', tabDirect: '直接更正', tabHistory: '记录',
  pendingEmpty: '没有待审批的申请。', filedAt: '提交于', showDay: '看这一天的打卡', hideDay: '收起', dayPunches: '这一天的打卡', thisOne: '这张',
  approve: '批准', reject: '驳回', rejectConfirm: '确认驳回', cancel: '取消',
  approvedDone: '已批准，更正已生效。', rejectedDone: '已驳回，已通知申请人。', directDone: '已更正，已通知本人。',
  dayComplete: '这一天的打卡现在成对了。', dayUnpaired: '注意：这一天的有效打卡还不成对（缺上班卡或下班卡），补齐之前没配上对的部分不生成工时。', dayRunning: '这一班还没有结束。', dayEmpty: '这一天现在没有有效打卡。',
  person: '员工', personSearch: '输入姓名或工号', personNone: '没有找到这个人。', personRecent: '最近有更正的人', personChange: '换一个人', searchFailed: '搜索没有成功，请稍后再试。',
  directSubmit: '直接更正', forPerson: '给', personInvalid: '请先选择员工。',
  objection: '工人的异议', ws_pending: '等工人确认', ws_confirmed: '工人已确认', ws_objected: '工人提出异议', ws_deemed: '已视为确认',
  noAccess: '这个页面给现场负责人和人事使用。工人请在「打卡」页的「打卡更正」里申请更正。',
  punchesFailed: '这一天的打卡没有读出来，请稍后再试。',
};
const de = {
  title: 'Stempelzeiten korrigieren', lead: 'Hier genehmigen oder lehnen Sie Korrekturanträge der Beschäftigten ab; fehlende oder falsche Stempelzeiten können Sie auch direkt für die Person korrigieren. Die Person wird benachrichtigt und kann innerhalb von 48 Stunden bestätigen oder Einwand erheben. Sind die Stunden eines Tages schon eingereicht oder genehmigt, geht das hier nicht: bitte „Fälle zur Zeitkorrektur“ nutzen. Gesperrte Zeiten werden nicht verändert; sie können nur in der nächsten Abrechnungsperiode gesondert ausgeglichen werden.',
  tabPending: 'Zu genehmigen', tabDirect: 'Direkt korrigieren', tabHistory: 'Verlauf',
  pendingEmpty: 'Keine Anträge zu genehmigen.', filedAt: 'Gestellt am', showDay: 'Stempel dieses Tages ansehen', hideDay: 'Einklappen', dayPunches: 'Stempel dieses Tages', thisOne: 'dieser',
  approve: 'Genehmigen', reject: 'Ablehnen', rejectConfirm: 'Ablehnung bestätigen', cancel: 'Abbrechen',
  approvedDone: 'Genehmigt, die Korrektur ist wirksam.', rejectedDone: 'Abgelehnt, die antragstellende Person wurde benachrichtigt.', directDone: 'Korrigiert, die Person wurde benachrichtigt.',
  dayComplete: 'Die Stempel dieses Tages sind jetzt vollständig.', dayUnpaired: 'Achtung: Die gültigen Stempel dieses Tages bilden noch keine Paare (Arbeitsbeginn oder -ende fehlt); der nicht zugeordnete Teil ergibt erst nach dem Ergänzen Stunden.', dayRunning: 'Die Schicht läuft noch.', dayEmpty: 'An diesem Tag gibt es jetzt keinen gültigen Stempel.',
  person: 'Person', personSearch: 'Name oder Personalnummer eingeben', personNone: 'Niemand gefunden.', personRecent: 'Zuletzt mit Korrekturen', personChange: 'Andere Person', searchFailed: 'Die Suche hat nicht geklappt. Bitte später erneut versuchen.',
  directSubmit: 'Direkt korrigieren', forPerson: 'Für', personInvalid: 'Bitte zuerst eine Person wählen.',
  objection: 'Einwand der Person', ws_pending: 'Wartet auf Bestätigung der Person', ws_confirmed: 'Von der Person bestätigt', ws_objected: 'Die Person hat Einwand erhoben', ws_deemed: 'Als bestätigt behandelt',
  noAccess: 'Diese Seite ist für Standortleitung und Personalabteilung. Beschäftigte beantragen eine Korrektur auf der Seite „Stempeln“ unter „Stempelzeit korrigieren“.',
  punchesFailed: 'Die Stempelzeiten dieses Tages konnten nicht geladen werden. Bitte später erneut versuchen.',
};
const en = {
  title: 'Clock corrections', lead: 'Approve or reject the correction requests of workers here; if a punch was forgotten or is wrong you can also correct it directly for the person. The person is notified and can confirm or object within 48 hours. If the hours of a day are already submitted or approved this is not possible here: please use “Time correction cases”. Locked hours are never changed; they can only be adjusted separately in the next financial period.',
  tabPending: 'To approve', tabDirect: 'Correct directly', tabHistory: 'History',
  pendingEmpty: 'No requests to approve.', filedAt: 'Filed', showDay: 'See the punches of that day', hideDay: 'Collapse', dayPunches: 'Punches of that day', thisOne: 'this one',
  approve: 'Approve', reject: 'Reject', rejectConfirm: 'Confirm rejection', cancel: 'Cancel',
  approvedDone: 'Approved; the correction is in effect.', rejectedDone: 'Rejected; the requester was notified.', directDone: 'Corrected; the person was notified.',
  dayComplete: 'The punches of that day now pair up.', dayUnpaired: 'Note: the valid punches of that day do not pair up yet (a clock-in or clock-out is missing); the unpaired part gives no hours until it is completed.', dayRunning: 'The shift is still running.', dayEmpty: 'There is no valid punch on that day now.',
  person: 'Person', personSearch: 'Enter a name or employee number', personNone: 'Nobody found.', personRecent: 'Recently corrected', personChange: 'Another person', searchFailed: 'The search failed. Please try again later.',
  directSubmit: 'Correct directly', forPerson: 'For', personInvalid: 'Please choose a person first.',
  objection: 'Objection of the person', ws_pending: 'Awaiting the person’s confirmation', ws_confirmed: 'Confirmed by the person', ws_objected: 'The person objected', ws_deemed: 'Deemed confirmed',
  noAccess: 'This page is for site leads and HR. Workers request a correction on the “Clock” page under “Clock corrections”.',
  punchesFailed: 'The punches of that day could not be loaded. Please try again later.',
};
const ar = {
  title: 'تصحيح تسجيلات الحضور', lead: 'وافق هنا على طلبات التصحيح المقدمة من العمال أو ارفضها؛ وإذا نُسي تسجيل أو كان خاطئاً فيمكنك تصحيحه مباشرة للشخص. يُبلَّغ الشخص ويمكنه التأكيد أو الاعتراض خلال 48 ساعة. إذا كانت ساعات اليوم قد قُدِّمت أو اعتُمدت فلا يمكن ذلك هنا: استخدم «طلبات تصحيح أوقات العمل». الساعات المقفلة لا تُعدَّل، ويمكن تسويتها بشكل منفصل في الفترة المالية التالية فقط.',
  tabPending: 'بانتظار الموافقة', tabDirect: 'تصحيح مباشر', tabHistory: 'السجل',
  pendingEmpty: 'لا توجد طلبات بانتظار الموافقة.', filedAt: 'قُدِّم في', showDay: 'عرض تسجيلات ذلك اليوم', hideDay: 'طي', dayPunches: 'تسجيلات ذلك اليوم', thisOne: 'هذا',
  approve: 'موافقة', reject: 'رفض', rejectConfirm: 'تأكيد الرفض', cancel: 'إلغاء',
  approvedDone: 'تمت الموافقة وأصبح التصحيح ساريًا.', rejectedDone: 'تم الرفض وأُبلغ مقدّم الطلب.', directDone: 'تم التصحيح وأُبلغ الشخص.',
  dayComplete: 'أصبحت تسجيلات ذلك اليوم متكاملة الآن.', dayUnpaired: 'تنبيه: التسجيلات السارية لذلك اليوم لا تشكّل أزواجاً بعد (ينقص تسجيل بدء أو نهاية)؛ ولن يُحتسب الجزء غير المقترن بساعات إلا بعد استكماله.', dayRunning: 'الوردية ما زالت جارية.', dayEmpty: 'لا يوجد الآن أي تسجيل ساري في ذلك اليوم.',
  person: 'الشخص', personSearch: 'أدخل الاسم أو رقم الموظف', personNone: 'لم يُعثر على أحد.', personRecent: 'صُحّحت له مؤخراً', personChange: 'شخص آخر', searchFailed: 'فشل البحث. حاول لاحقاً.',
  directSubmit: 'تصحيح مباشر', forPerson: 'لـ', personInvalid: 'اختر شخصاً أولاً.',
  objection: 'اعتراض الشخص', ws_pending: 'بانتظار تأكيد الشخص', ws_confirmed: 'أكّده الشخص', ws_objected: 'اعترض الشخص', ws_deemed: 'اعتُبر مؤكداً',
  noAccess: 'هذه الصفحة لمسؤولي المواقع والموارد البشرية. يطلب العمال التصحيح من صفحة «تسجيل الحضور» ضمن «تصحيح تسجيل الحضور».',
  punchesFailed: 'تعذر تحميل تسجيلات ذلك اليوم. حاول لاحقاً.',
};
const DESK = { zh, de, en, ar };
/** All texts of the desk in a language: the worker panel's shared ones plus the desk's own. */
export const deskText = lang => ({ ...workerText(lang), ...(Object.hasOwn(DESK, lang) ? DESK[lang] : DESK.en) });
export { DESK };
