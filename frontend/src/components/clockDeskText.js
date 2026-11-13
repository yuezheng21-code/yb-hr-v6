// Texts of the correction desk (pages/ClockCorrectionDesk.jsx), on top of the worker panel's shared texts (clockCorrectionText.js).
// zh / de / en / ar are complete; the other languages read English.
import { textFor as workerText } from './clockCorrectionText.js';

const zh = {
  title: '打卡更正', lead: '工人提交的更正申请在这里批准或驳回，批准后立即生效，工人会收到消息。发现漏打卡、打错卡时，也可以直接替工人更正，这时工人有 48 小时可以确认或提出异议。这一天的工时如果已经提交或批准，这里改不了：由驻仓经理或运营在「工时更正案件」里更正，请联系他们；已锁定期间的工时不会被修改，只能在下一个财务周期针对那一条另做修正。',
  tabPending: '待审批', tabDirect: '直接更正', tabHistory: '记录',
  pendingEmpty: '没有待审批的申请。', noPunchesDay: '这一天没有打卡。', ownRequest: '这是你自己的申请，要由其他同事来审批。', filedAt: '提交于', showDay: '看这一天的打卡', hideDay: '收起', dayPunches: '这一天的打卡', thisOne: '这张',
  approve: '批准', reject: '驳回', rejectConfirm: '确认驳回', cancel: '取消',
  approvedDone: '已批准，更正已生效。', rejectedDone: '已驳回，已通知申请人。', rejectedDoneNoLogin: '已驳回。申请人没有可用的登录账号，通知发给了 HR。', directDone: '已更正，已通知本人。', directDoneNoLogin: '已更正。这个人没有可用的登录账号，通知发给了 HR，本人无法确认或提出异议。',
  dayComplete: '这一天的打卡现在成对了。', dayUnpaired: '注意：这一天的有效打卡还不成对（缺上班卡或下班卡），补齐之前没配上对的部分不生成工时。', dayRunning: '这一班还没有结束。', dayEmpty: '这一天现在没有有效打卡。',
  person: '员工', personSearch: '输入姓名或工号', personNone: '没有找到这个人。', personRecent: '最近有更正的人', personLeft: '已离职', personChange: '换一个人', searchFailed: '搜索没有成功，请稍后再试。',
  directSubmit: '直接更正', forPerson: '给', personInvalid: '请先选择员工。',
  expiredWhere: '超过 7 天审批期限，已自动关闭，已转为运营更正案件，由驻仓经理在「工时更正案件」里处理。',
  expiredWhereOther: '超过 7 天审批期限，已自动关闭；这个人当天在其他现场已有未结的运营案件，申请已并入那个案件，本现场看不到它，由有跨现场权限的负责人处理。',
  expiredWhereNoManager: '超过 7 天审批期限，已自动关闭，已转为运营更正案件；这个现场没有能复核它的驻仓经理，由运营负责人在「工时更正案件」里处理。',
  expiredWhereOtherNobody: '超过 7 天审批期限，已自动关闭；这个人当天在其他现场已有未结的运营案件，申请已并入那个案件，本现场看不到它；目前没有人能复核那个案件，已请人事为那个现场指定复核人。',
  expiredWhereNobody: '超过 7 天审批期限，已自动关闭，已转为运营更正案件；目前没有人能复核它（需要有权看这个现场、又不是案件创建人、申请人或当事人本人的驻仓经理及以上），已请人事指定复核人。',
  expiredTold: '工人、HR 和现场负责人已收到消息。',
  expiredToldNoManager: '工人、HR 和运营负责人已收到消息。',
  expiredToldNoManagerNoLogin: 'HR 和运营负责人已收到消息。当时工人没有可用的登录账号，没有收到通知，请 HR 联系本人。',
  expiredToldNobody: '工人和 HR 已收到消息。',
  expiredToldNobodyNoLogin: 'HR 已收到消息。当时工人没有可用的登录账号，没有收到通知，请 HR 联系本人。',
  expiredToldNoLogin: 'HR 和现场负责人已收到消息。当时工人没有可用的登录账号，没有收到通知，请 HR 联系本人。',
  mootLead: '超过 7 天审批期限，但这一天已经被直接更正，申请不再需要，已自动关闭，没有转案件。',
  objection: '工人的异议', ws_pending: '等工人确认', ws_confirmed: '工人已确认', ws_objected: '工人提出异议', ws_deemed: '已视为确认', ws_nologin: '本人没有可用的登录账号，由 HR 核对',
  noAccess: '这个页面给现场负责人和人事使用。工人请在「打卡」页的「打卡更正」里申请更正。',
  // the desk has no 「Refresh」 button of its own: after an answer that did not come, the 「History」 tab shows what was saved
  network: '连不上服务器，不知道这次操作有没有保存。请先到「记录」页核对，再决定要不要重做。', unknown: '操作没有确认成功。请先到「记录」页核对，再决定要不要重试。',
  stateInvalid: '这条记录现在不能这样操作，请看列表里的最新情况。', refused: '服务器拒绝了这个操作。请看列表里的最新情况，再决定要不要重试。',
};
const de = {
  title: 'Stempelzeiten korrigieren', lead: 'Hier genehmigen oder lehnen Sie Korrekturanträge der Beschäftigten ab; genehmigte Korrekturen gelten sofort, die Person erhält eine Nachricht. Fehlende oder falsche Stempelzeiten können Sie auch direkt für die Person korrigieren; dann kann sie innerhalb von 48 Stunden bestätigen oder Einwand erheben. Sind die Stunden eines Tages schon eingereicht oder genehmigt, geht das hier nicht: Die Standortleitung oder der Betrieb korrigiert sie unter „Fälle zur Zeitkorrektur“; bitte wenden Sie sich an diese Stellen. Gesperrte Zeiten werden nicht verändert; sie können nur in der nächsten Abrechnungsperiode gesondert ausgeglichen werden.',
  tabPending: 'Zu genehmigen', tabDirect: 'Direkt korrigieren', tabHistory: 'Verlauf',
  pendingEmpty: 'Keine Anträge zu genehmigen.', noPunchesDay: 'An diesem Tag gibt es keine Stempel.', ownRequest: 'Das ist Ihr eigener Antrag; eine andere Person muss ihn entscheiden.', filedAt: 'Gestellt am', showDay: 'Stempel dieses Tages ansehen', hideDay: 'Einklappen', dayPunches: 'Stempel dieses Tages', thisOne: 'dieser',
  approve: 'Genehmigen', reject: 'Ablehnen', rejectConfirm: 'Ablehnung bestätigen', cancel: 'Abbrechen',
  approvedDone: 'Genehmigt, die Korrektur ist wirksam.', rejectedDone: 'Abgelehnt, die antragstellende Person wurde benachrichtigt.', rejectedDoneNoLogin: 'Abgelehnt. Die antragstellende Person hat kein aktives Login; die Nachricht ging an die Personalabteilung.', directDone: 'Korrigiert, die Person wurde benachrichtigt.', directDoneNoLogin: 'Korrigiert. Die Person hat kein aktives Login; die Nachricht ging an die Personalabteilung, die Person kann nicht bestätigen oder Einwand erheben.',
  dayComplete: 'Die Stempel dieses Tages sind jetzt vollständig.', dayUnpaired: 'Achtung: Die gültigen Stempel dieses Tages bilden noch keine Paare (Arbeitsbeginn oder -ende fehlt); der nicht zugeordnete Teil ergibt erst nach dem Ergänzen Stunden.', dayRunning: 'Die Schicht läuft noch.', dayEmpty: 'An diesem Tag gibt es jetzt keinen gültigen Stempel.',
  person: 'Person', personSearch: 'Name oder Personalnummer eingeben', personNone: 'Niemand gefunden.', personRecent: 'Zuletzt mit Korrekturen', personLeft: 'ausgeschieden', personChange: 'Andere Person', searchFailed: 'Die Suche hat nicht geklappt. Bitte später erneut versuchen.',
  directSubmit: 'Direkt korrigieren', forPerson: 'Für', personInvalid: 'Bitte zuerst eine Person wählen.',
  expiredWhere: 'Die Frist von 7 Tagen war abgelaufen: automatisch geschlossen und als Betriebsfall übergeben; die Standortleitung bearbeitet ihn unter „Fälle zur Zeitkorrektur“.',
  expiredWhereOther: 'Die Frist von 7 Tagen war abgelaufen: automatisch geschlossen. Die Person hatte an diesem Tag schon einen offenen Betriebsfall an einem anderen Standort; der Antrag wurde diesem Fall zugeordnet. Dieser Standort sieht ihn nicht; eine Leitung mit standortübergreifenden Rechten bearbeitet ihn.',
  expiredWhereNoManager: 'Die Frist von 7 Tagen war abgelaufen: automatisch geschlossen und als Betriebsfall übergeben. Dieser Standort hat keine Standortleitung, die ihn prüfen kann; die Betriebsleitung bearbeitet ihn unter „Fälle zur Zeitkorrektur“.',
  expiredWhereOtherNobody: 'Die Frist von 7 Tagen war abgelaufen: automatisch geschlossen. Die Person hatte an diesem Tag schon einen offenen Betriebsfall an einem anderen Standort; der Antrag wurde diesem Fall zugeordnet. Dieser Standort sieht ihn nicht. Zurzeit kann niemand diesen Fall prüfen; die Personalabteilung wurde gebeten, für jenen Standort eine prüfende Person zu bestimmen.',
  expiredWhereNobody: 'Die Frist von 7 Tagen war abgelaufen: automatisch geschlossen und als Betriebsfall übergeben. Zurzeit kann ihn niemand prüfen (nötig ist eine Standortleitung oder höher mit Zugriff auf diesen Standort, die weder den Fall angelegt hat noch die antragstellende oder betroffene Person ist); die Personalabteilung wurde gebeten, eine prüfende Person zu bestimmen.',
  expiredTold: 'Beschäftigte, Personalabteilung und Standortleitung wurden benachrichtigt.',
  expiredToldNoManager: 'Beschäftigte, Personalabteilung und Betriebsleitung wurden benachrichtigt.',
  expiredToldNoManagerNoLogin: 'Personalabteilung und Betriebsleitung wurden benachrichtigt. Die Person hatte damals kein nutzbares Konto und wurde nicht benachrichtigt: Die Personalabteilung nimmt Kontakt auf.',
  expiredToldNobody: 'Beschäftigte und Personalabteilung wurden benachrichtigt.',
  expiredToldNobodyNoLogin: 'Die Personalabteilung wurde benachrichtigt. Die Person hatte damals kein nutzbares Konto und wurde nicht benachrichtigt: Die Personalabteilung nimmt Kontakt auf.',
  expiredToldNoLogin: 'Personalabteilung und Standortleitung wurden benachrichtigt. Die Person hatte damals kein nutzbares Konto und wurde nicht benachrichtigt: Die Personalabteilung nimmt Kontakt auf.',
  mootLead: 'Die Frist von 7 Tagen war abgelaufen, der Tag war aber schon direkt korrigiert: Der Antrag wird nicht mehr gebraucht, wurde automatisch geschlossen und nicht als Fall übergeben.',
  objection: 'Einwand der Person', ws_pending: 'Wartet auf Bestätigung der Person', ws_confirmed: 'Von der Person bestätigt', ws_objected: 'Die Person hat Einwand erhoben', ws_deemed: 'Als bestätigt behandelt', ws_nologin: 'Kein aktives Login; wird von der Personalabteilung geprüft',
  noAccess: 'Diese Seite ist für Standortleitung und Personalabteilung. Beschäftigte beantragen eine Korrektur auf der Seite „Stempeluhr“ unter „Stempelzeit korrigieren“.',
  network: 'Keine Verbindung zum Server; es ist unklar, ob die Aktion gespeichert wurde. Bitte zuerst unter „Verlauf“ nachsehen, bevor Sie sie erneut ausführen.', unknown: 'Der Erfolg ist nicht bestätigt. Bitte zuerst unter „Verlauf“ nachsehen, bevor Sie es erneut versuchen.',
  stateInvalid: 'Das ist für diesen Eintrag gerade nicht möglich. Die Liste zeigt den aktuellen Stand.', refused: 'Der Server hat diese Aktion abgelehnt. Die Liste zeigt den aktuellen Stand; bitte prüfen und erneut versuchen.',
};
const en = {
  title: 'Clock corrections', lead: 'Approve or reject the correction requests of workers here; an approved correction takes effect at once and the worker gets a message. If a punch was forgotten or is wrong you can also correct it directly for the person; then they have 48 hours to confirm or object. If the hours of a day are already submitted or approved this is not possible here: the site manager or operations corrects them in “Time correction cases”; please contact them. Locked hours are never changed; they can only be adjusted separately in the next financial period.',
  tabPending: 'To approve', tabDirect: 'Correct directly', tabHistory: 'History',
  pendingEmpty: 'No requests to approve.', noPunchesDay: 'There are no punches on that day.', ownRequest: 'This is your own request; someone else has to decide it.', filedAt: 'Filed', showDay: 'See the punches of that day', hideDay: 'Collapse', dayPunches: 'Punches of that day', thisOne: 'this one',
  approve: 'Approve', reject: 'Reject', rejectConfirm: 'Confirm rejection', cancel: 'Cancel',
  approvedDone: 'Approved; the correction is in effect.', rejectedDone: 'Rejected; the requester was notified.', rejectedDoneNoLogin: 'Rejected. The requester has no active login, so HR was notified instead.', directDone: 'Corrected; the person was notified.', directDoneNoLogin: 'Corrected. This person has no active login, so HR was notified instead; they cannot confirm or object.',
  dayComplete: 'The punches of that day now pair up.', dayUnpaired: 'Note: the valid punches of that day do not pair up yet (a clock-in or clock-out is missing); the unpaired part gives no hours until it is completed.', dayRunning: 'The shift is still running.', dayEmpty: 'There is no valid punch on that day now.',
  person: 'Person', personSearch: 'Enter a name or employee number', personNone: 'Nobody found.', personRecent: 'Recently corrected', personLeft: 'left', personChange: 'Another person', searchFailed: 'The search failed. Please try again later.',
  directSubmit: 'Correct directly', forPerson: 'For', personInvalid: 'Please choose a person first.',
  expiredWhere: 'The 7-day approval period ran out: closed automatically and handed over as an operations case, which the site manager handles in “Time correction cases”.',
  expiredWhereOther: 'The 7-day approval period ran out: closed automatically. This person already had an open operations case at another site that day, so the request was merged into it; this site cannot see it, and a lead with cross-site rights handles it.',
  expiredWhereNoManager: 'The 7-day approval period ran out: closed automatically and handed over as an operations case. This site has no site manager who can review it, so operations leadership handles it in “Time correction cases”.',
  expiredWhereOtherNobody: 'The 7-day approval period ran out: closed automatically. This person already had an open operations case at another site that day, so the request was merged into it; this site cannot see it. Nobody can review that case at the moment; HR was asked to appoint a reviewer at that site.',
  expiredWhereNobody: 'The 7-day approval period ran out: closed automatically and handed over as an operations case. Nobody can review it at the moment (it needs a site manager or above with access to this site who did not open the case and is neither the requester nor the person concerned); HR was asked to appoint a reviewer.',
  expiredTold: 'The worker, HR and the site leads were notified.',
  expiredToldNoManager: 'The worker, HR and operations leadership were notified.',
  expiredToldNoManagerNoLogin: 'HR and operations leadership were notified. The worker had no working login at the time and was not notified: HR will get in touch.',
  expiredToldNobody: 'The worker and HR were notified.',
  expiredToldNobodyNoLogin: 'HR was notified. The worker had no working login at the time and was not notified: HR will get in touch.',
  expiredToldNoLogin: 'HR and the site leads were notified. The worker had no working login at the time and was not notified: HR will get in touch.',
  mootLead: 'The 7-day approval period ran out, but the day had already been corrected directly: the request is no longer needed, was closed automatically and was not handed over as a case.',
  objection: 'Objection of the person', ws_pending: 'Awaiting the person’s confirmation', ws_confirmed: 'Confirmed by the person', ws_objected: 'The person objected', ws_deemed: 'Deemed confirmed', ws_nologin: 'No active login; HR checks it',
  noAccess: 'This page is for site leads and HR. Workers request a correction on the “Clock In/Out” page under “Clock corrections”.',
  network: 'Cannot reach the server, so it is not known whether this was saved. Check the “History” tab before you do it again.', unknown: 'Success was not confirmed. Check the “History” tab before trying again.',
  stateInvalid: 'That is not possible for this entry right now. The list shows how it stands.', refused: 'The server refused this action. The list shows how it stands now; check it and try again.',
};
const ar = {
  title: 'تصحيح تسجيلات الحضور', lead: 'وافق هنا على طلبات التصحيح المقدمة من العمال أو ارفضها؛ يسري التصحيح المعتمد فوراً ويتلقى العامل رسالة. وإذا نُسي تسجيل أو كان خاطئاً فيمكنك تصحيحه مباشرة للشخص، وعندها تكون أمامه 48 ساعة للتأكيد أو الاعتراض. إذا كانت ساعات اليوم قد قُدِّمت أو اعتُمدت فلا يمكن ذلك هنا: يصحّحها مدير الموقع أو العمليات في «طلبات تصحيح أوقات العمل»؛ يُرجى التواصل معهم. الساعات المقفلة لا تُعدَّل، ويمكن تسويتها بشكل منفصل في الفترة المالية التالية فقط.',
  tabPending: 'بانتظار الموافقة', tabDirect: 'تصحيح مباشر', tabHistory: 'السجل',
  pendingEmpty: 'لا توجد طلبات بانتظار الموافقة.', noPunchesDay: 'لا توجد تسجيلات في ذلك اليوم.', ownRequest: 'هذا طلبك أنت؛ يجب أن يبتّ فيه شخص آخر.', filedAt: 'قُدِّم في', showDay: 'عرض تسجيلات ذلك اليوم', hideDay: 'طي', dayPunches: 'تسجيلات ذلك اليوم', thisOne: 'هذا',
  approve: 'موافقة', reject: 'رفض', rejectConfirm: 'تأكيد الرفض', cancel: 'إلغاء',
  approvedDone: 'تمت الموافقة وأصبح التصحيح ساريًا.', rejectedDone: 'تم الرفض وأُبلغ مقدّم الطلب.', rejectedDoneNoLogin: 'تم الرفض. ليس لمقدّم الطلب حساب دخول فعّال، لذلك أُرسل الإشعار إلى الموارد البشرية.', directDone: 'تم التصحيح وأُبلغ الشخص.', directDoneNoLogin: 'تم التصحيح. ليس لهذا الشخص حساب دخول فعّال، لذلك أُرسل الإشعار إلى الموارد البشرية ولا يستطيع الشخص التأكيد أو الاعتراض.',
  dayComplete: 'أصبحت تسجيلات ذلك اليوم متكاملة الآن.', dayUnpaired: 'تنبيه: التسجيلات السارية لذلك اليوم لا تشكّل أزواجاً بعد (ينقص تسجيل بدء أو نهاية)؛ ولن يُحتسب الجزء غير المقترن بساعات إلا بعد استكماله.', dayRunning: 'الوردية ما زالت جارية.', dayEmpty: 'لا يوجد الآن أي تسجيل ساري في ذلك اليوم.',
  person: 'الشخص', personSearch: 'أدخل الاسم أو رقم الموظف', personNone: 'لم يُعثر على أحد.', personRecent: 'صُحّحت له مؤخراً', personLeft: 'غادر', personChange: 'شخص آخر', searchFailed: 'فشل البحث. حاول لاحقاً.',
  directSubmit: 'تصحيح مباشر', forPerson: 'لـ', personInvalid: 'اختر شخصاً أولاً.',
  expiredWhere: 'انتهت مهلة الموافقة البالغة 7 أيام: أُغلق الطلب تلقائياً وأُحيل كحالة عمليات يعالجها مدير الموقع في «طلبات تصحيح أوقات العمل».',
  expiredWhereOther: 'انتهت مهلة الموافقة البالغة 7 أيام: أُغلق الطلب تلقائياً. كانت لدى هذا الشخص حالة عمليات مفتوحة في موقع آخر في اليوم نفسه، فضُمّ الطلب إليها؛ هذا الموقع لا يراها ويعالجها مسؤول لديه صلاحيات على عدة مواقع.',
  expiredWhereNoManager: 'انتهت مهلة الموافقة البالغة 7 أيام: أُغلق الطلب تلقائياً وأُحيل كحالة عمليات. لا يوجد في هذا الموقع مدير موقع يمكنه مراجعتها، لذلك تعالجها إدارة العمليات في «طلبات تصحيح أوقات العمل».',
  expiredWhereOtherNobody: 'انتهت مهلة الموافقة البالغة 7 أيام: أُغلق الطلب تلقائياً. كانت لدى هذا الشخص حالة عمليات مفتوحة في موقع آخر في اليوم نفسه، فضُمّ الطلب إليها؛ هذا الموقع لا يراها. لا يوجد حالياً من يستطيع مراجعة تلك الحالة؛ طُلب من الموارد البشرية تعيين مراجِع في ذلك الموقع.',
  expiredWhereNobody: 'انتهت مهلة الموافقة البالغة 7 أيام: أُغلق الطلب تلقائياً وأُحيل كحالة عمليات. لا يوجد حالياً من يستطيع مراجعتها (يلزم مدير موقع أو أعلى لديه صلاحية على هذا الموقع، ولم يفتح الحالة وليس مقدّم الطلب ولا الشخص المعني)؛ طُلب من الموارد البشرية تعيين مراجِع.',
  expiredTold: 'أُبلغ العامل والموارد البشرية ومسؤولو الموقع.',
  expiredToldNoManager: 'أُبلغ العامل والموارد البشرية وإدارة العمليات.',
  expiredToldNoManagerNoLogin: 'أُبلغ الموارد البشرية وإدارة العمليات. لم يكن لدى العامل حساب صالح في ذلك الوقت فلم يُبلَّغ؛ ستتواصل الموارد البشرية معه.',
  expiredToldNobody: 'أُبلغ العامل والموارد البشرية.',
  expiredToldNobodyNoLogin: 'أُبلغت الموارد البشرية. لم يكن لدى العامل حساب صالح في ذلك الوقت فلم يُبلَّغ؛ ستتواصل الموارد البشرية معه.',
  expiredToldNoLogin: 'أُبلغ الموارد البشرية ومسؤولو الموقع. لم يكن لدى العامل حساب صالح في ذلك الوقت فلم يُبلَّغ؛ ستتواصل الموارد البشرية معه.',
  mootLead: 'انتهت مهلة الموافقة البالغة 7 أيام، لكن اليوم كان قد صُحّح مباشرةً: لم يعد الطلب مطلوباً وأُغلق تلقائياً ولم يُحَل كحالة.',
  objection: 'اعتراض الشخص', ws_pending: 'بانتظار تأكيد الشخص', ws_confirmed: 'أكّده الشخص', ws_objected: 'اعترض الشخص', ws_deemed: 'اعتُبر مؤكداً', ws_nologin: 'بلا حساب دخول فعّال؛ تراجعه الموارد البشرية',
  noAccess: 'هذه الصفحة لمسؤولي المواقع والموارد البشرية. يطلب العمال التصحيح من صفحة «تسجيل الحضور» ضمن «تصحيح تسجيل الحضور».',
  network: 'تعذر الاتصال بالخادم ولا يُعرف هل حُفظ الإجراء. راجع تبويب «السجل» أولاً قبل أن تكرره.', unknown: 'لم يتأكد نجاح العملية. راجع تبويب «السجل» أولاً قبل أن تعيد المحاولة.',
  stateInvalid: 'لا يمكن تنفيذ هذا الإجراء على هذا العنصر الآن. تعرض القائمة الحالة الحالية.', refused: 'رفض الخادم هذا الإجراء. تعرض القائمة الحالة الحالية؛ راجعها ثم أعد المحاولة.',
};
const DESK = { zh, de, en, ar };
/** All texts of the desk in a language: the worker panel's shared ones plus the desk's own. */
export const deskText = lang => ({ ...workerText(lang), ...(Object.hasOwn(DESK, lang) ? DESK[lang] : DESK.en) });
export { DESK };

// where an expired request went (clock.correction_list: expired_into) → the desk text that says so; default: the case of its own
// site, handled by its site manager
const EXPIRED_WHERE = { other_site: 'expiredWhereOther', no_manager: 'expiredWhereNoManager', nobody: 'expiredWhereNobody',
  other_site_nobody: 'expiredWhereOtherNobody' };
/** [where, told]: the keys of the two sentences under an expired request on the desk. Who was told depends on where it went
 * (at a site with no manager who can review it the site leads were not the ones, operations leadership was) and on whether
 * the worker could be reached when it happened (worker_reached — today's has_login may have changed since). */
export const expiredKeys = row => {
  const noManager = row?.expired_into === 'no_manager', nobody = ['nobody', 'other_site_nobody'].includes(row?.expired_into);
  const where = Object.hasOwn(EXPIRED_WHERE, row?.expired_into) ? EXPIRED_WHERE[row.expired_into] : 'expiredWhere';
  const reached = row?.worker_reached !== false;
  if (nobody) return [where, reached ? 'expiredToldNobody' : 'expiredToldNobodyNoLogin'];   // HR only: nobody else could be asked
  return [where, noManager ? (reached ? 'expiredToldNoManager' : 'expiredToldNoManagerNoLogin') : (reached ? 'expiredTold' : 'expiredToldNoLogin')];
};
