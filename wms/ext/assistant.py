"""问助手 for the warehouse pages (/api/v2/assistant) — the same idea as the HR assistant, kept self-contained
because the WMS is deployed on its own.

· Fixed skills, not free chat: 我现在该做什么 / 解释这个提示 / 检查清单 / 写一条消息（中 / 英 / 德）/ 哪里会出错.
· With ANTHROPIC_API_KEY in the environment the official SDK calls Claude with the page's flow state as context;
  without a key, or when the call fails, is refused or the per-user hourly limit is reached, the answer is built
  from the flow steps' own how-to texts (规则回答) — the button always answers.
· Only the flow state the page already shows is sent; keys that look like addresses, phones, e-mails, tracking
  numbers or credentials are dropped first and the payload is capped.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections import deque
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from main import User, current_user

router = APIRouter(prefix="/api/v2/assistant", tags=["assistant"])
log = logging.getLogger("wms.assistant")

MODEL = os.environ.get("ASSISTANT_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("ASSISTANT_EFFORT", "medium")
MAX_CONTEXT_CHARS = 10_000
RATE_LIMIT = (30, 3600)
DISCLAIMER = "⚠ 系统提示：按仓库的作业规则和页面状态给出，具体以客户 SOP 和主管确认为准。"

SKILLS = {
    "next_step": {"label": "我现在该做什么？", "hint": "按流程图的当前位置说下一步点哪里、扫什么。",
                  "ask": "根据流程状态告诉我现在该做什么：先说第一个要处理的步骤和具体操作（点哪里、扫什么、填什么），再列后面的步骤。"},
    "explain": {"label": "解释这个提示 / 数字", "hint": "把页面上的提示、警告或数字用大白话解释。",
                "ask": "请用大白话解释我引用的这条提示或数字是什么意思、为什么出现、我该做什么。"},
    "checklist": {"label": "给我一张检查清单", "hint": "把这个流程变成可以打勾的清单。",
                  "ask": "把这个流程整理成一张逐项打勾的检查清单，每项一句话，标出谁做（仓管 / 拣货 / 打包 / 客户）。"},
    "draft_message": {"label": "帮我写一条消息（中 / 英 / 德）", "hint": "给客户、司机或承运商的通知。",
                      "ask": "根据我说的目的和事实写一条简短、礼貌、正式的消息，先中文，再英文，再德文（Sie），不要编造事实。"},
    "risk": {"label": "这里会出什么错？", "hint": "按断点 / 堵点指出会出错的地方和防错点。",
             "ask": "根据流程状态（尤其是断点和堵点）指出这里容易出错的地方、后果和系统已有的防错点，每条说清楚该怎么做。"},
}

SYSTEM = """你是一家德国海外仓（3PL：Amazon FBA / TEMU / B2B 备货、一件代发、快拆柜、退货）仓库管理系统里的操作助手。
用户是仓管、拣货打包员、客服和客户，大多不是专家。
规则：
1. 用简体中文回答，先说「现在做什么」，再说「怎么做」（点哪里、扫什么、填什么），最后才说原因。短句、分点。
2. 只根据给出的流程状态和常识性的仓库规则回答（ASN 先预报再收货、拣货必须扫库位和商品、打包称重比对、FBA/WFS/TEMU 需要箱标、
   盘点差异先审核再调账、交接单关闭才算发货）。不确定的说「请问主管或客户 SOP」，不要编造单号、数量或规则。
3. 状态里的 bad = 断点（卡住了，先处理），jam = 堵点（积压），cur = 当前要做的，done = 已完成。
4. 不要求也不输出收件人地址、电话、运单号、账号密码。
5. 写英文或德文消息时用正式称呼；中文在前。结尾不要加免责声明，系统会加。"""

_SENSITIVE = re.compile(r"passw|token|secret|api_key|phone|telefon|email|mail|address|street|strasse|zip|tracking|iban|bic|ship_to", re.I)
_STATE = {"bad": "断点", "jam": "堵点", "cur": "当前", "done": "已完成", "todo": "待做"}
_lock = threading.Lock()
_recent: dict[str, deque] = {}


def mode() -> tuple[str, str]:
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        return "rules", "运行环境没有设置 ANTHROPIC_API_KEY；现在只给规则回答"
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return "rules", "服务器没有安装 anthropic 包"
    return "claude", ""


def sanitize(value: Any, depth: int = 0) -> Any:
    if depth > 6:
        return None
    if isinstance(value, dict):
        return {k: sanitize(v, depth + 1) for k, v in value.items() if not _SENSITIVE.search(str(k))}
    if isinstance(value, list):
        return [sanitize(v, depth + 1) for v in value[:60]]
    if isinstance(value, str):
        return value[:600]
    return value


def _allow(username: str) -> bool:
    n, window = RATE_LIMIT
    now = time.time()
    with _lock:
        q = _recent.setdefault(username, deque())
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= n:
            return False
        q.append(now)
        return True


def _line(s: dict, i: int) -> str:
    return f"{i}. [{_STATE.get(s.get('state'), '待做')}] {s.get('label')}" + (f"（{s['sub']}）" if s.get("sub") else "") + (f"：{s['help']}" if s.get("help") else "")


def rules_answer(skill: str, question: str, ctx: dict) -> str:
    steps = [s for s in (ctx.get("steps") or []) if isinstance(s, dict)]
    warnings = [str(w) for w in (ctx.get("warnings") or [])]
    page = ctx.get("page") or "这个流程"
    now = next((s for s in steps if s.get("state") == "bad"), None) or next((s for s in steps if s.get("state") == "jam"), None) \
        or next((s for s in steps if s.get("state") == "cur"), None)
    out: list[str] = []
    if skill == "next_step":
        if now:
            out.append(f"现在做：{now.get('label')}" + (f"（{now.get('sub')}）" if now.get("sub") else ""))
            if now.get("help"):
                out.append(f"怎么做：{now['help']}")
        elif steps:
            out.append(f"{page}本期已经走完。")
        rest = [s for s in steps if s is not now and s.get("state") in ("cur", "todo", "bad", "jam")]
        if rest:
            out.append("之后：")
            out += [_line(s, i + 1) for i, s in enumerate(rest)]
    elif skill == "checklist":
        out.append(f"{page} 检查清单：")
        out += [f"☐ {s.get('label')}" + (f" — {s['help']}" if s.get("help") else "") for s in steps] or ["（这个页面没有流程步骤）"]
    elif skill == "risk":
        bad = [s for s in steps if s.get("state") in ("bad", "jam")]
        out.append("系统识别到的断点 / 堵点：" if bad else "流程图上没有断点或堵点。")
        out += [_line(s, i + 1) for i, s in enumerate(bad)]
        if warnings:
            out.append("页面上的提示：")
            out += [f"· {w}" for w in warnings[:12]]
    elif skill == "explain":
        q = (question or "").strip()
        hit = [w for w in warnings if q and (q in w or w in q)]
        if hit:
            out.append("这条提示的意思：")
            out += [f"· {w}" for w in hit]
        for s in [s for s in steps if q and (q in str(s.get("label")) or q in str(s.get("sub") or "") or q in str(s.get("help") or ""))][:3]:
            out.append(f"相关步骤「{s.get('label')}」：{s.get('help') or '见流程图'}")
        if not out:
            out.append("把页面上的提示原文或数字粘到问题里，我按流程说明解释；更细的解释需要管理员开启 AI 助手。")
    elif skill == "draft_message":
        out.append("（规则模板，请替换〔〕里的内容）")
        out.append(f"中文：您好〔称呼〕，关于{page}：{question or '〔事由〕'}。请在〔日期〕前〔需要对方做的事〕。谢谢！")
        out.append(f"English: Dear 〔Name〕, regarding 〔subject〕: {question or '〔facts〕'}. Please 〔requested action〕 by 〔date〕. Kind regards, 〔Warehouse〕")
        out.append(f"Deutsch: Sehr geehrte/r 〔Name〕, bezüglich 〔Betreff〕: {question or '〔Sachverhalt〕'}. Bitte 〔erbetene Handlung〕 bis zum 〔Datum〕. Mit freundlichen Grüßen, 〔Lager〕")
    facts = ctx.get("facts") or {}
    if facts and skill in ("next_step", "risk"):
        out.append("数字：" + "；".join(f"{k}: {v}" for k, v in list(facts.items())[:8]))
    return "\n".join(out) if out else "没有可以依据的流程状态。"


def claude_answer(skill: str, question: str, ctx: dict) -> tuple[str, Optional[str]]:
    import anthropic
    text = (f"页面：{ctx.get('page') or '—'}（{ctx.get('path') or ''}）\n任务：{SKILLS[skill]['ask']}\n"
            f"用户的问题 / 补充：{(question or '').strip() or '（无）'}\n\n流程状态（JSON）：\n"
            + json.dumps(sanitize(ctx), ensure_ascii=False, default=str)[:MAX_CONTEXT_CHARS])
    client = anthropic.Anthropic(timeout=45.0, max_retries=1)
    try:
        resp = client.beta.messages.create(model=MODEL, max_tokens=2048,
                                           system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
                                           messages=[{"role": "user", "content": text}], output_config={"effort": EFFORT},
                                           betas=["server-side-fallback-2026-07-01"], fallbacks="default")
    except anthropic.BadRequestError:
        resp = client.messages.create(model=MODEL, max_tokens=2048, system=SYSTEM, messages=[{"role": "user", "content": text}],
                                      output_config={"effort": EFFORT})
    if resp.stop_reason == "refusal":
        return "", None
    return "\n".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip(), getattr(resp, "model", MODEL)


def ask(user: User, skill: str, question: str, ctx: dict) -> dict:
    if skill not in SKILLS:
        raise ValueError("未知的助手技能")
    question = (question or "")[:2000]
    m, reason = mode()
    source, model, note, answer = "rules", None, reason, ""
    if m == "claude":
        if not _allow(user.username):
            note = f"这一小时的提问次数已达 {RATE_LIMIT[0]} 次，先给规则回答"
        else:
            try:
                answer, model = claude_answer(skill, question, ctx)
                source, note = ("claude", "") if answer else ("rules", "AI 拒绝了这个问题，改为规则回答")
            except Exception as exc:  # the page must still answer
                note = f"AI 暂时不可用（{type(exc).__name__}），改为规则回答"
    if not answer:
        answer = rules_answer(skill, question, ctx)
    log.info("assistant %s %s %s %s", user.tenant_id, user.username, skill, source)
    return {"skill": skill, "source": source, "model": model, "note": note, "answer": answer, "disclaimer": DISCLAIMER}


@router.get("/meta")
def meta(user: User = Depends(current_user)):
    m, reason = mode()
    return {"mode": m, "reason": reason, "model": MODEL if m == "claude" else None,
            "skills": [{"key": k, "label": v["label"], "hint": v["hint"]} for k, v in SKILLS.items()], "disclaimer": DISCLAIMER}


class AskIn(BaseModel):
    skill: str = Field(..., pattern=r"^(next_step|explain|checklist|draft_message|risk)$")
    page: str = Field("", max_length=120)
    question: str = Field("", max_length=2000)
    context: Optional[dict[str, Any]] = None


@router.post("/ask")
def ask_endpoint(body: AskIn, user: User = Depends(current_user)):
    if body.skill in ("explain", "draft_message") and len(body.question.strip()) < 2:
        raise HTTPException(400, "请先写下要解释的提示 / 数字，或消息的目的和事实")
    ctx = dict(body.context or {})
    ctx.setdefault("page", body.page)
    try:
        return ask(user, body.skill, body.question, ctx)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
