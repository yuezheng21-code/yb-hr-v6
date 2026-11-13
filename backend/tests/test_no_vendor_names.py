"""阶段 0 第四轮（复查 R3-M6 / R3-P10）：代码、注释、测试和文档里不写模型或厂商的产品名，复核者一律写「外部复核者」。

扫 backend/、wms/、frontend/src 和 docs/ 下的源码和文档（.py .js .jsx .ts .tsx .mjs .html .css .json .md），按大小写找
产品名（例如 issue #128 的复核者名字写进了测试的文档字符串）。只有 AI 供应商接入本身必须写供应商的名字：供应商抽象层、
助手和翻译调用它的地方、它的设置界面、这些代码的测试和配置说明，见 PROVIDER_FILES。别的文件里个别必须保留的行写在
ALLOWED_LINES，按行里的原文放行，不按整份文件放行。本测试文件自己只放查找用的名字表。

在 HEAD 33382e9 上失败（backend/tests/test_p0r3_billing_lane.py 第 8 行「issue #128（…）」写了复核者的名字），计费线把它改成
「外部复核者」以后通过。"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ROOTS = ("backend", "wms", "frontend/src", "docs")
EXTENSIONS = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".html", ".css", ".json", ".md"}
SKIP_DIRS = {"node_modules", "__pycache__", "dist", "build", "venv"}
SELF = "backend/tests/test_no_vendor_names.py"

# product names as written in prose (case-sensitive, so the lower-case provider keys of the integration such as
# "openai" in an API path do not count), plus model ids as they appear in code (gpt-4o, claude-…, gemini-2.5-…)
NAMES = re.compile(
    r"(?<![A-Za-z])(?:ChatGPT|OpenAI|Anthropic|Claude|Gemini|Grok|Groq|Copilot|DeepSeek|Mistral|Llama|Qwen|Perplexity)(?![a-z])"
    r"|(?<![A-Za-z])GPT-?\d|(?<![A-Za-z])(?:Opus|Sonnet|Haiku) \d"
    r"|(?<![A-Za-z0-9])(?:chatgpt|gpt-\d|claude-[a-z0-9]|gemini-\d)")

# the AI provider integration, which has to name the providers it talks to
PROVIDER_FILES = {
    "backend/services/ai_provider.py": "供应商抽象层",
    "backend/services/assistant.py": "助手：按供应商选模式",
    "backend/routers/ai_admin.py": "供应商密钥设置接口",
    "backend/tests/test_ai_provider.py": "供应商抽象层的测试",
    "backend/tests/test_ai_admin.py": "供应商密钥设置的测试",
    "backend/tests/test_assistant.py": "助手的测试",
    "backend/tests/test_i18n.py": "AI 批量翻译的测试",
    "wms/ext/ai_provider.py": "WMS 供应商抽象层",
    "wms/ext/ai_admin.py": "WMS 供应商密钥设置接口",
    "wms/ext/assistant.py": "WMS 助手：按供应商选模式",
    "wms/ext/i18n.py": "WMS AI 批量翻译",
    "wms/static/sys.js": "WMS 系统设置里的智能体模型（AI）设置界面",
    "wms/tests/test_ai_admin.py": "WMS 供应商密钥设置的测试",
    "wms/tests/test_assistant.py": "WMS 助手的测试",
    "wms/tests/test_i18n.py": "WMS AI 批量翻译的测试",
    "wms/tests/test_link_hardening.py": "WMS 供应商接口地址加固的测试",
    "wms/tests/test_platform.py": "WMS 各仓供应商密钥的测试",
    "wms/tests/test_link_ui_r11afix.py": "WMS 智能体模型设置界面的测试",
    "wms/tests/ui_harness.js": "WMS 设置界面测试的页面桩",
    "frontend/src/components/AiProviderBox.jsx": "HR 系统设置里的智能体模型（AI）设置界面",
    "frontend/src/components/Assistant.jsx": "HR 助手面板",
    "frontend/src/pages/admin/UiTranslations.jsx": "HR 界面翻译页：AI 供应商的配置提示",
    "docs/界面翻译与AI供应商说明.md": "AI 供应商配置说明",
    "docs/流程图与智能助手说明.md": "助手的 AI 模式配置说明",
}

# single lines outside the integration, allowed by their own text (a fixed line no longer needs its entry)
ALLOWED_LINES = {
    "backend/routers/knowledge.py": ['("ui_translation", "界面翻译与 AI 供应商说明"'],   # 知识库里指向供应商说明的那一条
    "wms/README.md": ["ANTHROPIC_API_KEY"],                                                # 助手 AI 模式的配置
    # 第四轮时已有、不在本线文件里的一处：开发会话写成了产品名。请文档负责人改成「开发会话」，再删掉这一条。
    "docs/工单与邮件信函设计.md": ["一次性交给开发会话（就是现在这种 "],
    # the German of the AI-provider settings, whose source files (AiProviderBox.jsx, UiTranslations.jsx, ai_provider.py) are
    # PROVIDER_FILES: the catalogue repeats their provider names
    "frontend/src/i18n/ui-office.json": ["GEMINI_API_KEY / ANTHROPIC_API_KEY", "Gemini 有免费额度", "Gemini hat ein kostenloses Kontingent",
                                         '"DeepSeek 深度求索"', '"de": "DeepSeek"', "OpenAI /chat/completions", "OpenAI 兼容接口",
                                         "OpenAI-kompatible Schnittstelle"],
}


def scanned_files():
    for top in ROOTS:
        base = ROOT / top
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            rel = path.relative_to(ROOT)
            if any(part in SKIP_DIRS or part.startswith(".") for part in rel.parts[:-1]):
                continue
            if path.is_file() and path.suffix in EXTENSIONS:
                yield rel.as_posix(), path


def findings():
    out = []
    for rel, path in scanned_files():
        if rel == SELF or rel in PROVIDER_FILES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        allowed = ALLOWED_LINES.get(rel, [])
        for n, line in enumerate(text.splitlines(), 1):
            hit = NAMES.search(line)
            if hit and not any(a in line for a in allowed):
                out.append(f"{rel}:{n}: {hit.group(0)} · {line.strip()[:120]}")
    return out


class NoVendorNamesTests(unittest.TestCase):
    def test_pattern_catches_names_and_not_plain_words(self):
        for text in ("issue #128（ChatGPT）", "用Claude回答", "OpenAI-compatible", "GPT-4o", "Gemini 2.5", "Grok 报的",
                     "Copilot", "model gpt-4o-mini", "claude-opus", "Sonnet 4", "DeepSeek"):
            self.assertTrue(NAMES.search(text), text)
        for text in ("issue #128（外部复核者）", "/api/v2/ai/admin/openai", "Ollama", "Claudette", "gpt-", "provider",
                     "opus", "chat-gpt-free-text", "AI 供应商"):
            self.assertFalse(NAMES.search(text), text)

    def test_allowlist_names_real_files(self):
        for rel in list(PROVIDER_FILES) + list(ALLOWED_LINES):
            self.assertTrue((ROOT / rel).is_file(), rel)

    def test_no_vendor_or_model_names_outside_the_provider_integration(self):
        self.assertTrue(any(True for _ in scanned_files()))
        hits = findings()
        self.assertEqual(hits, [], "模型或厂商名字（复核者请写「外部复核者」）：\n" + "\n".join(hits))


if __name__ == "__main__":
    unittest.main()
