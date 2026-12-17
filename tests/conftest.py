"""Izolyatsiya qilingan test muhiti: vaqtinchalik SQLite, soxta bot API va soxta Claude klienti."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

import httpx
import pytest

_TMP = Path(tempfile.mkdtemp(prefix="web-tests-"))
os.environ.update({
    "ENVIRONMENT": "test",
    "DATA_DIR": str(_TMP / "data"),
    "WEB_DATABASE_URL": f"sqlite:///{_TMP / 'web.db'}",
    "ADMIN_TOKEN": "test-admin",
    "BOT_API_URL": "http://bot.test",
    "BOT_API_KEY": "svc-key",
    "BOT_ADMIN_TOKEN": "bot-admin",
    "AGENT_RATE_LIMIT_PER_HOUR": "1000",
    "AGENT_WEB_SEARCH": "true",
    "ANTHROPIC_API_KEY": "",
    "LLM_API_KEY": "",
    "LLM_BASE_URL": "",
    # asosiy testlar Claude provayderini tekshiradi; OpenAI-mos provayder — test_openai_provider.py
    "AGENT_PROVIDER": "anthropic",
    "AGENT_MODEL": "claude-opus-5-5",
})

from anthropic.types.beta import BetaMessage  # noqa: E402

from web import db  # noqa: E402
from web.config import get_settings  # noqa: E402

get_settings.cache_clear()


@pytest.fixture(scope="session", autouse=True)
def _db():
    db.init_db()
    yield
    db.reset_engine()
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture
def settings():
    return get_settings()


# ---------------------------------------------------------------- soxta bot API
VIDEOS = [
    {"rank": 1, "score": 0.91, "query_lang": "uz", "query": "kran", "video_id": 1, "platform": "youtube",
     "url": "https://www.youtube.com/watch?v=aaa", "title": "Kranni almashtirish", "channel": "Usta",
     "duration": 420, "views": 120000, "likes": 3000, "upload_date": "20250101", "height": 1080,
     "thumbnail": "https://i.ytimg.com/vi/aaa/hq.jpg"},
    {"rank": 2, "score": 0.7, "query_lang": "ru", "query": "замена крана", "video_id": 2, "platform": "youtube",
     "url": "https://www.youtube.com/watch?v=bbb", "title": "Замена крана", "channel": "Мастер",
     "duration": 900, "views": 50000, "likes": 800, "upload_date": "20240505", "height": 720, "thumbnail": None},
]


class FakeBot:
    def __init__(self):
        self.calls: list[tuple[str, str, Any]] = []
        self.jobs: dict[str, dict] = {}
        self.down = False
        self.search_status = "done"
        self.n = 0

    def job(self, job_id: str, **kw) -> dict:
        base = {"id": job_id, "kind": "clip", "status": "queued", "progress": 0, "source_url": "https://www.youtube.com/watch?v=aaa",
                "title": None, "range": "1:00-1:30", "download_url": None, "error": None}
        base.update(kw)
        return base

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else None
        self.calls.append((method, path, body or dict(request.url.params)))
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        assert request.headers.get("x-api-key") == "svc-key"
        if path == "/health":
            return httpx.Response(200, json={"status": "ok", "checks": {"database": {"ok": True}}})
        if path == "/api/search" and method == "POST":
            return httpx.Response(202, json={"id": "s1", "status": "queued"})
        if path == "/api/search/s1":
            if self.search_status == "failed":
                return httpx.Response(200, json={"id": "s1", "status": "failed", "error": {"code": "SEARCH_FAILED", "message": "Qidiruv amalga oshmadi."}})
            return httpx.Response(200, json={"id": "s1", "status": self.search_status, "results": VIDEOS})
        if path == "/api/videos/info":
            url = request.url.params["url"]
            if "private" in url:
                return httpx.Response(400, json={"error": {"code": "PRIVATE_VIDEO", "message": "Video yopiq (private).", "retryable": False}})
            return httpx.Response(200, json={"url": url, "title": "Kranni almashtirish", "platform": "youtube", "duration": 420,
                                              "duration_text": "7:00", "chapters": [{"start": 60, "end": 120, "title": "Almashtirish"}],
                                              "thumbnail": "https://i.ytimg.com/vi/aaa/hq.jpg", "description": "..."})
        if path == "/api/videos/transcript":
            return httpx.Response(200, json={"title": "Kranni almashtirish", "duration": 420, "language": "uz", "auto_generated": True,
                                              "truncated": False, "next_start": None, "text": "[1:00] Eski kranni yechamiz\n[1:20] Yangisini qo'yamiz"})
        if path == "/api/clips" and method == "POST":
            if body.get("url", "").endswith("bad"):
                return httpx.Response(400, json={"error": {"code": "RANGE_OUT_OF_BOUNDS", "message": "Boshlanish vaqti video davomiyligidan katta."}})
            self.n += 1
            jid = f"j{self.n}"
            self.jobs[jid] = self.job(jid, source_url=body["url"])
            return httpx.Response(202, json={"jobs": [self.jobs[jid]]})
        if path == "/api/downloads" and method == "POST":
            self.jobs["full1"] = self.job("full1", kind="full", range=None)
            return httpx.Response(202, json={"jobs": [self.jobs["full1"]]})
        if path.startswith("/api/jobs/"):
            jid = path.rsplit("/", 1)[1]
            if jid not in self.jobs:
                return httpx.Response(404, json={"detail": "Vazifa topilmadi"})
            return httpx.Response(200, json=self.jobs[jid])
        if path == "/files/tok123":
            return httpx.Response(200, content=b"MP4DATA" * 100, headers={"content-type": "video/mp4",
                                                                         "content-disposition": 'attachment; filename="clip.mp4"'})
        if path == "/files/old":
            return httpx.Response(410, json={"detail": "Fayl muddati tugagan"})
        if path == "/api/admin/stats":
            assert request.headers.get("authorization") == "Bearer bot-admin"
            return httpx.Response(200, json={"stats": {"jobs_active": 1}, "queues": {"search": 0, "media": 2}, "system": {}, "history": []})
        if path == "/api/admin/events":
            return httpx.Response(200, json=[{"ts": "2026-12-17T10:00:00+00:00", "level": "info", "kind": "job_done", "message": "ok"}])
        return httpx.Response(404, json={"detail": "not found"})


@pytest.fixture
def fake_bot():
    return FakeBot()


@pytest.fixture
def bot_client(fake_bot):
    from web.bot_client import BotClient

    return BotClient("http://bot.test", api_key="svc-key", admin_token="bot-admin", transport=httpx.MockTransport(fake_bot.handler))


# ---------------------------------------------------------------- soxta Claude
def msg(content: list[dict], stop_reason: str = "tool_use", **usage) -> BetaMessage:
    return BetaMessage.model_validate({
        "id": "msg_x", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
        "stop_reason": stop_reason, "stop_sequence": None, "content": content,
        "usage": {"input_tokens": usage.get("input_tokens", 100), "output_tokens": usage.get("output_tokens", 20),
                  "cache_read_input_tokens": usage.get("cache_read", 0)},
    })


def tool_use(tid: str, name: str, inp: dict) -> dict:
    return {"type": "tool_use", "id": tid, "name": name, "input": inp}


class FakeClaude:
    """`client.beta.messages.create` va `client.messages.create` ni skript bo'yicha qaytaradi."""

    def __init__(self, script: list):
        self.script = list(script)
        self.requests: list[dict] = []
        outer = self

        class _Messages:
            async def create(self, **kwargs):
                outer.requests.append(json.loads(json.dumps(kwargs, default=str)))
                if not outer.script:
                    raise AssertionError("FakeClaude: skript tugadi")
                item = outer.script.pop(0)
                if isinstance(item, Exception):
                    raise item
                if callable(item):
                    return await item(kwargs)
                return item

        class _Beta:
            messages = _Messages()

        self.beta = _Beta()
        self.messages = _Messages()


@pytest.fixture
def happy_script():
    return [
        msg([{"type": "thinking", "thinking": "Avval qidiraman", "signature": "s1"},
             tool_use("t1", "search_videos", {"topic": "kran almashtirish", "languages": ["uz", "ru", "xx"]})]),
        msg([{"type": "text", "text": "Eng yaxshisini tekshiraman."},
             tool_use("t2", "get_video_details", {"url": "https://www.youtube.com/watch?v=aaa"}),
             tool_use("t3", "get_transcript", {"url": "https://www.youtube.com/watch?v=aaa", "start": 30})]),
        msg([tool_use("t4", "create_clip", {"url": "https://www.youtube.com/watch?v=aaa", "start": 58, "end": 95,
                                            "title": "Kranni almashtirish", "reason": "Shu yerda almashtiriladi"})]),
        msg([tool_use("t5", "report_results", {"summary": "Bitta mos video topildi.", "items": [
            {"url": "https://www.youtube.com/watch?v=aaa", "title": "Kranni almashtirish", "why": "Aniq ko'rsatilgan",
             "segments": [{"start": 58, "end": 95, "label": "Almashtirish"}]}]})]),
        msg([{"type": "text", "text": "Tayyor: 0:58–1:35 qismini kesdim."}], stop_reason="end_turn"),
    ]
