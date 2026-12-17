"""Bot klienti: xatolarni o'zbekcha xabarlarga aylantirish, havolalarni sayt domeniga o'tkazish."""

import httpx
import pytest

from web.bot_client import BotClient, file_path_from_download_url, public_job
from web.errors import BotApiError, BotUnavailableError, NotFoundError


def client_for(handler):
    return BotClient("http://bot.test", api_key="k", transport=httpx.MockTransport(handler))


def test_download_url_rewrite():
    assert file_path_from_download_url("http://localhost:8000/files/abc?x=1") == "/files/abc"
    assert file_path_from_download_url(None) is None
    assert public_job({"id": "1", "download_url": "https://clips.example.com/files/t"})["download_url"] == "/files/t"


@pytest.mark.parametrize("status,body,exc,code", [
    (400, {"error": {"code": "PRIVATE_VIDEO", "message": "Video yopiq."}}, BotApiError, "PRIVATE_VIDEO"),
    (429, {"error": {"code": "RATE_LIMITED", "message": "Juda ko'p."}}, BotApiError, "RATE_LIMITED"),
    (404, {"detail": "Vazifa topilmadi"}, NotFoundError, "NOT_FOUND"),
    (422, {"detail": [{"msg": "bad"}]}, BotApiError, "VALIDATION"),
    (401, {"detail": "X-API-Key noto'g'ri"}, BotUnavailableError, "BACKEND_AUTH"),
    (502, {}, BotUnavailableError, "BACKEND_UNAVAILABLE"),
])
async def test_error_mapping(status, body, exc, code):
    c = client_for(lambda req: httpx.Response(status, json=body))
    with pytest.raises(exc) as ei:
        await c.get_job("x")
    assert ei.value.code == code and ei.value.message
    if status == 429:
        assert ei.value.status == 429


async def test_timeout_and_connection_errors():
    def timeout(req):
        raise httpx.ReadTimeout("slow", request=req)

    with pytest.raises(BotUnavailableError) as ei:
        await client_for(timeout).get_job("x")
    assert "javob bermadi" in ei.value.message
    assert (await client_for(timeout).health())["status"] == "fail"


async def test_search_and_wait_polls_until_done():
    state = {"n": 0}

    def handler(req):
        if req.method == "POST":
            return httpx.Response(202, json={"id": "s9", "status": "queued"})
        state["n"] += 1
        return httpx.Response(200, json={"id": "s9", "status": "done" if state["n"] >= 3 else "running", "results": [{"url": "u"}]})

    res = await client_for(handler).search_and_wait("santexnika", poll=0.01)
    assert res["status"] == "done" and state["n"] == 3

    res = await client_for(lambda r: httpx.Response(202 if r.method == "POST" else 200, json={"id": "s9", "status": "running"})
                           ).search_and_wait("santexnika", poll=0.01, wait_seconds=0.05)
    assert res["status"] == "timeout"
