"""智能助手：每个流程页右上角的「问助手」。

· 技能（skills）是固定的几个按钮，不是自由聊天：我现在该做什么 / 解释这个提示 / 检查清单 / 写一条消息 / 合规风险。
· 有 GEMINI_API_KEY（Google AI Studio 免费额度）或 ANTHROPIC_API_KEY 且系统设置 assistant_enabled 打开时调用模型（见 ai_provider），
  把页面的流程状态（步骤、数字、提示）作为上下文；回答用中文，先说下一步动作，再说依据。
· 没有密钥、被关掉或调用失败时，退回「规则回答」：直接用流程图里每一步的「怎么做」文字组成答案。
  所以按钮永远有用，AI 只是锦上添花。
· 发给 AI 的内容只有前端页面上已经显示的流程状态；这里再删掉键名像 IBAN / 密码 / 税号 / 电话 / 邮箱 / 地址的字段并限长。
· 每次提问只记审计元数据（谁、技能、回答来源、问题长度、是否有上下文），不记问题、页面自由文本或答案。
· 不是法律或税务意见：答案末尾固定提醒。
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

from backend.services import ai_provider, settings_store
from backend.services.assistant_context import validate_context

MAX_CONTEXT_CHARS = 12_000
MAX_QUESTION_CHARS = 2_000
RATE_LIMIT = (30, 3600)  # per user: 30 questions per hour (cost control)
DISCLAIMER = "⚠ 系统提示，不是法律或税务意见；涉及罚款、合同或稽查的决定请先问对接顾问（外部顾问与合规）。"

SKILLS: dict[str, dict[str, str]] = {
    "next_step": {"label": "我现在该做什么？", "hint": "按流程图的当前位置，说清楚下一步点哪里、填什么。",
                  "ask": "根据流程状态告诉我现在该做什么：先说第一个要处理的步骤和具体操作（点哪里、填什么），再列后面的步骤。"},
    "explain": {"label": "解释这个提示 / 数字", "hint": "把页面上的提示、警告或数字用大白话解释一遍。",
                "ask": "请用大白话解释我引用的这条提示或数字是什么意思、为什么会出现、我该做什么。"},
    "checklist": {"label": "给我一张检查清单", "hint": "把这个流程变成一张可以打勾的清单。",
                  "ask": "把这个流程整理成一张可以逐项打勾的检查清单，每项一句话，标出负责人（人事 / 财务 / 行政 / 运营）。"},
    "draft_message": {"label": "帮我写一条消息（中 / 德）", "hint": "给工人、客户或税务师的通知，先中文后德文。",
                      "ask": "根据我说的目的和事实，写一条简短、礼貌、正式的消息，先中文后德文（Sie 称呼），不要编造事实。"},
    "risk": {"label": "这里有什么合规风险？", "hint": "按断点 / 堵点指出风险和对应法规。",
             "ask": "根据流程状态（尤其是断点和堵点）指出当前的合规或财务风险，每条说清楚依据的法规或规则和该怎么消除。"},
    "translate": {"label": "翻译（中 / 英 / 德 / 阿）", "hint": "把粘进来的文字翻成另外三种语言，术语不变。",
                  "ask": "把用户粘贴的文字翻译成另外三种语言：简体中文、English、Deutsch、العربية（原文是哪种就省略哪种）。"
                         "保留 AÜG、MiLoG、Zeitkonto、Minijob、DATEV 等德语术语和数字；每种语言前用【中文】【English】【Deutsch】【العربية】标出；不要解释。"},
}

SYSTEM = """你是一家德国劳务与项目承揽集团（三家 GmbH：Yuan Bo GmbH 承揽、Rental 579 GmbH 派遣与租车、CDW Projekt GmbH 售后维修服务）
内部管理系统里的操作助手。用户是人事、财务、行政、运营的同事，大多不是专家。

你的任务：根据系统传来的「流程状态」（步骤、每步的状态 done/cur/todo/bad/jam、数字、提示）回答问题。
规则：
1. 用简体中文回答，先说「现在做什么」，再说「怎么做」（点哪里、填什么），最后才说依据。短句、分点，不写空话。
2. 只根据给出的状态和常识性的德国劳动法、税法、社保规则回答（MiLoG、AÜG、ArbZG、§ 3b EStG、§ 14 UStG、kurzfristige Beschäftigung 70 天、Minijob）。
   不确定的说「请和对接顾问确认」，不要编造数字、日期或法条。
3. 状态里的 bad = 断点（流程停住了，必须先处理），jam = 堵点（积压），cur = 当前要做的，done = 已完成。
4. 不要求用户提供密码、银行账户或个人身份数据；也不要输出这些。
5. 写德语消息时用正式的 Sie，中文在前，德文在后。
6. 结尾不要重复免责声明，系统会加。"""

_SENSITIVE = re.compile(r"iban|bic|passw|token|secret|tax_number|steuer|vat_id|ust|phone|telefon|email|mail|address|adresse|birth|geburt|ssn|svnr|sozialversicherungsnummer|personal_id", re.I)
_lock = threading.Lock()
_recent: dict[str, deque] = {}
_logger = logging.getLogger(__name__)


_MODE_BY_PROVIDER = {"gemini": "gemini", "anthropic": "claude"}   # every other provider (OpenAI-compatible …) is 'ai'


def mode() -> tuple[str, str]:
    """('claude' | 'gemini' | 'ai' | 'rules', reason)."""
    if not settings_store.get("assistant_enabled"):
        return "rules", "管理员在系统设置里关闭了 AI 助手（assistant_enabled）"
    p, reason = ai_provider.provider()
    if p is None:
        return "rules", reason
    return _MODE_BY_PROVIDER.get(p, "ai"), ""


def meta() -> dict:
    m, reason = mode()
    r = ai_provider.resolved() if m != "rules" else None
    return {"mode": m, "reason": reason, "model": (r or {}).get("model"), "provider": (r or {}).get("provider"),
            "provider_label": (r or {}).get("label"), "source": (r or {}).get("source"),
            "skills": [{"key": k, "label": v["label"], "hint": v["hint"]} for k, v in SKILLS.items()], "disclaimer": DISCLAIMER}


def sanitize(value: Any, depth: int = 0) -> Any:
    """Drop keys that look like personal or banking data; keep the numbers and labels the page shows."""
    if depth > 6:
        return None
    if isinstance(value, dict):
        return {k: sanitize(v, depth + 1) for k, v in value.items() if not _SENSITIVE.search(str(k))}
    if isinstance(value, list):
        return [sanitize(v, depth + 1) for v in value[:60]]
    if isinstance(value, str):
        return value[:600]
    return value


def _context_text(context: Optional[dict]) -> str:
    text = json.dumps(sanitize(context or {}), ensure_ascii=False, default=str)
    return text[:MAX_CONTEXT_CHARS]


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


# ── 规则回答 ──────────────────────────────────────────────────────────────
_STATE_WORD = {"bad": "断点", "jam": "堵点", "cur": "当前", "done": "已完成", "todo": "待做"}


def _step_line(s: dict, i: int) -> str:
    sub = f"（{s.get('sub')}）" if s.get("sub") else ""
    help_ = f"：{s.get('help')}" if s.get("help") else ""
    return f"{i}. [{_STATE_WORD.get(s.get('state'), '待做')}] {s.get('label')}{sub}{help_}"


def rules_answer(skill: str, question: str, context: Optional[dict]) -> str:
    ctx = context or {}
    steps = [s for s in (ctx.get("steps") or []) if isinstance(s, dict)]
    warnings = [str(w) for w in (ctx.get("warnings") or [])]
    facts = ctx.get("facts") or {}
    page = ctx.get("page") or "这个流程"
    now = next((s for s in steps if s.get("state") == "bad"), None) or next((s for s in steps if s.get("state") == "jam"), None) \
        or next((s for s in steps if s.get("state") == "cur"), None) \
        or next((s for s in steps if s.get("state") == "todo"), None)
    lines: list[str] = []
    if skill == "next_step":
        if now:
            lines.append(f"现在做：{now.get('label')}" + (f"（{now.get('sub')}）" if now.get("sub") else ""))
            if now.get("help"):
                lines.append(f"怎么做：{now['help']}")
        elif steps and all(s.get("state") == "done" for s in steps):
            lines.append(f"{page}本期已经走完，没有要处理的步骤。")
        rest = [s for s in steps if s is not now and s.get("state") in ("cur", "todo", "bad", "jam")]
        if rest:
            lines.append("之后：")
            lines += [_step_line(s, i + 1) for i, s in enumerate(rest)]
    elif skill == "checklist":
        lines.append(f"{page} 检查清单：")
        lines += [f"☐ {s.get('label')}" + (f" — {s.get('help')}" if s.get("help") else "") for s in steps] or ["（这个页面没有流程步骤）"]
    elif skill == "risk":
        bad = [s for s in steps if s.get("state") in ("bad", "jam")]
        if bad:
            lines.append("系统识别到的断点 / 堵点：")
            lines += [_step_line(s, i + 1) for i, s in enumerate(bad)]
        else:
            lines.append("流程图上没有断点或堵点。")
        if warnings:
            lines.append("页面上的提示：")
            lines += [f"· {w}" for w in warnings[:12]]
    elif skill == "explain":
        q = (question or "").strip()
        hit = [w for w in warnings if q and (q in w or w in q)]
        if hit:
            lines.append("这条提示的意思：")
            lines += [f"· {w}" for w in hit]
        elif warnings:
            lines.append("页面上现在的提示：")
            lines += [f"· {w}" for w in warnings[:12]]
        matched = [s for s in steps if q and (q in str(s.get("label")) or q in str(s.get("sub") or "") or q in str(s.get("help") or ""))]
        for s in matched[:3]:
            lines.append(f"相关步骤「{s.get('label')}」：{s.get('help') or '见流程图'}")
        if not lines:
            lines.append("把页面上的提示原文或数字粘到问题里，我按流程说明解释；更细的解释需要管理员开启 AI 助手。")
    elif skill == "translate":
        lines.append("翻译需要 AI 供应商：请管理员在 系统设置 › 智能体模型 里粘贴密钥（或在运行环境设置 GEMINI_API_KEY（免费额度）/ ANTHROPIC_API_KEY）。"
                     "界面文字的整体翻译在「界面翻译」页维护。")
    elif skill == "draft_message":
        lines.append("（规则模板，请替换〔〕里的内容）")
        lines.append(f"中文：您好〔称呼〕，关于{page}：{question or '〔事由〕'}。请在〔日期〕前〔需要对方做的事〕。如有问题请联系〔姓名 / 电话〕。谢谢！")
        lines.append(f"Deutsch: Sehr geehrte/r 〔Name〕, bezüglich 〔Betreff〕: {question or '〔Sachverhalt〕'}. "
                     "Bitte 〔erbetene Handlung〕 bis zum 〔Datum〕. Bei Fragen erreichen Sie uns unter 〔Telefon〕. Mit freundlichen Grüßen, 〔Firma〕")
    if facts and skill in ("next_step", "risk"):
        shown = [f"{k}: {v}" for k, v in list(facts.items())[:8]]
        if shown:
            lines.append("数字：" + "；".join(shown))
    return "\n".join(lines) if lines else "没有可以依据的流程状态。"


# ── AI（Gemini 或 Claude，见 ai_provider）──────────────────────────────────
def ai_answer(skill: str, question: str, context: Optional[dict]) -> tuple[str, Optional[str]]:
    """(answer, served_model). Raises ProviderError; returns ('', None) when the model declined."""
    sk = SKILLS[skill]
    if skill == "translate":
        user_text = f"任务：{sk['ask']}\n\n要翻译的文字：\n{(question or '').strip()}"
    else:
        user_text = (f"页面：{(context or {}).get('page') or '—'}（{(context or {}).get('path') or ''}）\n"
                     f"任务：{sk['ask']}\n"
                     f"用户的问题 / 补充：{(question or '').strip() or '（无）'}\n\n"
                     f"流程状态（JSON）：\n{_context_text(context)}")
    try:
        return ai_provider.complete(SYSTEM, user_text, max_tokens=2048)
    except ai_provider.Refused:
        return "", None


def ask(db, user, skill: str, question: str, context: Optional[dict], page: str = "", path: str = "") -> dict:
    if skill not in SKILLS:
        raise ValueError("未知的助手技能")
    question = (question or "")[:MAX_QUESTION_CHARS]
    ctx = validate_context(context, page=page, path=path, max_chars=MAX_CONTEXT_CHARS)
    from backend.models.audit_log import AuditLog
    m, reason = mode()
    source, model, note = "rules", None, reason
    answer = ""
    # Fixed event vocabulary only. No user/page text, exceptions, class names or
    # stack traces enter operational logs; deployment controls INFO collection.
    if m == "rules":
        _logger.info("assistant_fallback reason=rules_mode")
    if m != "rules":
        if not _allow(user.username):
            _logger.warning("assistant_fallback reason=rate_limited")
            note = f"这一小时的提问次数已达 {RATE_LIMIT[0]} 次，先给规则回答"
        else:
            try:
                answer, model = ai_answer(skill, question, ctx)
                if answer:
                    source, note = m, ""
                else:
                    _logger.info("assistant_fallback reason=refused")
                    note = "AI 拒绝了这个问题，改为规则回答"
            except Exception:  # network, auth, quota … the page must still answer
                # Provider errors (including class names) are untrusted text and
                # can echo prompts, credentials or URLs. Do not format or return them.
                _logger.warning("assistant_fallback reason=model_error")
                note = "AI 暂时不可用，改为规则回答"
    if not answer:
        answer = rules_answer(skill, question, ctx)
    # Free-form questions, page labels and provider failures can contain personal
    # data. Keep only bounded operational metadata in durable audit storage.
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="assistant_ask", target_table="assistant",
                    target_id=skill, detail=f"source={source}; question_chars={len(question)}; has_context={bool(context)}"))
    db.commit()
    return {"skill": skill, "source": source, "model": model, "note": note, "answer": answer, "disclaimer": DISCLAIMER}
