"""Patrol, step 2 (no AI): every role calls every read interface once.

An answer of 500 or above is a defect whoever asks. A slow answer is noted. The whole table of answers
(interface x role) is kept, so that the review can see which roles get data from which interface -
a worker or a customer account that gets 200 from an office list is worth a look.

    DATABASE_URL=... JWT_SECRET=... python scripts/patrol/api_sweep.py --accounts accounts.json --out api.json

The interfaces are read from the application itself (no server documentation needed), the calls go to a
running local or test server. Reads only: nothing is created, changed or deleted.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

SLOW_MS = 3000
# roles that must not see office data; a 200 for them is listed for review (not every one is a defect)
OUTSIDE = ("worker", "client", "sup")


def read_interfaces() -> list[str]:
    from fastapi.routing import APIRoute, iter_route_contexts
    from backend.main import app

    paths = set()
    for route in iter_route_contexts(app.routes):
        if isinstance(route.original_route, APIRoute) and "GET" in route.methods and "{" not in route.path and route.path.startswith("/api/"):
            paths.add(route.path)
    return sorted(paths)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--accounts", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    accounts = json.loads(Path(args.accounts).read_text())
    paths = read_interfaces()
    table: dict[str, dict[str, int]] = {p: {} for p in paths}
    defects, slow = [], []
    for role, username in accounts["roles"].items():
        with httpx.Client(base_url=args.base, timeout=httpx.Timeout(25.0, connect=5.0)) as client:
            signed = client.post("/api/v1/auth/login", json={"username": username, "password": accounts["password"]})
            if signed.status_code != 200:
                defects.append({"role": role, "path": "/api/v1/auth/login", "status": signed.status_code, "text": signed.text[:200]})
                continue
            headers = {"Authorization": f"Bearer {signed.json()['access_token']}"}
            for p in paths:
                if p.endswith("/logout"):
                    continue
                started = time.monotonic()
                try:
                    with client.stream("GET", p, headers=headers) as answer:
                        status = answer.status_code
                        stream = "event-stream" in answer.headers.get("content-type", "")
                        body = "" if stream else answer.read()[:300].decode("utf-8", "replace")
                except httpx.HTTPError as exc:
                    status, body = 0, f"{type(exc).__name__}: {exc}"[:200]
                ms = int((time.monotonic() - started) * 1000)
                table[p][role] = status
                if status >= 500 or status == 0:
                    defects.append({"role": role, "path": p, "status": status, "text": body})
                elif ms > SLOW_MS:
                    slow.append({"role": role, "path": p, "ms": ms})
        print(f"{role}: {sum(1 for p in paths if table[p].get(role, 0) >= 500)} failing, {sum(1 for p in paths if table[p].get(role) == 200)} readable of {len(paths)}", flush=True)
    outside = [{"path": p, "roles": [r for r in OUTSIDE if table[p].get(r) == 200]} for p in paths]
    outside = [row for row in outside if row["roles"]]
    Path(args.out).write_text(json.dumps({"interfaces": len(paths), "defects": defects, "slow": slow, "readable_from_outside": outside, "table": table}, ensure_ascii=False, indent=1))
    for d in defects:
        print(f"[{d['status']}] {d['role']} {d['path']} {d['text'][:140]}")
    for s in slow:
        print(f"[slow {s['ms']} ms] {s['role']} {s['path']}")
    print(f"{len(defects)} failing answer(s), {len(slow)} slow, {len(outside)} interface(s) readable by {'/'.join(OUTSIDE)}; full table in {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
