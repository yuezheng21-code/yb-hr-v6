"""One door to the language model for the warehouse assistant and UI translator (same as backend/services/ai_provider.py).

Provider is chosen from the environment (no key in the database, ever):
  ASSISTANT_PROVIDER = gemini | anthropic   (optional; default: gemini when GEMINI_API_KEY is set, else anthropic when
                                             ANTHROPIC_API_KEY is set, else none)
  GEMINI_API_KEY   + GEMINI_MODEL (default gemini-2.5-flash — the free-tier model of Google AI Studio)
  ANTHROPIC_API_KEY + ASSISTANT_MODEL (default claude-opus-5-5) + ASSISTANT_EFFORT (low / medium / high)

Gemini is called over its REST API with httpx (no extra dependency); Anthropic through the official SDK.
Both return plain text. Nothing here retries blindly: a failed call raises and the callers fall back to rules.
"""
from __future__ import annotations

import json
import os
import re
from typing import Optional

import httpx

GEMINI_DEFAULT = "gemini-2.5-flash"
ANTHROPIC_DEFAULT = "claude-opus-5-5"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class ProviderError(RuntimeError):
    pass


class Refused(ProviderError):
    """The model declined (safety); callers answer from rules instead."""


def provider() -> tuple[Optional[str], str]:
    """(provider or None, reason when None)."""
    forced = (os.environ.get("ASSISTANT_PROVIDER") or "").strip().lower()
    has_gemini = bool(os.environ.get("GEMINI_API_KEY"))
    has_anthropic = bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
    if forced == "gemini":
        return ("gemini", "") if has_gemini else (None, "ASSISTANT_PROVIDER=gemini 但没有设置 GEMINI_API_KEY")
    if forced == "anthropic":
        return ("anthropic", "") if has_anthropic else (None, "ASSISTANT_PROVIDER=anthropic 但没有设置 ANTHROPIC_API_KEY")
    if has_gemini:
        return "gemini", ""
    if has_anthropic:
        return "anthropic", ""
    return None, "运行环境没有设置 GEMINI_API_KEY 或 ANTHROPIC_API_KEY；现在只给规则回答"


def model_name(p: Optional[str] = None) -> str:
    p = p or provider()[0]
    if p == "gemini":
        return os.environ.get("GEMINI_MODEL", GEMINI_DEFAULT)
    return os.environ.get("ASSISTANT_MODEL", ANTHROPIC_DEFAULT)


def complete(system: str, user: str, max_tokens: int = 2048, json_mode: bool = False, timeout: float = 60.0) -> tuple[str, str]:
    """Return (text, model). Raises ProviderError / Refused."""
    p, reason = provider()
    if p is None:
        raise ProviderError(reason)
    return _gemini(system, user, max_tokens, json_mode, timeout) if p == "gemini" else _anthropic(system, user, max_tokens, json_mode, timeout)


def _gemini(system: str, user: str, max_tokens: int, json_mode: bool, timeout: float) -> tuple[str, str]:
    model = model_name("gemini")
    body = {"systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": max_tokens,
                                 **({"responseMimeType": "application/json"} if json_mode else {})}}
    try:
        r = httpx.post(GEMINI_URL.format(model=model), params={"key": os.environ["GEMINI_API_KEY"]}, json=body, timeout=timeout)
    except httpx.HTTPError as exc:
        raise ProviderError(f"Gemini 网络错误：{type(exc).__name__}") from exc
    if r.status_code == 429:
        raise ProviderError("Gemini 免费额度暂时用完（429），稍后再试")
    if r.status_code >= 400:
        detail = ""
        try:
            detail = r.json().get("error", {}).get("message", "")[:200]
        except ValueError:
            pass
        raise ProviderError(f"Gemini {r.status_code} {detail}".strip())
    data = r.json()
    if data.get("promptFeedback", {}).get("blockReason"):
        raise Refused(data["promptFeedback"]["blockReason"])
    cands = data.get("candidates") or []
    if not cands:
        raise Refused("no candidates")
    if cands[0].get("finishReason") in ("SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT"):
        raise Refused(cands[0]["finishReason"])
    text = "".join(part.get("text", "") for part in cands[0].get("content", {}).get("parts", [])).strip()
    return text, data.get("modelVersion") or model


def _anthropic(system: str, user: str, max_tokens: int, json_mode: bool, timeout: float) -> tuple[str, str]:
    try:
        import anthropic
    except ImportError as exc:
        raise ProviderError("服务器没有安装 anthropic 包") from exc
    model = model_name("anthropic")
    effort = os.environ.get("ASSISTANT_EFFORT", "medium")
    client = anthropic.Anthropic(timeout=timeout, max_retries=1)
    if json_mode:
        user = user + "\n\n只输出 JSON，不要解释，不要 Markdown 代码块。"
    try:
        try:
            resp = client.beta.messages.create(model=model, max_tokens=max_tokens,
                                               system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                                               messages=[{"role": "user", "content": user}], output_config={"effort": effort},
                                               betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        except anthropic.BadRequestError:
            resp = client.messages.create(model=model, max_tokens=max_tokens, system=system,
                                          messages=[{"role": "user", "content": user}], output_config={"effort": effort})
    except anthropic.APIError as exc:
        raise ProviderError(f"Anthropic {type(exc).__name__}") from exc
    if resp.stop_reason == "refusal":
        raise Refused("refusal")
    text = "\n".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
    return text, getattr(resp, "model", model)


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.S)


def parse_json(text: str):
    """Models sometimes wrap JSON in a code fence; strip it before parsing."""
    cleaned = _FENCE.sub("", text.strip())
    start = cleaned.find("{") if cleaned.lstrip().startswith("{") else cleaned.find("[")
    if start > 0:
        cleaned = cleaned[start:]
    return json.loads(cleaned)


LANG_NAMES = {"zh": "简体中文", "en": "English", "de": "Deutsch", "ar": "العربية (Arabic)", "tr": "Türkçe", "pl": "Polski", "hu": "Magyar", "vi": "Tiếng Việt"}

TRANSLATE_SYSTEM = """You translate the user interface strings of a German labour-services and warehouse management system
(payroll, HR, logistics, German labour law terms). Rules:
- Translate from Simplified Chinese into the requested language. Keep it short, like UI text; same tone (imperative for buttons).
- Keep placeholders {0}, {1} … exactly; keep German legal terms and abbreviations as they are (AÜG, MiLoG, Zeitkonto, Minijob,
  DATEV, LODAS, GVP, § 3b, ASN, SKU, FBA, PDA, OMS, WMS, IBAN); keep numbers, units and symbols (€, %, ·, →, /).
- Arabic: formal Modern Standard Arabic; do not transliterate acronyms.
- Return ONLY a JSON object mapping each source string to its translation. No commentary."""


def translate_batch(texts: list[str], lang: str) -> tuple[dict[str, str], str]:
    """Translate up to ~80 UI strings in one call. Returns ({source: translation}, model)."""
    target = LANG_NAMES.get(lang, lang)
    user = f"Target language: {target}\n\nStrings (JSON array):\n{json.dumps(texts, ensure_ascii=False)}"
    text, model = complete(TRANSLATE_SYSTEM, user, max_tokens=8000, json_mode=True, timeout=120.0)
    try:
        data = parse_json(text)
    except (ValueError, json.JSONDecodeError) as exc:
        raise ProviderError("翻译结果不是有效的 JSON") from exc
    if isinstance(data, list):  # a model that answered with a parallel array
        data = {s: t for s, t in zip(texts, data) if isinstance(t, str)}
    out = {}
    for src, tr in (data or {}).items():
        if isinstance(tr, str) and tr.strip() and src in texts:
            out[src] = tr.strip()
    return out, model
