"""Agent tsikli: asboblar, xatolar, cheklovlar (soxta Claude + soxta bot)."""

import anthropic
import httpx2
import pytest

from web import db
from web.agent.runner import AgentService
from web.agent.tools import tool_definitions

from .conftest import FakeClaude, msg, tool_use


def new_run(mode="auto", prompt="Kranni almashtirish videosi, faqat almashtirish qismi"):
    return db.create_run(prompt, mode=mode, options={"languages": ["uz", "ru"]}, client_key="ip:test", model="claude-opus-5-5")


async def run_agent(bot_client, settings, script, mode="auto"):
    claude = FakeClaude(script)
    svc = AgentService(bot_client, settings, client=claude)
    run = new_run(mode)
    await svc._guarded(run.id, None)
    return db.get_run(run.id), claude, db.steps_after(run.id)


async def test_full_auto_flow(bot_client, fake_bot, settings, happy_script):
    run, claude, steps = await run_agent(bot_client, settings, happy_script)
    assert run.status == "done", run.error_message
    assert run.summary == "Tayyor: 0:58–1:35 qismini kesdim."
    assert run.turns == 5 and run.tool_calls == 5 and run.input_tokens == 500

    # bot to'g'ri chaqirildi; noto'g'ri til kodi (xx) tashlab yuborildi
    search_call = next(c for c in fake_bot.calls if c[1] == "/api/search")
    assert search_call[2] == {"topic": "kran almashtirish", "languages": ["uz", "ru"]}
    clip_call = next(c for c in fake_bot.calls if c[1] == "/api/clips")
    assert clip_call[2] == {"url": "https://www.youtube.com/watch?v=aaa", "start": 58.0, "end": 95.0}

    res = run.results
    assert res["clips"][0]["job_id"] == "j1" and res["clips"][0]["thumbnail"].startswith("https://")
    assert res["report"]["items"][0]["thumbnail"] == "https://i.ytimg.com/vi/aaa/hq.jpg"
    kinds = [s.kind for s in steps]
    for k in ("status", "thinking", "tool", "videos", "text", "clip", "results", "final", "done"):
        assert k in kinds, k

    # so'rov parametrlari: model, adaptive thinking, effort, fallbacks, kesh, asboblar
    first = claude.requests[0]
    assert first["model"] == "claude-opus-5-5" and first["thinking"]["type"] == "adaptive"
    assert first["output_config"] == {"effort": settings.agent_effort}
    assert first["fallbacks"] == "default" and first["betas"] == ["server-side-fallback-2026-07-01"]
    assert first["cache_control"] == {"type": "ephemeral"}
    names = [t.get("name") for t in first["tools"]]
    assert names == ["search_videos", "get_video_details", "get_transcript", "create_clip", "report_results", "web_search"]

    # parallel asboblar natijalari bitta user xabarida, id'lar mos
    third = claude.requests[2]["messages"]
    results_msg = third[-1]
    assert results_msg["role"] == "user" and [r["tool_use_id"] for r in results_msg["content"]] == ["t2", "t3"]
    assert "Eski kranni yechamiz" in results_msg["content"][1]["content"]
    # thinking bloki o'zgarishsiz qaytarildi
    assert claude.requests[1]["messages"][1]["content"][0] == {"type": "thinking", "thinking": "Avval qidiraman", "signature": "s1"}


async def test_find_mode_has_no_clip_tool(bot_client, fake_bot, settings):
    script = [
        msg([tool_use("t1", "create_clip", {"url": "https://www.youtube.com/watch?v=aaa", "start": 1, "end": 5, "title": "x"})]),
        msg([{"type": "text", "text": "Kesa olmayman, faqat topdim."}], stop_reason="end_turn"),
    ]
    run, claude, _ = await run_agent(bot_client, settings, script, mode="find")
    assert run.status == "done"
    assert "create_clip" not in [t.get("name") for t in claude.requests[0]["tools"]]
    tr = claude.requests[1]["messages"][-1]["content"][0]
    assert tr["is_error"] is True and not any(c[1] == "/api/clips" for c in fake_bot.calls)


async def test_tool_errors_are_returned_to_claude(bot_client, fake_bot, settings):
    script = [
        msg([tool_use("t1", "get_video_details", {"url": "https://www.youtube.com/watch?v=private1"}),
             tool_use("t2", "create_clip", {"url": "https://www.youtube.com/watch?v=aaa", "start": 10, "end": 9999, "title": "uzun"}),
             tool_use("t3", "search_videos", {"topic": "x"})]),  # topic juda qisqa — validatsiya xatosi
        msg([{"type": "text", "text": "Video yopiq ekan."}], stop_reason="end_turn"),
    ]
    run, claude, steps = await run_agent(bot_client, settings, script)
    assert run.status == "done"
    results = claude.requests[1]["messages"][-1]["content"]
    assert all(r.get("is_error") for r in results)
    assert "Video yopiq" in results[0]["content"] and "CLIP_TOO_LONG" in results[1]["content"]
    assert "INVALID_INPUT" in results[2]["content"]
    assert sum(1 for s in steps if s.kind == "tool_error") == 3


async def test_bot_down_during_tool(bot_client, fake_bot, settings):
    fake_bot.down = True
    script = [
        msg([tool_use("t1", "search_videos", {"topic": "santexnika"})]),
        msg([{"type": "text", "text": "Xizmat ishlamayapti."}], stop_reason="end_turn"),
    ]
    run, claude, _ = await run_agent(bot_client, settings, script)
    r = claude.requests[1]["messages"][-1]["content"][0]
    assert r["is_error"] and "BACKEND_UNAVAILABLE" in r["content"]
    assert run.status == "done"


async def test_clip_limit(bot_client, fake_bot, settings, monkeypatch):
    monkeypatch.setattr(settings, "agent_max_clips", 1)
    clip = {"url": "https://www.youtube.com/watch?v=aaa", "start": 1, "end": 5, "title": "x"}
    script = [
        msg([tool_use("t1", "create_clip", clip), tool_use("t2", "create_clip", {**clip, "start": 10, "end": 20})]),
        msg([{"type": "text", "text": "ok"}], stop_reason="end_turn"),
    ]
    run, claude, _ = await run_agent(bot_client, settings, script)
    results = claude.requests[1]["messages"][-1]["content"]
    assert not results[0].get("is_error") and results[1]["is_error"] and "CLIP_LIMIT" in results[1]["content"]
    assert len(run.results["clips"]) == 1


def _api_error(cls, status, message="err"):
    return cls(message, response=httpx2.Response(status, request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")), body=None)


@pytest.mark.parametrize("exc,code", [
    (lambda: _api_error(anthropic.AuthenticationError, 401), "AGENT_AUTH"),
    (lambda: _api_error(anthropic.RateLimitError, 429), "AGENT_RATE_LIMIT"),
    (lambda: _api_error(anthropic.BadRequestError, 400, "Your credit balance is too low"), "AGENT_CREDITS"),
    (lambda: _api_error(anthropic.InternalServerError, 529), "AGENT_OVERLOADED"),
])
async def test_api_errors_are_mapped(bot_client, settings, exc, code):
    run, _, steps = await run_agent(bot_client, settings, [exc()])
    assert run.status == "failed" and run.error_code == code
    assert steps[-1].kind == "error" and run.error_message


async def test_refusal(bot_client, settings):
    run, _, _ = await run_agent(bot_client, settings, [msg([], stop_reason="refusal")])
    assert run.status == "failed" and run.error_code == "AGENT_REFUSED"


async def test_nudge_to_report_and_pause_turn(bot_client, settings):
    script = [
        msg([{"type": "server_tool_use", "id": "srv1", "name": "web_search", "input": {"query": "kran"}}], stop_reason="pause_turn"),
        msg([tool_use("t1", "search_videos", {"topic": "kran almashtirish"})]),
        msg([{"type": "text", "text": "Mana videolar."}], stop_reason="end_turn"),
        msg([tool_use("t2", "report_results", {"summary": "s", "items": []})]),
        msg([{"type": "text", "text": "Yakun."}], stop_reason="end_turn"),
    ]
    run, claude, steps = await run_agent(bot_client, settings, script)
    assert run.status == "done" and run.results["report"] is not None
    # pause_turn: qo'shimcha user xabarisiz davom ettirildi
    assert claude.requests[1]["messages"][-1]["role"] == "assistant"
    assert "report_results" in claude.requests[3]["messages"][-1]["content"]
    assert any("Internetda qidirilmoqda" in s.title for s in steps)


async def test_max_turns(bot_client, settings, monkeypatch):
    monkeypatch.setattr(settings, "agent_max_turns", 2)
    script = [msg([tool_use(f"t{i}", "get_video_details", {"url": "https://www.youtube.com/watch?v=aaa"})]) for i in range(2)]
    run, _, _ = await run_agent(bot_client, settings, script)
    assert run.status == "failed" and run.error_code == "AGENT_MAX_TURNS"


async def test_followup_keeps_history(bot_client, settings, happy_script):
    claude = FakeClaude(happy_script + [
        msg([tool_use("t9", "create_clip", {"url": "https://www.youtube.com/watch?v=bbb", "start": 0, "end": 30, "title": "ikkinchi"})]),
        msg([{"type": "text", "text": "Ikkinchisini ham kesdim."}], stop_reason="end_turn"),
    ])
    svc = AgentService(bot_client, settings, client=claude)
    run = new_run()
    await svc._guarded(run.id, None)
    await svc._guarded(run.id, "ikkinchi videodan ham kes")
    run = db.get_run(run.id)
    assert run.status == "done" and run.summary == "Ikkinchisini ham kesdim."
    assert len(run.results["clips"]) == 2
    last_req = claude.requests[-1]["messages"]
    assert any(m["role"] == "user" and m["content"] == "ikkinchi videodan ham kes" for m in last_req)


def test_tool_definitions(settings, monkeypatch):
    monkeypatch.setattr(settings, "agent_web_search", False)
    names = [t["name"] for t in tool_definitions("find", settings)]
    assert names == ["search_videos", "get_video_details", "get_transcript", "report_results"]
    for t in tool_definitions("auto", settings):
        assert t["description"] and t["input_schema"]["type"] == "object"


async def test_search_limit_clamped(bot_client, fake_bot, settings):
    from web.agent.tools import Toolbox

    box = Toolbox(bot=bot_client, settings=settings, mode="auto", emit=lambda *a, **k: None)
    out = await box.run("search_videos", {"topic": "kran", "limit": 1})
    assert not out.is_error
    out = await box.run("search_videos", {"topic": "kran", "limit": "ko'p"})
    assert not out.is_error


async def test_languages_capped_at_three_and_social_platforms(bot_client, fake_bot, settings):
    from web.agent.tools import Toolbox

    box = Toolbox(bot=bot_client, settings=settings, mode="auto", emit=lambda *a, **k: None)
    out = await box.run("search_videos", {"topic": "kran", "languages": ["uz", "ru", "uz", "en", "tr", "de"],
                                          "platforms": ["instagram", "tiktok", "myspace"]})
    assert not out.is_error
    body = next(c for c in fake_bot.calls if c[1] == "/api/search")[2]
    assert body["languages"] == ["uz", "ru", "en"] and body["platforms"] == ["instagram", "tiktok"]


async def test_agent_queries_forwarded(bot_client, fake_bot, settings):
    from web.agent.tools import Toolbox

    box = Toolbox(bot=bot_client, settings=settings, mode="auto", emit=lambda *a, **k: None)
    out = await box.run("search_videos", {"topic": "kran", "queries": {"ru": "замена крана", "en": "replace faucet",
                                                                        "xx": "?", "uz": ""}})
    assert not out.is_error
    body = next(c for c in fake_bot.calls if c[1] == "/api/search")[2]
    assert body["queries"] == {"ru": "замена крана", "en": "replace faucet"}
    assert body["languages"] == ["ru", "en", "uz"]
