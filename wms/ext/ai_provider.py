"""One door to the language model for the warehouse assistant and UI translator (WMS copy of backend/services/ai_provider.py).

Where the key comes from (first match wins):
  1. What the admin entered in 系统设置 › 智能体模型. The host app hands those rows over through the module-level hook
     `config_loader` (HR: backend/services/ai_config.py installs it at import time; the WMS has its own copy of that
     service). The row marked active that has a key wins.
  2. The run-time environment, exactly as before: ASSISTANT_PROVIDER = gemini | anthropic | … (optional; forces one),
     GEMINI_API_KEY + GEMINI_MODEL, ANTHROPIC_API_KEY + ASSISTANT_MODEL + ASSISTANT_EFFORT, and the key_env of every
     other provider in PROVIDERS (OPENAI_API_KEY, DEEPSEEK_API_KEY …). Without ASSISTANT_PROVIDER the first provider in
     registry order that has a key is used, so the free Gemini tier still comes first.
  3. Nothing → provider() is None and the callers answer from rules.
A row that belongs to one warehouse of a shared deployment (tenant_id set) and has no key of its own uses the
environment key with the provider's registry address only: its base_url is ignored, so a warehouse admin can never
send the deployment's key to an address of their choosing (rows without tenant_id, e.g. HR's, are the default).

Three call families: Gemini over its REST API (httpx), Anthropic through the official SDK, and every OpenAI-compatible
/chat/completions endpoint (OpenAI, DeepSeek, 通义千问, 豆包, 混元, NVIDIA NIM, anything custom) with httpx.
All return plain text. Nothing here retries blindly: a failed call raises and the callers fall back to rules.
This file is self-contained (no imports from the host app) so the HR and WMS copies stay identical.
"""
from __future__ import annotations

import json
import os
import re
from typing import Callable, Optional

import httpx

GEMINI_DEFAULT = "gemini-2.5-flash"
ANTHROPIC_DEFAULT = "claude-opus-5-5"

# ── Provider registry (identical in HR and WMS) ───────────────────────────────
# family: gemini (REST generateContent) | anthropic (SDK) | openai (any /chat/completions-compatible endpoint)
# key_env / model_env: environment variables that may still supply the key / model (Railway › Variables)
# needs_model: the admin must type a model id (no sensible default)
PROVIDERS: dict[str, dict] = {
    "gemini": {"key": "gemini", "label": "Google Gemini", "family": "gemini",
               "base_url": "https://generativelanguage.googleapis.com/v1beta", "default_model": GEMINI_DEFAULT,
               "key_env": "GEMINI_API_KEY", "model_env": "GEMINI_MODEL",
               "help": "aistudio.google.com → Get API key；有免费额度", "free": True, "needs_model": False},
    "anthropic": {"key": "anthropic", "label": "Anthropic Claude", "family": "anthropic",
                  "base_url": "https://api.anthropic.com", "default_model": ANTHROPIC_DEFAULT,
                  "key_env": "ANTHROPIC_API_KEY", "model_env": "ASSISTANT_MODEL",
                  "help": "console.anthropic.com → API Keys；按量付费", "free": False, "needs_model": False},
    "openai": {"key": "openai", "label": "OpenAI ChatGPT", "family": "openai",
               "base_url": "https://api.openai.com/v1", "default_model": "gpt-4o-mini",
               "key_env": "OPENAI_API_KEY", "model_env": None,
               "help": "platform.openai.com → API keys；按量付费", "free": False, "needs_model": False},
    "deepseek": {"key": "deepseek", "label": "DeepSeek 深度求索", "family": "openai",
                 "base_url": "https://api.deepseek.com/v1", "default_model": "deepseek-chat",
                 "key_env": "DEEPSEEK_API_KEY", "model_env": None,
                 "help": "platform.deepseek.com；便宜", "free": False, "needs_model": False},
    "dashscope": {"key": "dashscope", "label": "阿里云 通义千问", "family": "openai",
                  "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "default_model": "qwen-plus",
                  "key_env": "DASHSCOPE_API_KEY", "model_env": None,
                  "help": "阿里云百炼 bailian.console.aliyun.com → API-KEY；新账号有免费额度", "free": True, "needs_model": False},
    "doubao": {"key": "doubao", "label": "字节 豆包（火山方舟）", "family": "openai",
               "base_url": "https://ark.cn-beijing.volces.com/api/v3", "default_model": "",
               "key_env": "ARK_API_KEY", "model_env": None,
               "help": "火山方舟 console.volcengine.com/ark → API Key；模型填方舟里的模型 ID 或接入点 ep-…", "free": False, "needs_model": True},
    "hunyuan": {"key": "hunyuan", "label": "腾讯 混元", "family": "openai",
                "base_url": "https://api.hunyuan.cloud.tencent.com/v1", "default_model": "hunyuan-turbos-latest",
                "key_env": "HUNYUAN_API_KEY", "model_env": None,
                "help": "腾讯云 console.cloud.tencent.com/hunyuan → API Key；hunyuan-lite 免费", "free": True, "needs_model": False},
    "nvidia": {"key": "nvidia", "label": "NVIDIA NIM", "family": "openai",
               "base_url": "https://integrate.api.nvidia.com/v1", "default_model": "meta/llama-3.3-70b-instruct",
               "key_env": "NVIDIA_API_KEY", "model_env": None,
               "help": "build.nvidia.com → Get API Key；有免费调用额度", "free": True, "needs_model": False},
    "custom": {"key": "custom", "label": "其他 OpenAI 兼容接口", "family": "openai",
               "base_url": "", "default_model": "",
               "key_env": None, "model_env": None,
               "help": "任何兼容 OpenAI /chat/completions 的服务：Groq、Moonshot/Kimi、智谱、Ollama 等；填 base_url 和模型", "free": False, "needs_model": True},
}

NO_KEY_REASON = ("没有可用的模型密钥：管理员可以在 系统设置 › 智能体模型 里粘贴密钥，"
                 "或在运行环境设置 GEMINI_API_KEY / ANTHROPIC_API_KEY；现在只给规则回答")

# The host app assigns a callable returning [{provider, model, base_url, api_key (decrypted), active, enabled}, …]
# (the admin's rows). None → environment only. Any exception inside it is treated as "no rows".
config_loader: Optional[Callable[[], list[dict]]] = None


class ProviderError(RuntimeError):
    pass


class Refused(ProviderError):
    """The model declined (safety); callers answer from rules instead."""


# ── Resolution ────────────────────────────────────────────────────────────────
def _configs() -> list[dict]:
    if config_loader is None:
        return []
    try:
        rows = config_loader() or []
    except Exception:
        return []
    return [r for r in rows if isinstance(r, dict) and r.get("provider") in PROVIDERS]


def _config_row(p: str) -> Optional[dict]:
    return next((r for r in _configs() if r.get("provider") == p), None)


def _db_active() -> Optional[dict]:
    return next((r for r in _configs() if r.get("active") and r.get("enabled", True) and r.get("api_key")), None)


def _env_key(p: str) -> str:
    env = PROVIDERS[p]["key_env"]
    key = os.environ.get(env, "") if env else ""
    if p == "anthropic" and not key:
        key = os.environ.get("ANTHROPIC_AUTH_TOKEN", "")
    return key or ""


def _env_provider() -> tuple[Optional[str], str]:
    forced = (os.environ.get("ASSISTANT_PROVIDER") or "").strip().lower()
    if forced:
        if forced not in PROVIDERS:
            return None, f"ASSISTANT_PROVIDER={forced} 不是已知的供应商（{', '.join(PROVIDERS)}）"
        if _env_key(forced):
            return forced, ""
        return None, f"ASSISTANT_PROVIDER={forced} 但没有设置 {PROVIDERS[forced]['key_env'] or '密钥（这个供应商只能在系统设置里填）'}"
    for key in PROVIDERS:
        if _env_key(key):
            return key, ""
    return None, NO_KEY_REASON


def provider() -> tuple[Optional[str], str]:
    """(provider or None, reason when None). The admin's active row beats the environment."""
    row = _db_active()
    if row:
        return row["provider"], ""
    return _env_provider()


def _resolve(p: Optional[str] = None) -> dict:
    """Key / model / base_url to use for provider p (default: the one provider() chose). Includes the api_key — never
    hand this dict to an API response; resolved() is the public, key-free view."""
    empty = {"provider": None, "label": None, "model": None, "base_url": None, "api_key": None, "source": None, "reason": ""}
    if p is None:
        p, reason = provider()
        if p is None:
            return {**empty, "reason": reason}
    if p not in PROVIDERS:
        return {**empty, "reason": f"未知的供应商 {p}"}
    entry = PROVIDERS[p]
    row = _config_row(p) or {}
    own_key = (row.get("api_key") or "").strip()
    source = "db" if own_key else ("env" if _env_key(p) else None)
    key = own_key or _env_key(p)
    model = (row.get("model") or "").strip() or (os.environ.get(entry["model_env"], "") if entry["model_env"] else "") or entry["default_model"]
    saved_base = (row.get("base_url") or "").strip()
    if row.get("tenant_id") and not own_key:
        # a warehouse's own row (shared deployment) without a key of its own borrows the deployment's key: that key only
        # ever goes to the provider's registry address, never to an address the warehouse typed in
        saved_base = ""
    base_url = (saved_base or entry["base_url"]).rstrip("/")
    reason = "" if key else f"{entry['label']} 没有密钥：在 系统设置 › 智能体模型 里粘贴并保存"
    return {"provider": p, "label": entry["label"], "model": model or None, "base_url": base_url or None, "api_key": key or None,
            "source": source, "reason": reason}


def resolved(p: Optional[str] = None) -> dict:
    """{provider, label, model, base_url, source: 'db' | 'env' | None, reason} — safe to return to the browser."""
    r = _resolve(p)
    return {k: r[k] for k in ("provider", "label", "model", "base_url", "source", "reason")}


def model_name(p: Optional[str] = None) -> str:
    r = _resolve(p)
    if r["model"]:
        return r["model"]
    return os.environ.get("GEMINI_MODEL", GEMINI_DEFAULT) if p == "gemini" else os.environ.get("ASSISTANT_MODEL", ANTHROPIC_DEFAULT)


def complete(system: str, user: str, max_tokens: int = 2048, json_mode: bool = False, timeout: float = 60.0,
             provider: Optional[str] = None) -> tuple[str, str]:
    """Return (text, model). Raises ProviderError / Refused. `provider` lets the admin test a provider that is not the
    active one; by default the resolved provider is used."""
    r = _resolve(provider)
    if r["provider"] is None or not r["api_key"]:
        raise ProviderError(r["reason"] or NO_KEY_REASON)
    if not r["base_url"]:
        raise ProviderError(f"{r['label']} 没有填接口地址（base_url）")
    if not r["model"]:
        raise ProviderError(f"{r['label']} 没有填模型 ID")
    family = PROVIDERS[r["provider"]]["family"]
    if family == "gemini":
        return _gemini(system, user, max_tokens, json_mode, timeout, r)
    if family == "anthropic":
        return _anthropic(system, user, max_tokens, json_mode, timeout, r)
    return _openai(system, user, max_tokens, json_mode, timeout, r)


def _error_detail(resp) -> str:
    try:
        data = resp.json()
    except ValueError:
        return (resp.text or "")[:200]
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict):
        return str(err.get("message") or err.get("msg") or "")[:200]
    if isinstance(err, str):
        return err[:200]
    if isinstance(data, dict):
        return str(data.get("message") or data.get("msg") or "")[:200]
    return ""


# ── Gemini (REST) ─────────────────────────────────────────────────────────────
def _gemini(system: str, user: str, max_tokens: int, json_mode: bool, timeout: float, r: dict) -> tuple[str, str]:
    model = r["model"]
    body = {"systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": max_tokens,
                                 **({"responseMimeType": "application/json"} if json_mode else {})}}
    try:
        resp = httpx.post(f"{r['base_url']}/models/{model}:generateContent", params={"key": r["api_key"]}, json=body, timeout=timeout)
    except httpx.HTTPError as exc:
        raise ProviderError(f"Gemini 网络错误：{type(exc).__name__}") from exc
    if resp.status_code in (401, 403):
        raise ProviderError("Gemini 密钥无效或没有权限")
    if resp.status_code == 429:
        raise ProviderError("Gemini 免费额度暂时用完（429），稍后再试")
    if resp.status_code >= 400:
        raise ProviderError(f"Gemini {resp.status_code} {_error_detail(resp)}".strip())
    data = resp.json()
    if data.get("promptFeedback", {}).get("blockReason"):
        raise Refused(data["promptFeedback"]["blockReason"])
    cands = data.get("candidates") or []
    if not cands:
        raise Refused("no candidates")
    if cands[0].get("finishReason") in ("SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT"):
        raise Refused(cands[0]["finishReason"])
    text = "".join(part.get("text", "") for part in cands[0].get("content", {}).get("parts", [])).strip()
    return text, data.get("modelVersion") or model


# ── Anthropic (SDK) ───────────────────────────────────────────────────────────
def _anthropic(system: str, user: str, max_tokens: int, json_mode: bool, timeout: float, r: dict) -> tuple[str, str]:
    try:
        import anthropic
    except ImportError as exc:
        raise ProviderError("服务器没有安装 anthropic 包") from exc
    model = r["model"]
    effort = os.environ.get("ASSISTANT_EFFORT", "medium")
    kw: dict = {}
    if r["source"] == "db" or os.environ.get("ANTHROPIC_API_KEY"):
        kw["api_key"] = r["api_key"]
    else:
        kw["auth_token"] = r["api_key"]          # ANTHROPIC_AUTH_TOKEN from the environment
    if r["base_url"] and r["base_url"] != PROVIDERS["anthropic"]["base_url"]:
        kw["base_url"] = r["base_url"]
    client = anthropic.Anthropic(timeout=timeout, max_retries=1, **kw)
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
        status = getattr(exc, "status_code", None)
        if status in (401, 403):
            raise ProviderError("Anthropic 密钥无效或没有权限") from exc
        if status == 429:
            raise ProviderError("Anthropic 额度或频率超限（429），稍后再试") from exc
        raise ProviderError(f"Anthropic {type(exc).__name__}") from exc
    if resp.stop_reason == "refusal":
        raise Refused("refusal")
    text = "\n".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
    return text, getattr(resp, "model", model)


# ── OpenAI-compatible /chat/completions (OpenAI, DeepSeek, 通义千问, 豆包, 混元, NVIDIA, custom) ──
def _openai(system: str, user: str, max_tokens: int, json_mode: bool, timeout: float, r: dict) -> tuple[str, str]:
    label, model = r["label"], r["model"]
    url = f"{r['base_url']}/chat/completions"
    headers = {"Authorization": f"Bearer {r['api_key']}", "Content-Type": "application/json"}
    if json_mode:
        user = user + "\n\n只输出 JSON，不要解释，不要 Markdown 代码块。"
    body: dict = {"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                  "temperature": 0.2, "max_tokens": max_tokens}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    try:
        resp = httpx.post(url, headers=headers, json=body, timeout=timeout)
        if json_mode and resp.status_code == 400:          # provider does not know response_format → once more without it
            body = {k: v for k, v in body.items() if k != "response_format"}
            resp = httpx.post(url, headers=headers, json=body, timeout=timeout)
    except httpx.HTTPError as exc:
        raise ProviderError(f"{label} 网络错误：{type(exc).__name__}") from exc
    if resp.status_code in (401, 403):
        raise ProviderError(f"{label}：密钥无效或没有权限")
    if resp.status_code == 429:
        raise ProviderError(f"{label}：额度或频率超限（429），稍后再试")
    if resp.status_code >= 400:
        raise ProviderError(f"{label} {resp.status_code} {_error_detail(resp)}".strip())
    try:
        data = resp.json()
    except ValueError as exc:
        raise ProviderError(f"{label} 返回的不是 JSON") from exc
    choices = data.get("choices") or []
    if not choices:
        raise Refused("no choices")
    first = choices[0] or {}
    if first.get("finish_reason") == "content_filter":
        raise Refused("content_filter")
    content = (first.get("message") or {}).get("content")
    if isinstance(content, list):                          # some gateways answer with content parts
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    text = (content or "").strip()
    return text, data.get("model") or model


# ── Shared helpers ────────────────────────────────────────────────────────────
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
