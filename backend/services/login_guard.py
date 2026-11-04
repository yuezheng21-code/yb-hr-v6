"""
渊博579 HR V7 — 登录失败限流（进程内）

防止用户名密码暴力尝试：
· 同一来源 IP + 用户名在窗口期内失败 10 次后暂时拒绝（HTTP 429）；
· 同一用户名不论来源累计失败 30 次后也暂时拒绝，防止换 IP 的分布式猜密码；
· 同一来源 IP 不论填什么名字，15 分钟内累计失败 200 次（LOGIN_MAX_FAILURES_PER_ADDRESS）后暂时拒绝，
  限制每次换一个随机名字也要做的密码比对。
成功登录会清除该来源的失败记录。

来源 IP：X-Forwarded-For 的前面部分可由客户端任意伪造。只有在部署于可信反向代理之后
（环境变量 TRUSTED_PROXY_HOPS，默认 1 = Railway 的一层代理）才读取该头，并取从右往左
第 N 个地址（即最外层可信代理看到的客户端地址）；TRUSTED_PROXY_HOPS=0 时只用 TCP 对端地址。
"""
from __future__ import annotations
import os
import threading
import time
from fastapi import HTTPException, Request

WINDOW_SECONDS = 15 * 60
MAX_FAILURES = 10
MAX_FAILURES_PER_ACCOUNT = 30
# every failed login from one address, whatever name was typed: bounds the password-check work an anonymous client can
# cause with ever new names (an unknown name costs a bcrypt check too, routers/auth.py). Generous on purpose: a whole
# warehouse behind one router must never reach it by mistyping
MAX_FAILURES_PER_ADDRESS = int(os.getenv("LOGIN_MAX_FAILURES_PER_ADDRESS", "200") or 200)
MAX_TRACKED_KEYS = 50_000

_lock = threading.Lock()
_failures: dict[str, list[float]] = {}


def _trusted_hops() -> int:
    try:
        return max(0, int(os.getenv("TRUSTED_PROXY_HOPS", "1")))
    except ValueError:
        return 1


def client_ip(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    hops = _trusted_hops()
    fwd = request.headers.get("x-forwarded-for", "") if hops else ""
    parts = [p.strip() for p in fwd.split(",") if p.strip()]
    if not parts:
        return peer
    # Each trusted proxy appends the address it received the request from.
    return parts[-hops] if len(parts) >= hops else parts[0]


def _recent(key: str, now: float) -> list[float]:
    hits = [t for t in _failures.get(key, []) if now - t < WINDOW_SECONDS]
    if hits:
        _failures[key] = hits
    else:
        _failures.pop(key, None)
    return hits


def check(key: str) -> None:
    now = time.time()
    with _lock:
        hits = _recent(key, now)
        if len(hits) >= MAX_FAILURES:
            wait = int(WINDOW_SECONDS - (now - hits[0])) // 60 + 1
            raise HTTPException(status_code=429, detail=f"登录失败次数过多，请 {wait} 分钟后再试")


def fail(key: str) -> None:
    now = time.time()
    with _lock:
        if len(_failures) > MAX_TRACKED_KEYS:
            for stale in [k for k, hits in _failures.items() if not hits or now - hits[-1] >= WINDOW_SECONDS]:
                _failures.pop(stale, None)
        _failures.setdefault(key, []).append(now)


def check_account(username: str) -> None:
    """Account-wide limit across all source addresses."""
    now = time.time()
    with _lock:
        hits = _recent(f"acct:{username}", now)
        if len(hits) >= MAX_FAILURES_PER_ACCOUNT:
            wait = int(WINDOW_SECONDS - (now - hits[0])) // 60 + 1
            raise HTTPException(status_code=429, detail=f"该账号登录失败次数过多，请 {wait} 分钟后再试")


def check_address(ip: str) -> None:
    """Address-wide limit across all login names (never cleared by a success)."""
    now = time.time()
    with _lock:
        hits = _recent(f"addr:{ip}", now)
        if len(hits) >= MAX_FAILURES_PER_ADDRESS:
            wait = int(WINDOW_SECONDS - (now - hits[0])) // 60 + 1
            raise HTTPException(status_code=429, detail=f"这个网络的登录失败次数过多，请 {wait} 分钟后再试")


def success(key: str) -> None:
    with _lock:
        _failures.pop(key, None)
