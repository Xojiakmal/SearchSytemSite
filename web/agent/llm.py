"""AI provayderlari: agent tsikli shu yerdagi umumiy interfeys orqali modelni chaqiradi.

* `OpenAICompatProvider` — OpenAI Chat Completions formati. Shu formatni qo'llaydigan har qanday xizmat:
  OpenAI, Google Gemini, DeepSeek, OpenRouter, Groq, Mistral, Qwen, lokal Ollama / LM Studio / vLLM.
* `ClaudeProvider` — Anthropic Claude (Messages API).

Har bir provayder suhbat tarixini o'z formatida saqlaydi; tsikl esa faqat `Turn` bilan ishlaydi.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from web.config import Settings


class AgentFailure(Exception):
    def __init__(self, code: str, message: str):
        self.code, self.message = code, message
        super().__init__(message)


@dataclass
class ToolCall:
    id: str
    name: str
    input: Any
    parse_error: str | None = None  # model buzilgan JSON yuborsa


@dataclass
class Turn:
    assistant_message: dict          # tarixga qo'shiladigan xabar (provayder formatida)
    stop: str                        # tool_use | end | max_tokens | refusal | pause
    texts: list[str] = field(default_factory=list)
    thinking: list[str] = field(default_factory=list)
    tool_calls: list[ToolCall] = field(default_factory=list)
    events: list[tuple[str, str, dict]] = field(default_factory=list)  # qo'shimcha UI qadamlari
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    request_id: str | None = None


# ====================================================================== OpenAI-mos
_KNOWN_HOSTS = {
    "api.openai.com": "OpenAI", "generativelanguage.googleapis.com": "Google Gemini", "api.deepseek.com": "DeepSeek",
    "openrouter.ai": "OpenRouter", "api.groq.com": "Groq", "api.mistral.ai": "Mistral", "api.x.ai": "xAI",
    "dashscope-intl.aliyuncs.com": "Qwen", "dashscope.aliyuncs.com": "Qwen", "api.together.xyz": "Together",
}


def _is_local(url: str | None) -> bool:
    host = (urlsplit(url).hostname or "") if url else ""
    return host in ("localhost", "127.0.0.1", "0.0.0.0", "host.docker.internal", "ollama") or host.endswith(".local")


class OpenAICompatProvider:
    name = "openai"

    def __init__(self, settings: Settings, client: Any | None = None):
        self.settings = settings
        self.model = settings.agent_model or ""
        self.base_url = settings.llm_base_url or os.environ.get("OPENAI_BASE_URL") or None
        self.api_key = settings.llm_api_key or os.environ.get("OPENAI_API_KEY") or None
        self._client = client

    @property
    def label(self) -> str:
        host = urlsplit(self.base_url).hostname if self.base_url else "api.openai.com"
        if _is_local(self.base_url):
            return "lokal model"
        return _KNOWN_HOSTS.get(host or "", host or "AI xizmati")

    @property
    def unavailable_reason(self) -> str | None:
        if not self.model:
            return "AI agent sozlanmagan: .env faylida AGENT_MODEL (model nomi) ko'rsatilmagan."
        if self._client is None and not self.api_key and not _is_local(self.base_url):
            return "AI agent sozlanmagan: .env faylida LLM_API_KEY (AI xizmati kaliti) ko'rsatilmagan."
        return None

    @property
    def client(self):
        if self._client is None:
            import openai

            self._client = openai.AsyncOpenAI(api_key=self.api_key or "not-needed", base_url=self.base_url,
                                              max_retries=3, timeout=300)
        return self._client

    @staticmethod
    def convert_tools(tools: list[dict]) -> list[dict]:
        return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                   "parameters": t["input_schema"]}} for t in tools]

    def user_message(self, text: str) -> dict:
        return {"role": "user", "content": text}

    def tool_results(self, results: list[tuple[str, str, bool]]) -> list[dict]:
        return [{"role": "tool", "tool_call_id": tid, "content": (f"ERROR: {content}" if is_error else content)}
                for tid, content, is_error in results]

    async def complete(self, system: str, messages: list[dict], tools: list[dict], state: dict) -> Turn:
        s = self.settings
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "tools": self.convert_tools(tools),
            "tool_choice": "auto",
        }
        if s.agent_temperature is not None:
            kwargs["temperature"] = s.agent_temperature
        if s.agent_reasoning_effort:
            kwargs["reasoning_effort"] = s.agent_reasoning_effort
        resp = await self.client.chat.completions.create(**kwargs)
        if not resp.choices:
            raise AgentFailure("AGENT_EMPTY", "AI xizmati bo'sh javob qaytardi. Qayta urinib ko'ring.")
        choice = resp.choices[0]
        m = choice.message
        calls: list[ToolCall] = []
        raw_calls: list[dict] = []
        for i, tc in enumerate(m.tool_calls or []):
            fn = getattr(tc, "function", None)
            if fn is None:
                continue
            tid = tc.id or f"call_{i}"
            args = fn.arguments or "{}"
            raw_calls.append({"id": tid, "type": "function", "function": {"name": fn.name, "arguments": args}})
            try:
                parsed = json.loads(args) if isinstance(args, str) else args
                calls.append(ToolCall(tid, fn.name, parsed if isinstance(parsed, dict) else {}))
            except json.JSONDecodeError:
                calls.append(ToolCall(tid, fn.name, {}, parse_error=args[:2000]))
        assistant: dict[str, Any] = {"role": "assistant", "content": m.content or ""}
        if raw_calls:
            assistant["tool_calls"] = raw_calls
        finish = choice.finish_reason
        if calls:
            stop = "max_tokens" if finish == "length" else "tool_use"
        elif finish == "content_filter" or getattr(m, "refusal", None):
            stop = "refusal"
        elif finish == "length":
            stop = "max_tokens"
        else:
            stop = "end"
        extra = getattr(m, "model_extra", None) or {}
        reasoning = extra.get("reasoning_content") or extra.get("reasoning")
        usage = resp.usage
        details = getattr(usage, "prompt_tokens_details", None) if usage else None
        return Turn(
            assistant_message=assistant, stop=stop, tool_calls=calls,
            texts=[m.content.strip()] if (m.content or "").strip() else [],
            thinking=[reasoning.strip()] if isinstance(reasoning, str) and reasoning.strip() else [],
            input_tokens=getattr(usage, "prompt_tokens", 0) or 0, output_tokens=getattr(usage, "completion_tokens", 0) or 0,
            cache_read_tokens=getattr(details, "cached_tokens", 0) or 0, request_id=getattr(resp, "id", None),
        )

    def map_error(self, e: Exception) -> AgentFailure | None:
        try:
            import openai
        except ImportError:  # pragma: no cover
            return None
        who = self.label
        msg = (getattr(e, "message", "") or str(e)).lower()
        if isinstance(e, openai.AuthenticationError):
            return AgentFailure("AGENT_AUTH", f"AI agent ishlamayapti: {who} kaliti noto'g'ri (LLM_API_KEY).")
        if isinstance(e, openai.PermissionDeniedError):
            return AgentFailure("AGENT_PERMISSION", f"AI agent ishlamayapti: {who} kalitida bu modelga ruxsat yo'q.")
        if isinstance(e, openai.NotFoundError):
            return AgentFailure("AGENT_MODEL", f"«{self.model}» modeli {who} da topilmadi — AGENT_MODEL ni tekshiring.")
        if isinstance(e, openai.RateLimitError):
            if "quota" in msg or "billing" in msg or "credit" in msg:
                return AgentFailure("AGENT_CREDITS", f"AI agent ishlamayapti: {who} hisobida mablag' (kvota) tugagan.")
            return AgentFailure("AGENT_RATE_LIMIT", f"AI agent hozir band ({who} limiti). Bir necha daqiqadan keyin qayta urinib ko'ring.")
        if isinstance(e, (openai.BadRequestError, openai.UnprocessableEntityError)):
            if "tool" in msg or "function" in msg:
                return AgentFailure("AGENT_NO_TOOLS", f"«{self.model}» modeli asboblarni (function calling) qo'llamaydi — "
                                                      "boshqa model tanlang.")
            if "context" in msg and ("length" in msg or "window" in msg):
                return AgentFailure("AGENT_CONTEXT", "Suhbat juda uzun bo'lib ketdi — yangi so'rov boshlang.")
            return AgentFailure("AGENT_BAD_REQUEST", "AI agent so'rovni bajara olmadi (noto'g'ri so'rov). Administratorga xabar bering.")
        if isinstance(e, openai.APITimeoutError):
            return AgentFailure("AGENT_TIMEOUT", f"{who} javob bermadi (vaqt tugadi). Qayta urinib ko'ring.")
        if isinstance(e, openai.APIConnectionError):
            hint = " Lokal model serveri ishlayaptimi?" if _is_local(self.base_url) else ""
            return AgentFailure("AGENT_NETWORK", f"{who} ga ulanib bo'lmadi (LLM_BASE_URL ni tekshiring).{hint}")
        if isinstance(e, openai.APIStatusError):
            return AgentFailure("AGENT_OVERLOADED", f"{who} vaqtincha ishlamayapti. Birozdan keyin qayta urinib ko'ring.")
        if isinstance(e, openai.OpenAIError):
            return AgentFailure("AGENT_CONFIG", "AI agent sozlanmagan: LLM_API_KEY / LLM_BASE_URL ni tekshiring.")
        return None


# ====================================================================== Claude (ixtiyoriy)
FALLBACK_BETA = "server-side-fallback-2026-07-01"
CLAUDE_DEFAULT_MODEL = "claude-opus-5-5"
WEB_SEARCH_TOOL = {"type": "web_search_20260318", "name": "web_search", "max_uses": 4}


def claude_credentials_present(settings: Settings) -> bool:
    """Kalit, token yoki `ant auth login` profili bormi (SDK aynan shularni o'qiydi)."""
    if settings.anthropic_api_key or settings.llm_api_key:
        return True
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    if os.environ.get("ANTHROPIC_PROFILE") or os.environ.get("ANTHROPIC_FEDERATION_RULE_ID"):
        return True
    cfg = Path(os.environ.get("ANTHROPIC_CONFIG_DIR") or Path.home() / ".config" / "anthropic")
    return cfg.exists() and any(cfg.rglob("*"))


def _dump(block: Any) -> dict:
    return block.model_dump(mode="json", exclude_none=True) if hasattr(block, "model_dump") else dict(block)


class ClaudeProvider:
    name = "anthropic"
    label = "Claude"
    MAX_TOKENS = 16000

    def __init__(self, settings: Settings, client: Any | None = None):
        self.settings = settings
        self.model = settings.agent_model or CLAUDE_DEFAULT_MODEL
        self._client = client

    @property
    def unavailable_reason(self) -> str | None:
        if self._client is None and not claude_credentials_present(self.settings):
            return "AI agent sozlanmagan: .env faylida LLM_API_KEY (Claude kaliti) ko'rsatilmagan."
        return None

    @property
    def client(self):
        if self._client is None:
            import anthropic

            key = self.settings.anthropic_api_key or self.settings.llm_api_key or None
            try:
                self._client = anthropic.AsyncAnthropic(api_key=key, max_retries=3, timeout=300) if key \
                    else anthropic.AsyncAnthropic(max_retries=3, timeout=300)
            except anthropic.AnthropicError as e:
                raise AgentFailure("AGENT_CONFIG", "AI agent sozlanmagan: Claude kaliti topilmadi.") from e
        return self._client

    def user_message(self, text: str) -> dict:
        return {"role": "user", "content": text}

    def tool_results(self, results: list[tuple[str, str, bool]]) -> list[dict]:
        blocks = [{"type": "tool_result", "tool_use_id": tid, "content": content, **({"is_error": True} if err else {})}
                  for tid, content, err in results]
        return [{"role": "user", "content": blocks}]

    async def complete(self, system: str, messages: list[dict], tools: list[dict], state: dict) -> Turn:
        s = self.settings
        all_tools = list(tools) + ([dict(WEB_SEARCH_TOOL)] if s.agent_web_search else [])
        kwargs: dict[str, Any] = dict(
            model=self.model, max_tokens=self.MAX_TOKENS, system=system, tools=all_tools, messages=messages,
            thinking={"type": "adaptive", "display": "summarized"},
            output_config={"effort": s.agent_effort},
            cache_control={"type": "ephemeral"},
        )
        if state.get("container_id"):
            kwargs["container"] = state["container_id"]
        if s.agent_fallbacks:
            resp = await self.client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **kwargs)
        else:
            resp = await self.client.messages.create(**kwargs)
        container = getattr(resp, "container", None)
        if container is not None and getattr(container, "id", None):
            state["container_id"] = container.id

        turn = Turn(assistant_message={"role": "assistant", "content": [_dump(b) for b in resp.content]}, stop="end",
                    input_tokens=resp.usage.input_tokens or 0, output_tokens=resp.usage.output_tokens or 0,
                    cache_read_tokens=getattr(resp.usage, "cache_read_input_tokens", 0) or 0,
                    request_id=getattr(resp, "_request_id", None))
        for b in resp.content:
            t = getattr(b, "type", None)
            if t == "thinking" and (getattr(b, "thinking", "") or "").strip():
                turn.thinking.append(b.thinking.strip())
            elif t == "text" and (b.text or "").strip():
                turn.texts.append(b.text.strip())
            elif t == "tool_use":
                turn.tool_calls.append(ToolCall(b.id, b.name, b.input))
            elif t == "server_tool_use":
                inp = getattr(b, "input", None)
                q = inp.get("query") if isinstance(inp, dict) else None
                turn.events.append(("tool", f"🌐 Internetda qidirilmoqda: «{q}»" if q else f"🌐 {b.name}", {"tool": b.name}))
            elif t == "web_search_tool_result" and isinstance(getattr(b, "content", None), list):
                links = [{"title": getattr(r, "title", ""), "url": getattr(r, "url", "")} for r in b.content[:6]]
                turn.events.append(("web", f"🌐 {len(b.content)} ta sahifa topildi", {"links": links}))
        turn.stop = {"refusal": "refusal", "pause_turn": "pause", "max_tokens": "max_tokens"}.get(resp.stop_reason) or (
            "tool_use" if turn.tool_calls else "end")
        return turn

    def map_error(self, e: Exception) -> AgentFailure | None:
        import anthropic

        if isinstance(e, anthropic.AuthenticationError):
            return AgentFailure("AGENT_AUTH", "AI agent ishlamayapti: Claude API kaliti noto'g'ri yoki muddati tugagan.")
        if isinstance(e, anthropic.PermissionDeniedError):
            return AgentFailure("AGENT_PERMISSION", "AI agent ishlamayapti: Claude API kalitida bu modelga ruxsat yo'q.")
        if isinstance(e, anthropic.RateLimitError):
            return AgentFailure("AGENT_RATE_LIMIT", "AI agent hozir band (Claude API limiti). Bir necha daqiqadan keyin qayta urinib ko'ring.")
        if isinstance(e, anthropic.BadRequestError):
            msg = getattr(e, "message", "") or str(e)
            if "credit balance" in msg.lower():
                return AgentFailure("AGENT_CREDITS", "AI agent ishlamayapti: Claude API hisobida kredit tugagan.")
            return AgentFailure("AGENT_BAD_REQUEST", "AI agent so'rovni bajara olmadi (noto'g'ri so'rov). Administratorga xabar bering.")
        if isinstance(e, anthropic.APIStatusError):
            return AgentFailure("AGENT_OVERLOADED", "Claude xizmati vaqtincha ishlamayapti. Birozdan keyin qayta urinib ko'ring.")
        if isinstance(e, anthropic.APIConnectionError):
            return AgentFailure("AGENT_NETWORK", "Claude xizmatiga ulanib bo'lmadi (tarmoq xatosi).")
        if isinstance(e, anthropic.AnthropicError):
            return AgentFailure("AGENT_CONFIG", "AI agent sozlanmagan: Claude kaliti o'rnatilmagan.")
        return None


def make_provider(settings: Settings, client: Any | None = None):
    if settings.agent_provider == "anthropic":
        return ClaudeProvider(settings, client)
    return OpenAICompatProvider(settings, client)
