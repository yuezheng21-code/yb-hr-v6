export const meta = {
  name: 'patrol',
  description: 'Patrol team: three beats walk the running local copy (site, office, access), a second agent re-checks each beat and sorts findings into fix-now / owner-decision / drop',
  whenToUse: 'After the local copy is running and scripts/patrol sweeps have been written to the patrol folder; args = { dir, repo, base }',
  phases: [
    { title: 'Walk the beat', detail: 'site / office / access, each on the running local copy' },
    { title: 'Second look', detail: 'reproduce each finding, find the cause, sort it for the lead', model: 'sonnet' },
  ],
}

const A = args || {}
const DIR = A.dir
const REPO = A.repo || '/home/user/yb-hr-v6'
const BASE = A.base || 'http://127.0.0.1:8000'
const DB = A.db || 'postgresql://hr:hr@localhost/t18'

const rules = tag => `Hard rules
- Local copy only (${BASE}). Never touch production, Railway, GitHub or any outside service. No git commit or push. Do not edit, create or delete files under ${REPO} (read only for you). Your scripts and notes go into ${DIR}/${tag}/ (create it).
- Do not restart or stop the server or the database: they are shared with the other patrol members working at the same time. If the server stops answering, wait a minute and retry; if it stays down, say so in your result and stop.
- You may create test records through the UI or API to walk a flow; start their names with "${tag}-". Do not delete or change records you did not create, do not change passwords or roles, do not deactivate existing accounts or terminate existing people, do not change system settings.
- Do not start sub-agents or workflows.`

const common = tag => `You are one member of a small patrol team for an HR and warehouse-staffing system (FastAPI backend, React frontend) used by a staffing company in Germany; its own and external staff also do warehouse services (Amazon, TEMU, loading and unloading containers, project work). The owner no longer wants to discover problems one by one: the team finds them first, a second team member re-checks each one, and a lead engineer fixes what is confirmed.

Where things are
- Code, read only: ${REPO} (backend/routers, backend/services, backend/models, backend/middleware; frontend/src/pages, frontend/src/components, frontend/src/router/index.jsx = the menu with the roles of each entry, frontend/src/App.jsx = addresses). docs/*.md (Chinese) describe intended behaviour, e.g. docs/入职材料收集.md, docs/花名册主数据与出入口.md, and the docs on 岗前准备, 到点下班与替岗, 多标签页, 部门与权限.
- Running local copy: ${BASE} (one process serves the API under /api/v1 and the built frontend). Database: ${DB} (psql is installed; SELECT freely to check what a screen should show).
- Accounts: ${DIR}/accounts.json = one username per role and one password that every local account shares. More worker accounts with the same password: testqa (German, own staff), testqab2, testqac (own staff), testqaa, testqab (supplier staff), test_worker, emp1, una, boc.
- Baseline already collected by scripts. Use it, do not redo it:
  - ${DIR}/sweep-zh.json: every role opened every page of its menu; per page a "problems" list (error_screen, blank_page, request_failed with status, script_error, sent_elsewhere).
  - ${DIR}/sweep-de.json (if present): the same in German for hr, fin, admin, warehouse_manager, worker; "untranslated" = lines on the page that still contain Chinese.
  - ${DIR}/api.json: every role called every GET interface without a path parameter; table[path][role] = status; readable_from_outside = interfaces a worker / customer / supplier account gets 200 from.
- Browser: Playwright is installed. Run scripts with: NODE_PATH=/opt/node22/lib/node_modules node your-script.js . Use chromium.launch() without options and the context option serviceWorkers: 'block'. Language: ctx.addInitScript(l => localStorage.setItem('hr7_lang', l), 'zh') (or 'de', 'en', 'ar'). Sign in: page.goto('${BASE}/login'), then in the page run fetch('/api/v1/auth/login', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({username, password})}) (it sets the session cookie), then page.goto the page you want. A worker account always gets the phone portal (/my-jobs /my-work-time /verifications /my-payslips /worker-feedback /messages /my-onboarding /clock): use a 390x844 viewport. Give pages 1.5 to 2.5 s after goto before reading them. For API-only checks POST /api/v1/auth/login returns access_token, send it as Authorization: Bearer.

${rules(tag)}

What counts
- Report only what a real user would hit: something broken, a dead end (a button or step that leads nowhere), a wrong number, data that does not arrive where the flow says it goes, someone who sees or can do what they should not, someone blocked from what their own menu offers, a misleading or raw technical message, text left in the wrong language.
- Do not report: ideas for new features, taste, behaviour the docs describe as intended, the fact that test data looks like test data.
- Every finding must have happened on the running copy at least twice, with exact steps (account, page or interface, what you clicked or sent, what came back). Nothing from reading code alone.
- At most 12 findings, the most serious first. One confirmed serious finding is worth more than ten cosmetic ones. Work budget: about 70 tool calls, then write up.
- In "covered" list the flows you really walked to the end, in "not_covered" what you had no time for or could not reach (and why): the lead needs both.`

const BEATS = [
  {
    key: 'site', tag: 'PA', label: 'site and worker phone',
    prompt: `Your beat: the people on site. Worker on the phone, site manager (role warehouse_manager, account test_warehouse_manager, warehouse QA1), team leader (test_warehouse_leader), warehouse office (role wh, account r8wh). Use the workers testqa, testqab2, testqac, testqaa, test_worker for this beat (other patrol members use emp1, una, boc: leave those alone).
Walk each of these as the real person would, to the end, and check that every step reaches the next person:
1. A worker's day: sign in, clock in, see the job(s) of the day, clock out; 我的工时 shows the day; confirm one record and dispute another; 工资条; 反馈组长, and the message arrives at the team leader or site manager.
2. A new hire before the first day: 入职材料 on the phone (docs/入职材料收集.md); the site manager sees the progress in 岗前准备 and can hand in for the person (代交); the first clock-in is refused with a reason the worker can understand while papers, training or protective equipment are open, and is allowed once they are done.
3. Clock correction: the worker asks for a correction, the team leader or site manager decides, the worker is told, the hours change.
4. 到点下班 and 替岗 (see the doc): what the worker and the site manager see near the daily limit, a relief request, the invitation on a worker's phone, accepting it.
5. The worker screens in German, English and Arabic (right to left): layout that cannot be read, overlapping or cut text, messages left in Chinese, server error messages shown raw.
6. Baseline items on your beat: the problems in sweep-zh.json for warehouse_manager, team_leader, wh, worker and regional_manager (for instance /warehouse-terminal blank for some roles, GET /api/v1/clock/today answering 404 on /clock). For each say what the person really sees and whether it is a defect.`,
  },
  {
    key: 'office', tag: 'PB', label: 'office',
    prompt: `Your beat: the office. HR (qahr), finance (qafin), office administration (qaoffice), manager (qa_mgr), admin (r6admin), chair / ceo / operations director (test2 / testceo / test3), supplier account (qa_sup, only for item 5).
For flows that hire, change or terminate a person, create your own people (names starting with "PB-") and work on those; never terminate or deactivate an existing person or account.
1. Hire to first day, from the HR side: 人才库, 录用 / 转正; the person appears in 花名册 with department, position and warehouse; the account; the 入职材料 case opens by itself (docs/入职材料收集.md); HR accepts and returns items; accepted values land in the roster and the files in the personnel file; then 岗前准备.
2. The roster as the master record (docs/花名册主数据与出入口.md): change name, e-mail, warehouse, status and position in the roster and check that the account and the other pages follow; a position change to an office role must wait for 账号角色确认.
3. Month end: timesheets, settlement, payslip visible to the worker. What hr and mgr see on /settlements, /finance and /suppliers (the baseline shows refused requests there).
4. Leaving: terminate one of your own PB- people; account, status, an open 入职材料 case and the relief pool must follow.
5. Baseline items on your beat: every problem in sweep-zh.json for admin, hr, fin, office_admin, mgr, chair, ceo, operations_director and sup. For each: what does the person see (blank page, error box, part of the page missing, nothing visible at all), and is this a menu entry the role can never use. From sweep-de.json: take the 5 pages with the most "untranslated" lines for hr and fin and separate real leftovers (labels, buttons, messages) from data (names, free text).
6. Page tabs (the doc on 多标签页): open several pages, switch, close, reload. What was typed into a form must survive switching tabs; a closed tab must not come back.`,
  },
  {
    key: 'access', tag: 'PC', label: 'access and hand-offs',
    prompt: `Your beat: who can see and do what across accounts. These are the checks nobody finds by clicking. Use the API directly (curl or python httpx) for most of it: it is much faster than the browser. Worker accounts for this beat: emp1, una, boc (and read-only use of any other account).
1. From api.json readable_from_outside: for each interface that a worker, a customer (role client, account qa_client, warehouses QA1 only) or a supplier account (role sup, account qa_sup, bound to supplier id 1) can read, look at what really comes back for that account and compare with the database: only its own data, its own supplier's staff, its own warehouses, or other people's too? Start with, for a worker: /cash/boxes, /containers, /ops/logs and /ops/logs/export, /ops/performance and its export, /ops/quality, /org/assignments, /org/departments, /org/positions, /management/reports, /staffing/master-data, /warehouses, /automation/templates, /tickets and /tickets/stats, /referrals, /messages, /inbox. For the supplier account: /employees and /employees/export, /hr/roster, /hr/prestart, /hr/time-account-entries, /timesheets, /timesheets/arbzg-findings, /timesheets/zeitkonto-summary, /personnel/changes and its export, /dashboard/stats, /skills/matrix, /suppliers, /settlements/supplier, /work-time/statements, /clock/records, /clock/unassigned, /knowledge, /management/report-recipients (it must not see staff or money of other suppliers or of the company's own staff, and no private fields such as tax number, IBAN, address, pay rate of people who are not its own). For the customer: /verifications and /client-bi/*.
2. By id: one worker asking for another worker's things (payslip, time statement, 入职材料 files, personnel file, messages, documents, clock records) by changing the id in the address; the site manager of QA1 (test_warehouse_manager) on a person of another warehouse; the team leader (test_warehouse_leader) on HR-only data (docs/入职材料收集.md section 6 says who sees what); the supplier account on a worker of another supplier.
3. Writes by the wrong role: pick about 15 state-changing interfaces that matter (settlement or payroll approval, roster edit, role change, permission grant, 入职材料 accept, clock correction decision, cash book entry, user creation, system settings) and call them as worker, team_leader, sup and client with harmless or invalid bodies. Expected is 401 or 403. Read the router to tell "refused by the permission check" from "got past it and failed on validation": the second is a finding even though nothing was changed. Do not send a body that would really change existing records.
4. Sign-in edges: after logout the old token is refused; a worker token on office interfaces; an expired or tampered token.
5. Menu against server, from sweep-zh.json: every request_failed 403 on a page that is in that role's own menu. Which side is wrong, the menu or the server check? Quote the role list in frontend/src/router/index.jsx and the check in the router file.`,
  },
]

const FINDINGS = {
  type: 'object',
  properties: {
    findings: {
      type: 'array',
      items: {
        type: 'object',
        properties: {
          id: { type: 'string', description: 'tag and number, e.g. PA-1' },
          title: { type: 'string' },
          severity: { type: 'string', enum: ['high', 'medium', 'low'] },
          kind: { type: 'string', enum: ['broken', 'dead_end', 'wrong_data', 'access', 'handoff', 'wording', 'layout'] },
          who: { type: 'string', description: 'role and account' },
          where: { type: 'string', description: 'page address or interface' },
          steps: { type: 'string', description: 'exact steps to make it happen again' },
          seen: { type: 'string' },
          expected: { type: 'string' },
          evidence: { type: 'string', description: 'output snippet, or the path of a screenshot / script in your folder' },
        },
        required: ['id', 'title', 'severity', 'kind', 'who', 'where', 'steps', 'seen', 'expected'],
      },
    },
    covered: { type: 'array', items: { type: 'string' } },
    not_covered: { type: 'array', items: { type: 'string' } },
  },
  required: ['findings', 'covered', 'not_covered'],
}

const VERDICTS = {
  type: 'object',
  properties: {
    verdicts: {
      type: 'array',
      items: {
        type: 'object',
        properties: {
          id: { type: 'string' },
          title: { type: 'string' },
          confirmed: { type: 'boolean' },
          how_checked: { type: 'string' },
          root_cause: { type: 'string' },
          files: { type: 'array', items: { type: 'string' }, description: 'path:line' },
          severity: { type: 'string', enum: ['high', 'medium', 'low'] },
          lane: { type: 'string', enum: ['fix_now', 'owner_decision', 'drop'] },
          proposed_fix: { type: 'string' },
          decision_question: { type: 'string', description: 'for owner_decision: one question, 2-3 options, your recommendation' },
          same_as: { type: 'string', description: 'id of another finding with the same cause, if any' },
        },
        required: ['id', 'title', 'confirmed', 'how_checked', 'root_cause', 'severity', 'lane'],
      },
    },
    extra: { type: 'array', items: { type: 'string' }, description: 'at most 3 serious things you tripped over while checking' },
  },
  required: ['verdicts'],
}

const secondLook = (found, beat) => `You are the second pair of eyes of a small patrol team for an HR and warehouse-staffing system (FastAPI backend, React frontend; a staffing company in Germany). A colleague walked the beat "${beat.label}" on the running local copy and reported the findings below. A lead engineer will fix what you confirm, so a wrong "confirmed" costs the lead time and a wrong "drop" leaves a defect in the system.

For each finding: try to show it is NOT true. Make it happen yourself from the steps (with another account of the same role where one exists), read the code that produces it, and check the Chinese docs in ${REPO}/docs for whether it is intended. Then sort it:
- confirmed: true only if you saw it happen yourself. how_checked: what you ran and what came back.
- root_cause with files as path:line.
- lane "fix_now": a clear defect where the right behaviour is not in doubt and the fix is small and local (a wrong role list in the menu, a missing guard, a missing translation, an unhandled empty state, a wrong link). Give proposed_fix: the file and the concrete change.
- lane "owner_decision": fixing it means choosing who may see or do something, changing a rule, a number, a wording with legal weight, or a larger rebuild. Give decision_question: one question in plain words, 2 to 3 options, your recommendation.
- lane "drop": not reproduced, intended by the docs, or only an effect of the local test accounts and data (say which).
- severity as a real user would feel it; data visible to the wrong person is high.
- same_as: if two findings have one cause.
Do not hunt for new problems; "extra" is for at most 3 serious things you trip over.

Where things are
- Code, read only: ${REPO}. Running local copy: ${BASE}. Database: ${DB} (psql, SELECT only). Accounts: ${DIR}/accounts.json (one username per role, one shared password; workers testqa, testqab2, testqac, testqaa, testqab, test_worker, emp1, una, boc share it). Baseline files: ${DIR}/sweep-zh.json, ${DIR}/sweep-de.json, ${DIR}/api.json. Your colleague's scripts and screenshots: ${DIR}/${beat.tag}/.
- Browser: NODE_PATH=/opt/node22/lib/node_modules node your-script.js ; chromium.launch() without options, context option serviceWorkers: 'block'; language through ctx.addInitScript(l => localStorage.setItem('hr7_lang', l), 'zh'); sign in by opening ${BASE}/login and running fetch('/api/v1/auth/login', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({username, password})}) in the page. API only: the same login returns access_token for Authorization: Bearer.

${rules(beat.tag + '-check')}

The beat covered: ${JSON.stringify(found.covered)}

Findings to check:
${JSON.stringify(found.findings, null, 1)}`

const results = await pipeline(
  BEATS,
  beat => agent(`${common(beat.tag)}\n\n${beat.prompt}`, { label: `beat:${beat.key}`, phase: 'Walk the beat', schema: FINDINGS }),
  (found, beat) => {
    if (!found.findings.length) return { beat: beat.key, findings: [], verdicts: [], extra: [], covered: found.covered, not_covered: found.not_covered }
    return agent(secondLook(found, beat), { label: `check:${beat.key}`, phase: 'Second look', schema: VERDICTS, model: 'sonnet' })
      .then(v => ({ beat: beat.key, findings: found.findings, verdicts: (v && v.verdicts) || [], extra: (v && v.extra) || [], checked: !!v, covered: found.covered, not_covered: found.not_covered }))
  },
)

const done = results.filter(Boolean)
log(`${done.length} of ${BEATS.length} beats came back; ${done.reduce((n, b) => n + b.findings.length, 0)} findings, ${done.reduce((n, b) => n + b.verdicts.filter(v => v.confirmed).length, 0)} confirmed`)
return { beats: done, missing: BEATS.filter((b, i) => !results[i]).map(b => b.key) }
