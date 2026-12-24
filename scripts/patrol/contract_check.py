"""Patrol, step 3 (no AI, no running server): does every interface address a page calls exist on the server?

A page that calls an address the server does not have gets "not found" at the moment somebody uses it -
after a rename on one side only, or a typing mistake. This reads the addresses out of the frontend source
and compares them with the server's own list.

    DATABASE_URL=sqlite:// JWT_SECRET=... python scripts/patrol/contract_check.py [--out contract.json]

Exit code 1 when a called address has no interface.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

LITERAL = re.compile(r"""(['"`])((?:\$\{[A-Za-z_][\w.]*\})?/[^'"`\s]*)\1""")
CONSTANT = re.compile(r"""(?:const|let|var)\s+([A-Za-z_]\w*)\s*=\s*(['"`])(/api/[^'"`\s]*)\2""")
HOLE = re.compile(r"\$\{[^}]*\}")
# '/api/v1/x/' + row.id + '/y'  is read as  `/api/v1/x/${…}/y`
JOIN = re.compile(r"""(['"`])(/api/[^'"`\s]*)\1\s*\+\s*[\w.$\[\]()?]+\s*\+\s*(['"`])(/[^'"`\s]*)\3""")
HOLE_MARK = "\x00"
OPEN_END = "\x01"


def server_routes() -> list[list[str]]:
    """Every interface as its list of path segments; a parameter is '*', a parameter that takes the rest is '**'."""
    from fastapi.routing import APIRoute, iter_route_contexts
    from backend.main import app

    routes = []
    for route in iter_route_contexts(app.routes):
        if isinstance(route.original_route, APIRoute) and route.path.startswith("/api/"):
            routes.append(["**" if seg.endswith(":path}") else "*" if "{" in seg else seg for seg in route.path.strip("/").split("/")])
    return routes


def answers(route: list[str], called: list[str]) -> bool:
    """A called segment with a hole (${...} in the source) can stand for a parameter or for a fixed word."""
    if called and called[-1] == OPEN_END:
        called = called[:-1]
        return len(route) > len(called) and all(r == "*" or HOLE_MARK in c or r == c for r, c in zip(route, called))
    if route and route[-1] == "**":
        return len(called) >= len(route) and all(r == "*" or HOLE_MARK in c or r == c for r, c in zip(route[:-1], called))
    return len(route) == len(called) and all(r == "*" or HOLE_MARK in c or r == c for r, c in zip(route, called))


def called_addresses() -> list[tuple[str, str, int]]:
    """(address, file, line) for every /api/ address in the frontend source; HOLE_MARK stands where the source has ${...}."""
    found = []
    for path in sorted((ROOT / "frontend" / "src").rglob("*.js*")):
        text = path.read_text(encoding="utf-8")
        constants = {name: value for name, _, value in CONSTANT.findall(text)}
        bases = {value for name, value in constants.items() if "${" + name + "}" in text or name + " +" in text or name + "}" in text}
        for number, line in enumerate(text.splitlines(), 1):
            for _ in range(3):
                line = JOIN.sub(lambda m: "`" + m.group(2) + "${x}" + m.group(4) + "`", line)
            for _, raw in LITERAL.findall(line):
                head = re.match(r"\$\{([A-Za-z_]\w*)\}", raw)
                if head:
                    if head.group(1) not in constants:
                        continue  # built from something this script cannot follow
                    raw = constants[head.group(1)] + raw[head.end():]
                elif raw in bases:
                    continue  # only the first part of longer addresses
                if not raw.startswith("/api/"):
                    continue
                address = HOLE.sub(HOLE_MARK, raw.split("?")[0])
                if "${" in address or address.rstrip("/").count("/") < 3:
                    continue  # an expression this script cannot read to its end, or no interface address at all
                # '/api/v1/x/' + id + '/y': the source goes on after the quote, only the beginning is known here
                found.append((address.rstrip("/") + ("/" + OPEN_END if address.endswith("/") else ""), str(path.relative_to(ROOT)), number))
    return found


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    args = ap.parse_args()
    routes = server_routes()
    calls = called_addresses()
    missing = [(a.replace(HOLE_MARK, "…").replace(OPEN_END, "…"), f, n) for a, f, n in calls if not any(answers(r, a.strip("/").split("/")) for r in routes)]
    if args.out:
        Path(args.out).write_text(json.dumps({"checked": len(calls), "missing": [{"address": a, "file": f, "line": n} for a, f, n in missing]}, ensure_ascii=False, indent=1))
    for a, f, n in missing:
        print(f"{f}:{n}  {a}")
    print(f"{len(calls)} called address(es) checked against {len(routes)} interface(s); {len(missing)} without an interface")
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
