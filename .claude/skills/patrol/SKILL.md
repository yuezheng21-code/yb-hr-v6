---
name: patrol
description: Run one round of the patrol team (巡检小队) — scripted sweeps, three agent beats with a second look, the lead fixes what is confirmed and reports to the owner. Use when the owner asks for a patrol / 巡检 round, or when a scheduled patrol fires.
---

# Patrol round

The owner's order (2026-11-20): 「整几个智能体，自己去沟通安排有些事他们内部解决一下，不要等我们一个个去发现」.
The team finds problems before the owner does, re-checks them among itself, and the lead fixes the clear ones.
Only real decisions go to the owner. Owner-facing description: `docs/巡检小队.md`.

You are the lead. One round has seven steps. Keep to the order: the scripts are cheap and feed the agents.

## 1. Local copy

Never patrol production with accounts or writes. Everything below runs on a local copy.

```sh
pg_ctlcluster 16 main start                       # the local cluster stops between sessions
cd frontend && npm ci && npm run build && cd ..   # the server serves frontend/dist
DATABASE_URL=postgresql://hr:hr@localhost/t18 JWT_SECRET=<any 32+ characters> DISABLE_MAIL_SYNC=1 \
  python -m uvicorn backend.main:app --port 8000  # run in the background; ready when /health answers 200
```

No local database yet: create one (`createdb`), the first start builds the schema and seeds test data.

Start the server as a background command with the longest running time the harness allows (two hours):
with the default of 30 minutes it is stopped in the middle of the agents' work (first round, 2026-11-20).
The agents run two at a time on a four-core machine, so a round takes well over an hour.
Do not rebuild `frontend/dist` while agents are working: the file names of the pages change and every
open page reports "could not be opened".

## 2. Accounts (local only)

```sh
DATABASE_URL=postgresql://hr:hr@localhost/t18 python scripts/patrol/local_accounts.py --out $DIR/accounts.json
```

`$DIR` is a patrol folder in the scratchpad, not in the repository. The script refuses any database that
is not on this machine. Run it before the agents start: it changes password hashes, which signs everybody out.

## 3. Scripted sweeps (no AI)

```sh
E="DATABASE_URL=postgresql://hr:hr@localhost/t18 JWT_SECRET=<same as the server>"
env $E python scripts/patrol/contract_check.py --out $DIR/contract.json        # pages call only addresses the server has
env $E python scripts/patrol/api_sweep.py --accounts $DIR/accounts.json --out $DIR/api.json      # every role x every read interface
NODE_PATH=/opt/node22/lib/node_modules node scripts/patrol/sweep.cjs --accounts $DIR/accounts.json --out $DIR/sweep-zh.json
NODE_PATH=/opt/node22/lib/node_modules node scripts/patrol/sweep.cjs --accounts $DIR/accounts.json --out $DIR/sweep-de.json \
  --lang de --roles hr,fin,admin,warehouse_manager,worker
```

The page sweep takes about 12 minutes for all roles; run it in the background and do step 4 meanwhile.
Read the three results yourself before starting agents: an answer of 500, a blank page or a page that
only says "no permission" for a role that has it in the menu is already a finding.

## 4. Production, read only, by the lead (not by an agent)

Railway (project and service ids are in the session notes or `list-projects`): last deployments of both
services, HTTP error rate and response time over 7 days, HTTP log lines with status 500 and above, memory.
GitHub: open pull requests, the checks on `main`. Change nothing: no variable, no redeploy, no restart.
Variable values are secrets: look at names only when a question needs it.

## 5. The team

`Workflow({ name: 'patrol', args: { dir: $DIR, repo: <repo root>, base: 'http://127.0.0.1:8000' } })`

Three beats walk the local copy (site and worker phone / office / access and hand-offs), each followed by a
second agent that tries to disprove every finding and sorts it: `fix_now`, `owner_decision`, `drop`.
Six agents; the second look runs on the cheaper model. This is inside the owner's cost rule (ask before
more than ten agents). Do not add beats without asking.

While it runs: do not restart the server or the database, do not re-run `local_accounts.py`.

## 6. Triage and fixes (the lead)

- Check each confirmed finding yourself before changing code: the second look is cheaper and can be wrong.
- `fix_now`: fix on the session branch with a test that fails without the fix. Menu and server must agree:
  a menu entry a role can never use is removed or the page gets a clear explanation; opening access is
  never a `fix_now`, it is the owner's decision.
- `owner_decision`: one question in plain Chinese, two or three options, a recommendation.
- Working-time records are never refused, deleted or altered to look compliant, whatever a finding suggests.
- At most two review rounds per change.

## 7. Verify and report

- `python -m pytest backend/tests -q`, `npm run build`, `npm run test:units` and the localisation tests.
- Re-run the sweeps: what was fixed is gone, nothing new appeared.
- Report to the owner in Chinese, plain words, conclusion first: how many found, how many fixed (on the
  branch, not live), what needs a decision, what the round did not cover. A short note in issue #128.
- Nothing goes to `main` without the owner's word 「合并」.

## What the patrol does not do

No feature ideas, no taste. No writes to production. No widening of anyone's access. No new agents beyond
the six without asking. A round that finds nothing says so in one line.
