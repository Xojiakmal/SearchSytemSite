"""AI agent tsikli (provayderdan mustaqil: OpenAI-mos API yoki Claude).

Qo'lda yozilgan tsikl: har bir qadam (fikr, asbob chaqiruvi, natija) bazaga yoziladi va brauzerga
SSE orqali jonli uzatiladi; bir vaqtda ishlaydigan agentlar soni semafor bilan cheklanadi.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from web import db
from web.agent.llm import AgentFailure, ToolCall, make_provider
from web.agent.prompts import SYSTEM_PROMPT, build_user_message
from web.agent.tools import Toolbox, ToolOutcome, tool_definitions
from web.bot_client import BotClient
from web.config import Settings, get_settings
from web.errors import WebError
from web.logging_setup import log_agent_event

log = logging.getLogger(__name__)

MAX_PAUSE_RESUMES = 5
MAX_NUDGES = 2  # zaif modellar asbob o'rniga matn yozsa, eslatma soni
__all__ = ["AgentService", "AgentFailure"]


class AgentService:
    def __init__(self, bot: BotClient, settings: Settings | None = None, client: Any | None = None, provider: Any | None = None):
        self.settings = settings or get_settings()
        self.bot = bot
        self.provider = provider or make_provider(self.settings, client)
        self._sem = asyncio.Semaphore(max(1, self.settings.agent_concurrency))
        self.tasks: dict[str, asyncio.Task] = {}

    # ------------------------------------------------------------ holat
    @property
    def unavailable_reason(self) -> str | None:
        if not self.settings.agent_enabled:
            return "AI agent o'chirilgan (AGENT_ENABLED=false)."
        return self.provider.unavailable_reason

    @property
    def available(self) -> bool:
        return self.unavailable_reason is None

    @property
    def model_id(self) -> str:
        return f"{self.provider.name}:{self.provider.model}"

    def describe(self) -> dict:
        return {"provider": self.provider.name, "service": self.provider.label, "model": self.provider.model,
                "configured": self.available, "reason": self.unavailable_reason}

    @property
    def active(self) -> int:
        return sum(1 for t in self.tasks.values() if not t.done())

    # ------------------------------------------------------------ boshqaruv
    def start(self, run_id: str, followup: str | None = None) -> None:
        task = asyncio.create_task(self._guarded(run_id, followup), name=f"agent-{run_id}")
        self.tasks[run_id] = task
        task.add_done_callback(lambda _t: self.tasks.pop(run_id, None))

    def cancel(self, run_id: str) -> bool:
        task = self.tasks.get(run_id)
        if task and not task.done():
            task.cancel()
            return True
        return False

    async def shutdown(self) -> None:
        for t in list(self.tasks.values()):
            t.cancel()
        if self.tasks:
            await asyncio.gather(*self.tasks.values(), return_exceptions=True)

    async def _guarded(self, run_id: str, followup: str | None) -> None:
        started = time.monotonic()
        emit = self._emitter(run_id)
        try:
            if self._sem.locked():
                emit("status", "⏳ Navbatda: boshqa so'rovlar bajarilmoqda…")
            async with self._sem:
                db.update_run(run_id, status="running", started_at=db.utcnow(), error_code=None, error_message=None)
                emit("status", f"🤖 Agent ishga tushdi ({self.provider.label})")
                await asyncio.wait_for(self._execute(run_id, followup, emit), timeout=self.settings.agent_timeout_seconds)
            db.update_run(run_id, status="done", finished_at=db.utcnow(), duration_ms=int((time.monotonic() - started) * 1000))
            emit("done", "✅ Tayyor")
            log_agent_event(run_id, "run_done", seconds=round(time.monotonic() - started, 1))
        except asyncio.CancelledError:
            db.update_run(run_id, status="cancelled", finished_at=db.utcnow(), error_code="CANCELLED",
                          error_message="Foydalanuvchi to'xtatdi.", duration_ms=int((time.monotonic() - started) * 1000))
            emit("error", "⏹ To'xtatildi", {"code": "CANCELLED", "message": "Foydalanuvchi to'xtatdi."})
            log_agent_event(run_id, "run_cancelled")
        except (asyncio.TimeoutError, TimeoutError):
            self._fail(run_id, started, emit, AgentFailure(
                "AGENT_TIMEOUT", f"Agent {self.settings.agent_timeout_seconds // 60} daqiqada ishni tugata olmadi. "
                                 "So'rovni aniqroq yozib qayta urinib ko'ring."))
        except AgentFailure as f:
            self._fail(run_id, started, emit, f)
        except WebError as e:
            self._fail(run_id, started, emit, AgentFailure(e.code, e.message))
        except Exception as e:  # noqa: BLE001
            mapped = self.provider.map_error(e)
            if mapped is None:
                log.exception("Agent %s: kutilmagan xato", run_id)
                mapped = AgentFailure("AGENT_INTERNAL", "AI agentda kutilmagan xatolik yuz berdi.")
            else:
                log.warning("Agent %s: AI xizmati xatosi: %s", run_id, e)
            self._fail(run_id, started, emit, mapped)

    def _fail(self, run_id: str, started: float, emit, f: AgentFailure) -> None:
        db.update_run(run_id, status="failed", finished_at=db.utcnow(), error_code=f.code, error_message=f.message,
                      duration_ms=int((time.monotonic() - started) * 1000))
        emit("error", f"❌ {f.message}", {"code": f.code, "message": f.message})
        log_agent_event(run_id, "run_failed", code=f.code, message=f.message)
        log.warning("Agent %s muvaffaqiyatsiz: %s %s", run_id, f.code, f.message)

    @staticmethod
    def _emitter(run_id: str):
        def emit(kind: str, title: str = "", data: dict | None = None) -> None:
            try:
                db.add_step(run_id, kind, title, data)
            except Exception:  # pragma: no cover
                log.exception("Qadamni yozib bo'lmadi")
            if kind in ("tool", "clip", "videos", "error"):
                log_agent_event(run_id, f"step_{kind}", title=title)
        return emit

    # ------------------------------------------------------------ asosiy tsikl
    async def _execute(self, run_id: str, followup: str | None, emit) -> None:
        s = self.settings
        p = self.provider
        run = db.get_run(run_id)
        if run is None:
            raise AgentFailure("NOT_FOUND", "Sessiya topilmadi.")
        if not self.available:
            raise AgentFailure("AGENT_CONFIG", self.unavailable_reason or "AI agent sozlanmagan.")

        prev = run.results or {}
        box = Toolbox(bot=self.bot, settings=s, mode=run.mode, emit=emit,
                      clips=list(prev.get("clips") or []), candidates=dict(prev.get("candidates") or {}),
                      report=prev.get("report"))
        messages: list[dict] = list(run.messages or [])
        if messages and (run.options or {}).get("provider", "anthropic") != p.name:
            raise AgentFailure("NOT_RESUMABLE", "Bu suhbat boshqa AI xizmati bilan boshlangan — yangi so'rov yuboring.")
        if not messages:
            messages.append(p.user_message(build_user_message(
                run.prompt, mode=run.mode, options=run.options or {}, max_clips=s.agent_max_clips,
                max_clip_seconds=s.agent_max_clip_seconds)))
        elif followup:
            messages.append(p.user_message(followup))
        tools = tool_definitions(run.mode, s)
        state: dict[str, Any] = {"container_id": run.container_id}
        nudges = 0
        final_text: list[str] = []
        pauses = 0

        def persist(summary: str | None = None) -> None:
            results = {"clips": box.clips, "candidates": box.candidates, "report": box.report}
            fields: dict[str, Any] = {"messages": messages, "results": results, "container_id": state.get("container_id")}
            if summary is not None:
                fields["summary"] = summary
            db.update_run(run_id, **fields)

        for turn_no in range(1, s.agent_max_turns + 1):
            t0 = time.monotonic()
            try:
                turn = await p.complete(SYSTEM_PROMPT, messages, tools, state)
            except AgentFailure:
                raise
            except Exception as e:  # noqa: BLE001
                mapped = p.map_error(e)
                if mapped is None:
                    raise
                log.warning("AI xizmati xatosi (%s): %s", run_id, e)
                raise mapped from e
            db.add_usage(run_id, turns=1, input_tokens=turn.input_tokens, output_tokens=turn.output_tokens,
                         cache_read_tokens=turn.cache_read_tokens)
            log_agent_event(run_id, "model_turn", turn=turn_no, stop=turn.stop, provider=p.name, model=p.model,
                            seconds=round(time.monotonic() - t0, 2), input_tokens=turn.input_tokens,
                            output_tokens=turn.output_tokens, request_id=turn.request_id)

            messages.append(turn.assistant_message)
            for th in turn.thinking:
                emit("thinking", th[:2000])
            for kind, title, data in turn.events:
                emit(kind, title, data)

            if turn.stop == "refusal":
                persist()
                raise AgentFailure("AGENT_REFUSED", "AI agent bu so'rovni bajarishdan bosh tortdi. So'rovni boshqacha yozib ko'ring.")
            if turn.stop == "pause":
                pauses += 1
                if pauses > MAX_PAUSE_RESUMES:
                    raise AgentFailure("AGENT_STUCK", "Agent internet qidiruvida to'xtab qoldi. Qayta urinib ko'ring.")
                persist()
                continue

            calls = turn.tool_calls
            if calls and turn.texts:
                emit("text", "\n\n".join(turn.texts))
            if not calls:
                final_text = turn.texts or final_text
                note = self._nudge(run.mode, box)
                if note and nudges < MAX_NUDGES:
                    nudges += 1
                    messages.append(p.user_message(note))
                    persist()
                    continue
                break

            if turn.stop == "max_tokens":
                outcomes = [ToolOutcome("Your response was cut off before this call was complete. "
                                        "Call it again with shorter input.", True) for _ in calls]
            else:
                outcomes = await asyncio.gather(*(self._run_tool(run_id, box, c) for c in calls))
            db.add_usage(run_id, tool_calls=len(calls))
            messages.extend(p.tool_results([(c.id, o.content, o.is_error) for c, o in zip(calls, outcomes)]))
            persist()
        else:
            if box.report is None and not box.clips:
                persist()
                raise AgentFailure("AGENT_MAX_TURNS", "Agent qadamlar chegarasiga yetdi, lekin natija topa olmadi. "
                                                      "So'rovni aniqroq yozib ko'ring.")
            emit("status", "⚠️ Qadamlar chegarasiga yetildi — topilgan natijalar ko'rsatilmoqda")

        summary = "\n\n".join(final_text).strip() or ((box.report or {}).get("summary") or "")
        persist(summary)
        if summary:
            emit("final", summary, {"text": summary})

    @staticmethod
    def _nudge(mode: str, box: Toolbox) -> str | None:
        """Model natijani asbob o'rniga matn bilan yozib qo'ysa — nima qilish kerakligini aniq eslatamiz."""
        if box.report is not None or (not box.candidates and not box.clips):
            return None  # model xulosa qilgan (kesmaslikka qaror qilgan bo'lishi ham mumkin)
        if mode == "auto" and not box.clips:
            return ("(Website note) You wrote the answer as text, but nothing was cut yet. Do not reply with text or JSON: "
                    "call the create_clip tool now for each segment you chose (url, start, end in seconds), "
                    "then call report_results, then finish with one short sentence in Uzbek.")
        return ("(Website note) Do not reply with text or JSON: call the report_results tool with your findings "
                "so the website can show the result cards, then finish with one short sentence in Uzbek.")

    async def _run_tool(self, run_id: str, box: Toolbox, call: ToolCall) -> ToolOutcome:
        t0 = time.monotonic()
        if call.parse_error is not None:
            outcome = ToolOutcome(json.dumps({"INVALID_JSON": call.parse_error}, ensure_ascii=False), True)
        else:
            outcome = await box.run(call.name, call.input)
        log_agent_event(run_id, "tool_call", tool=call.name, ok=not outcome.is_error,
                        seconds=round(time.monotonic() - t0, 2),
                        error=outcome.content[:300] if outcome.is_error else None)
        if outcome.is_error:
            box.emit("tool_error", f"⚠️ {call.name}: xato", {"tool": call.name, "error": outcome.content[:1000]})
        return outcome
