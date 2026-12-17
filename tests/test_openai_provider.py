"""OpenAI-mos provayder (OpenAI, Gemini, DeepSeek, OpenRouter, Ollama, ...) bilan agent tsikli."""

import json

import httpx2 as httpx
import openai
import pytest

from web import db
from web.agent.llm import OpenAICompatProvider
from web.agent.runner import AgentService


def completion(content=None, tool_calls=None, finish="tool_calls", **extra_msg):
    message = {"role": "assistant", "content": content, **extra_msg}
    if tool_calls:
        message["tool_calls"] = [{"id": tid, "type": "function", "function": {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args)}}
                                 for tid, name, args in tool_calls]
    return {"id": "chatcmpl-1", "object": "chat.completion", "created": 1, "model": "test-model",
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 200, "completion_tokens": 30, "total_tokens": 230,
                      "prompt_tokens_details": {"cached_tokens": 50}}}


class FakeOpenAI:
    """Haqiqiy `openai.AsyncOpenAI` — faqat HTTP soxta (MockTransport)."""

    def __init__(self, script):
        self.script = list(script)
        self.requests: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions")
        self.requests.append(json.loads(request.content))
        item = self.script.pop(0)
        if isinstance(item, httpx.Response):
            return item
        return httpx.Response(200, json=item)

    def client(self):
        return openai.AsyncOpenAI(api_key="sk-test", base_url="https://llm.test/v1", max_retries=0,
                                  http_client=openai.DefaultAsyncHttpxClient(transport=httpx.MockTransport(self.handler)))


@pytest.fixture
def oa_settings(settings):
    return settings.model_copy(update={"agent_provider": "openai", "agent_model": "test-model",
                                       "llm_api_key": "sk-test", "llm_base_url": "https://llm.test/v1"})


HAPPY = [
    completion(tool_calls=[("c1", "search_videos", {"topic": "kran almashtirish", "languages": ["uz", "ru"]})],
               reasoning_content="Avval qidiraman"),
    completion("Eng yaxshisini tekshiraman.", [("c2", "get_video_details", {"url": "https://www.youtube.com/watch?v=aaa"}),
                                               ("c3", "get_transcript", {"url": "https://www.youtube.com/watch?v=aaa", "start": 30})]),
    completion(tool_calls=[("c4", "create_clip", {"url": "https://www.youtube.com/watch?v=aaa", "start": 58, "end": 95,
                                                  "title": "Kranni almashtirish", "reason": "Shu yerda"})]),
    completion(tool_calls=[("c5", "report_results", {"summary": "Bitta mos video.", "items": [
        {"url": "https://www.youtube.com/watch?v=aaa", "title": "Kranni almashtirish", "why": "Aniq",
         "segments": [{"start": 58, "end": 95, "label": "Almashtirish"}]}]})]),
    completion("Tayyor: 0:58–1:35 qismini kesdim.", finish="stop"),
]


async def run_with(bot_client, oa_settings, script, mode="auto", prompt="Kran videosi"):
    fake = FakeOpenAI(script)
    svc = AgentService(bot_client, oa_settings, client=fake.client())
    run = db.create_run(prompt, mode=mode, options={"provider": "openai"}, client_key="ip:t", model=svc.model_id)
    await svc._guarded(run.id, None)
    return db.get_run(run.id), fake, db.steps_after(run.id), svc


async def test_openai_full_flow(bot_client, fake_bot, oa_settings):
    run, fake, steps, _ = await run_with(bot_client, oa_settings, HAPPY)
    assert run.status == "done", run.error_message
    assert run.summary == "Tayyor: 0:58–1:35 qismini kesdim."
    assert run.turns == 5 and run.tool_calls == 5 and run.input_tokens == 1000 and run.cache_read_tokens == 250
    assert run.results["clips"][0]["job_id"] == "j1" and run.results["report"]["summary"] == "Bitta mos video."
    assert any(c[1] == "/api/clips" for c in fake_bot.calls)

    first = fake.requests[0]
    assert first["model"] == "test-model" and first["tool_choice"] == "auto"
    assert first["messages"][0]["role"] == "system" and first["messages"][1]["role"] == "user"
    names = [t["function"]["name"] for t in first["tools"]]
    assert names == ["search_videos", "get_video_details", "get_transcript", "create_clip", "report_results"]  # web_search yo'q
    assert first["tools"][0]["type"] == "function" and first["tools"][0]["function"]["parameters"]["type"] == "object"

    # parallel chaqiruvlar: assistant xabaridagi tool_calls + har biriga alohida "tool" xabari
    third = fake.requests[2]["messages"]
    assert [m["role"] for m in third[-3:]] == ["assistant", "tool", "tool"]
    assert [m["tool_call_id"] for m in third[-2:]] == ["c2", "c3"]
    assert "Eski kranni yechamiz" in third[-1]["content"]
    kinds = [s.kind for s in steps]
    for k in ("thinking", "tool", "text", "clip", "results", "final", "done"):
        assert k in kinds, k


async def test_openai_bad_json_and_tool_error(bot_client, oa_settings):
    script = [
        completion(tool_calls=[("c1", "search_videos", '{"topic": "kran"')]),  # buzilgan JSON
        completion(tool_calls=[("c2", "create_clip", {"url": "https://www.youtube.com/watch?v=aaa", "start": 90, "end": 10})]),
        completion("Kechirasiz, topa olmadim.", finish="stop"),
    ]
    run, fake, _, _ = await run_with(bot_client, oa_settings, script)
    assert run.status == "done"
    second = fake.requests[1]["messages"][-1]
    assert second["role"] == "tool" and second["content"].startswith("ERROR:") and "INVALID_JSON" in second["content"]
    third = fake.requests[2]["messages"][-1]
    assert "INVALID_TIME_RANGE" in third["content"]


@pytest.mark.parametrize("status,body,code", [
    (401, {"error": {"message": "Incorrect API key"}}, "AGENT_AUTH"),
    (404, {"error": {"message": "model not found"}}, "AGENT_MODEL"),
    (429, {"error": {"message": "You exceeded your current quota"}}, "AGENT_CREDITS"),
    (429, {"error": {"message": "Rate limit reached"}}, "AGENT_RATE_LIMIT"),
    (400, {"error": {"message": "This model does not support tools"}}, "AGENT_NO_TOOLS"),
    (503, {"error": {"message": "overloaded"}}, "AGENT_OVERLOADED"),
])
async def test_openai_errors_mapped(bot_client, oa_settings, status, body, code):
    run, _, steps, _ = await run_with(bot_client, oa_settings, [httpx.Response(status, json=body)])
    assert run.status == "failed" and run.error_code == code, run.error_message
    assert steps[-1].kind == "error"


async def test_openai_refusal(bot_client, oa_settings):
    run, *_ = await run_with(bot_client, oa_settings, [completion(None, finish="content_filter")])
    assert run.status == "failed" and run.error_code == "AGENT_REFUSED"


def test_availability(settings):
    base = settings.model_copy(update={"agent_provider": "openai"})
    assert "AGENT_MODEL" in OpenAICompatProvider(base.model_copy(update={"agent_model": ""})).unavailable_reason
    no_key = base.model_copy(update={"agent_model": "gpt-x", "llm_api_key": None, "llm_base_url": None})
    assert "LLM_API_KEY" in OpenAICompatProvider(no_key).unavailable_reason
    local = no_key.model_copy(update={"llm_base_url": "http://localhost:11434/v1"})
    p = OpenAICompatProvider(local)
    assert p.unavailable_reason is None and p.label == "lokal model"  # Ollama kalitsiz
    gem = no_key.model_copy(update={"llm_api_key": "k", "llm_base_url": "https://generativelanguage.googleapis.com/v1beta/openai/"})
    assert OpenAICompatProvider(gem).label == "Google Gemini"


async def test_followup_from_other_provider_rejected(bot_client, oa_settings):
    svc = AgentService(bot_client, oa_settings, client=FakeOpenAI([]).client())
    run = db.create_run("x", mode="auto", options={"provider": "anthropic"}, client_key="ip:t", model="anthropic:c")
    db.update_run(run.id, messages=[{"role": "user", "content": "x"}])
    await svc._guarded(run.id, "davom et")
    assert db.get_run(run.id).error_code == "NOT_RESUMABLE"


async def test_weak_model_nudged_to_cut(bot_client, fake_bot, oa_settings):
    script = [
        completion(tool_calls=[("c1", "search_videos", {"topic": "kran"})]),
        completion('{"video_url": "https://www.youtube.com/watch?v=aaa", "clip_start": 60, "clip_end": 90}', finish="stop"),
        completion(tool_calls=[("c2", "create_clip", {"url": "https://www.youtube.com/watch?v=aaa", "start": 60, "end": 90})]),
        completion("Kesildi.", finish="stop"),  # report yo'q — ikkinchi eslatma
        completion(tool_calls=[("c3", "report_results", {"summary": "Bitta video.", "items": []})]),
        completion("Tayyor.", finish="stop"),
    ]
    run, fake, _, _ = await run_with(bot_client, oa_settings, script)
    assert run.status == "done" and run.summary == "Tayyor."
    assert len(run.results["clips"]) == 1 and run.results["report"]["summary"] == "Bitta video."
    assert "create_clip" in fake.requests[2]["messages"][-1]["content"]
    assert "report_results" in fake.requests[4]["messages"][-1]["content"]
