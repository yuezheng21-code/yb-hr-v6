// Pure helpers of the worker's 打卡更正 panel (no React): what the form may send, what a row allows, how a failure reads.
// The server decides everything that matters (scope, window, timeline); this only keeps obvious mistakes from being sent
// and tells the worker, in the page's language, what happened.
export const WINDOW_DAYS = 7;
export const PAGE = 50;
export const REASON_MIN = 5;
export const REASON_MAX = 500;
const ROOT = '/api/v1/clock/corrections';

const pad = n => String(n).padStart(2, '0');
export const isRealDate = iso => {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(String(iso))) return false;
  const [y, m, d] = iso.split('-').map(Number);
  const date = new Date(Date.UTC(y, m - 1, d));
  return date.getUTCFullYear() === y && date.getUTCMonth() === m - 1 && date.getUTCDate() === d;
};
export const addDays = (iso, n) => {
  const [y, m, d] = iso.split('-').map(Number);
  const date = new Date(Date.UTC(y, m - 1, d + n));
  return `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())}`;
};
/** The first day a correction may still name: today and the 7 days before. */
export const earliestDate = today => addDays(today, -WINDOW_DAYS);
/** The reason is counted in characters (code points), as the server counts it — an emoji is one. */
export const reasonLength = value => [...String(value ?? '').trim()].length;
export const reasonOk = value => reasonLength(value) >= REASON_MIN && reasonLength(value) <= REASON_MAX;

/** The repeated hour of the October clock change lies on the last Sunday of October (Europe/Berlin). */
export const lastSundayOfOctober = year => {
  const date = new Date(Date.UTC(year, 9, 31));
  while (date.getUTCDay() !== 0) date.setUTCDate(date.getUTCDate() - 1);
  return `${year}-10-${pad(date.getUTCDate())}`;
};
/** Does the time the worker names fall on a day with a repeated hour (the work date, or the day after it for a night shift)? */
export const mayNeedFold = (workDate, dayOffset) => {
  if (!isRealDate(workDate)) return false;
  const day = Number(dayOffset) === 1 ? addDays(workDate, 1) : workDate;
  return day === lastSundayOfOctober(Number(day.slice(0, 4)));
};

/** The request body for the worker endpoint, or throws Error(key) with the key of the text to show. */
export function correctionRequest(form, today) {
  if (!['add', 'void'].includes(form.kind)) throw new Error('timeInvalid');
  if (!reasonOk(form.reason)) throw new Error('reasonInvalid');
  let { clock_type, clock_time, warehouse_code, day_offset } = form;
  const work_date = form.work_date;
  if (!isRealDate(work_date) || work_date > today || work_date < earliestDate(today)) throw new Error(isRealDate(work_date) ? 'dateRange' : 'timeInvalid');
  let event_id;
  if (form.kind === 'void') {
    const punch = form.punch;
    if (!punch || !Number.isSafeInteger(punch.id) || punch.id < 1 || punch.voided) throw new Error('eventInvalid');
    if (punch.work_date && punch.work_date !== work_date) throw new Error('eventInvalid');   // a punch of another day (the list was still loading)
    // a void repeats the punch exactly as it stands; the server compares every field
    ({ clock_type, warehouse_code } = punch);
    clock_time = punch.clock_time;
    day_offset = punch.day_offset;
    event_id = punch.id;
  }
  if (!['in', 'out'].includes(clock_type) || !/^([01]\d|2[0-3]):[0-5]\d$/.test(String(clock_time))) throw new Error('timeInvalid');
  warehouse_code = String(warehouse_code ?? '').trim().toUpperCase();
  if (!warehouse_code || warehouse_code.length > 10) throw new Error('siteInvalid');
  day_offset = Number(day_offset);
  if (![0, 1].includes(day_offset)) throw new Error('timeInvalid');
  const body = { kind: form.kind, clock_type, work_date, clock_time, warehouse_code, reason: form.reason.trim(), day_offset };
  if (event_id !== undefined) body.event_id = event_id;
  if (form.kind === 'add' && mayNeedFold(work_date, day_offset) && ['0', '1'].includes(String(form.time_fold))) body.time_fold = Number(form.time_fold);
  return body;
}

// ── rows ──
/** Shown status: a request the worker took back, or the system closed when its 7 days ran out (F-24; 「moot」: a lead had made the
 *  same correction directly, so nothing was handed over), is stored as rejected, but reads 「withdrawn」 / 「expired」 / 「moot」. */
export const rowStatus = row => (row.withdrawn ? 'withdrawn' : row.expired ? 'expired' : row.moot ? 'moot' : row.status);
export const needsAnswer = row => row.status === 'applied' && row.worker_status === 'pending';
export const canWithdraw = row => row.status === 'pending_approval' && row.source === 'worker';
export const rowLabelKey = row => `${row.kind}_${row.clock_type}`;
/** Which of the two 2-a.m. hours of the October clock change a correction names (time_fold 0 / 1), as a text to append to the row's
 *  line; nothing when none was named. */
export const foldMark = (row, text) => (row.time_fold === 0 ? ` · ${text.foldFirst}` : row.time_fold === 1 ? ` · ${text.foldSecond}` : '');
export const openCount = rows => rows.filter(row => needsAnswer(row) || row.status === 'pending_approval').length;
/** Ask for one row more than a page: a full page followed by nothing must not offer 「next」. */
export const pageUrl = skip => `${ROOT}?skip=${skip}&limit=${PAGE + 1}`;
export const pageOf = result => {
  const list = Array.isArray(result) ? result : [];   // a 401 answers nothing: never store undefined as rows
  return { rows: list.slice(0, PAGE), more: list.length > PAGE };
};
export const punchesUrl = workDate => `${ROOT}/punches?work_date=${encodeURIComponent(workDate)}`;
export const usablePunches = result => (Array.isArray(result?.punches) ? result.punches : []);

/** Smooth scrolling unless the person asked their device for less motion. */
export const scrollBehavior = () => (globalThis.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches ? 'auto' : 'smooth');

/** The warehouse code field follows the day: filled with the one site the person was at, and changed along with the day as long as
 *  the worker has not typed one. current: what is in the field; auto: what this function put there last (null: nothing yet). */
export function siteSuggestion({ current, auto, codes }) {
  const only = codes.length === 1 ? codes[0] : '';
  const typed = current !== '' && current !== auto;
  return typed ? { value: current, auto } : { value: only, auto: only || null };
}

// ── failures ──
const CJK = /[㐀-鿿]/;
/** The server's refusal as the page's language reads it, or null when there is nothing the reader can read (then the panel's own
 *  generic text is shown). api() puts error.message through the catalogue for the page language at the time of the failure; the
 *  original (Chinese) text is error.sourceMessage, so a later change of language can translate it again. own: the page language has
 *  its own panel texts; the others (tr, pl, hu, vi) read English. translate(source, lang): services/uiText. */
export function refusalText(error, { lang, own, translate }) {
  const source = typeof error?.sourceMessage === 'string' ? error.sourceMessage : String(error?.message ?? '');
  if (lang === 'zh') return source;
  const shown = translate(source, own ? lang : 'en');
  return CJK.test(shown) ? null : shown;
}
const NETWORK_TEXTS = new Set(['Failed to fetch', 'Network error', 'Load failed', 'NetworkError when attempting to fetch resource.']);
/** Which of the panel's own texts says what went wrong, or null when the server's refusal itself is to be shown (already in
 *  the page's language: services/api.js runs it through the catalogue). */
export function failureKey(error) {
  if (error && typeof error.message === 'string' && Object.hasOwn(KNOWN, error.message)) return error.message;
  if (!error || error.status === undefined || NETWORK_TEXTS.has(error.message)) return 'network';
  if (error.status >= 500) return 'server';
  if (error.status === 422) return 'invalid';
  return null;
}
const KNOWN = Object.fromEntries(['reasonInvalid', 'timeInvalid', 'dateRange', 'siteInvalid', 'eventInvalid', 'stateInvalid', 'personInvalid', 'unknown'].map(k => [k, 1]));

// ── sending ──
const checked = async promise => {
  const result = await promise;
  if (!result || !Number.isSafeInteger(result.id) || result.id < 1) throw new Error('unknown');   // an empty answer is no success
  return result;
};
/** One action of the panel. api: services/api.js; throws Error(key) for what is wrong before sending. */
export async function sendCorrection(api, token, action, { form, row, reason, today } = {}) {
  if (action === 'request') return checked(api(`${ROOT}/request`, { method: 'POST', token, body: correctionRequest(form, today) }));
  if (!row || !Number.isSafeInteger(row.id) || row.id < 1) throw new Error('stateInvalid');
  if (action === 'confirm' && needsAnswer(row)) return checked(api(`${ROOT}/${row.id}/confirm`, { method: 'POST', token }));
  if (action === 'object' && needsAnswer(row)) {
    if (!reasonOk(reason)) throw new Error('reasonInvalid');
    return checked(api(`${ROOT}/${row.id}/object`, { method: 'POST', token, body: { reason: String(reason).trim() } }));
  }
  if (action === 'withdraw' && canWithdraw(row)) return checked(api(`${ROOT}/${row.id}/withdraw`, { method: 'POST', token }));
  throw new Error('stateInvalid');
}

// ── the desk of the people who decide (site leads, HR): approve / reject a request, or correct directly ──
/** Who may open the desk — the roles the server lets decide a correction (routers/clock.py ROLL_CALL_ROLES; a test keeps them equal). */
export const DESK_ROLES = ['admin', 'hr', 'mgr', 'wh', 'warehouse_manager', 'team_leader', 'operations_director', 'regional_manager'];
export const mayUseDesk = user => Boolean(user) && DESK_ROLES.includes(user.role);
export const pendingUrl = skip => `${ROOT}?status=pending_approval&skip=${skip}&limit=${PAGE + 1}`;
export const dayPunchesUrl = (workDate, employeeId) => `${punchesUrl(workDate)}&employee_id=${encodeURIComponent(employeeId)}`;
/** The people a lead may pick: asked of the correction's own route (its reach — secondary warehouses, placements, the last working days of
 *  someone who left — not the employee list's, which is narrower). */
export const SEARCH_MAX = 60;   // the route's limit on the text
// a cut through a pair of surrogates (an emoji at the end) or a stray half of one would make encodeURIComponent throw: such halves are dropped
const wellFormed = text => text.replace(/([\uD800-\uDBFF][\uDC00-\uDFFF])|[\uD800-\uDFFF]/g, (_, pair) => pair || '');
export const employeeSearchUrl = q => `${ROOT}/people?limit=8&q=${encodeURIComponent(wellFormed(String(q).trim().slice(0, SEARCH_MAX)))}`;
export const personOf = row => ({ id: row.employee_id, name: row.emp_name || `#${row.employee_id}`, emp_no: row.emp_no || '' });
/** A row about the caller's own punch (the server says so): the caller cannot decide it, a colleague has to. */
export const isOwn = row => row?.own === true;
/** The people the corrections in view are about, once each — a quick pick for the direct form (never the caller: nobody corrects their own punches). */
export const recentPeople = rows => [...new Map(rows.filter(row => !isOwn(row)).map(row => [row.employee_id, personOf(row)])).values()];
/** How many of the caller's own requests lay on the pages before `skip` — `pages` is {skip of a page read: its own rows}; a page not read
 *  counts none. The rows before the page on screen are not all decidable: the badge leaves the caller's own out on every page. */
export const ownBefore = (pages, skip) => Object.entries(pages || {}).reduce((sum, [at, n]) => (Number(at) < skip ? sum + n : sum), 0);
/** The count on the 「to approve」 tab: the requests waiting that this person can decide (their own are not theirs to decide). It is the
 *  rows before the page on screen (minus the own ones among them, list.ownBefore) plus the rows on it, and `more` when another page
 *  follows ("50+"); nothing while the list is not read. */
export const pendingBadge = list => (list.state === 'ready'
  ? { count: Math.max(0, list.skip - (list.ownBefore || 0)) + list.rows.filter(row => !isOwn(row)).length, more: Boolean(list.more) }
  : { count: 0, more: false });
/** Which tab a key moves to (the tabs follow the ARIA pattern: arrows move, Home / End jump; in a right-to-left page the arrows mirror),
 *  or null for any other key or a key with Alt / Ctrl / Meta held (those are the browser's: Alt+← is "back"). */
export function tabTarget(key, index, count, rtl, modified = false) {
  if (modified) return null;
  const step = key === 'ArrowRight' ? (rtl ? -1 : 1) : key === 'ArrowLeft' ? (rtl ? 1 : -1) : 0;
  if (step) return (index + step + count) % count;
  return key === 'Home' ? 0 : key === 'End' ? count - 1 : null;
}
/** What the day looks like after a correction (the service's day_state), as the key of the text to show. */
const DAY_STATE_KEYS = { complete: 'dayComplete', unpaired: 'dayUnpaired', running: 'dayRunning', empty: 'dayEmpty' };
export const dayStateKey = state => (Object.hasOwn(DAY_STATE_KEYS, state) ? DAY_STATE_KEYS[state] : null);

/** The body of a direct correction (POST /corrections): the request's fields, the person, and who enters it. */
export function directBody(form, today) {
  const id = Number(form.person?.id);
  if (!Number.isSafeInteger(id) || id < 1) throw new Error('personInvalid');
  return { ...correctionRequest(form, today), employee_id: id, source: 'leader' };
}
/** approve | reject | direct. api: services/api.js; throws Error(key) for what is wrong before sending. */
export async function sendDesk(api, token, action, { form, row, reason, today } = {}) {
  if (action === 'direct') return checked(api(ROOT, { method: 'POST', token, body: directBody(form, today) }));
  if (!row || !Number.isSafeInteger(row.id) || row.id < 1 || row.status !== 'pending_approval') throw new Error('stateInvalid');
  if (action === 'approve') return checked(api(`${ROOT}/${row.id}/approve`, { method: 'POST', token }));
  if (action === 'reject') {
    if (!reasonOk(reason)) throw new Error('reasonInvalid');
    return checked(api(`${ROOT}/${row.id}/reject`, { method: 'POST', token, body: { reason: String(reason).trim() } }));
  }
  throw new Error('stateInvalid');
}
