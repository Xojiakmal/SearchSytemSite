"""HTTP API: agent sessiyalari (SSE), bot'ga proksi, fayllar, monitoring."""

import json
import time

import pytest
from fastapi.testclient import TestClient

from web import db
from web.agent.runner import AgentService
from web.main import app

from .conftest import FakeClaude, msg

ADMIN = {"Authorization": "Bearer test-admin"}


@pytest.fixture
def make_client(bot_client, settings):
    created = []

    def _make(script=None, *, agent_available=True):
        app.state.bot = bot_client
        svc = AgentService(bot_client, settings, client=FakeClaude(script or []) if agent_available else None)
        app.state.agent = svc
        c = TestClient(app)
        c.__enter__()
        created.append(c)
        return c

    yield _make
    for c in created:
        c.__exit__(None, None, None)
    for attr in ("bot", "agent"):
        if hasattr(app.state, attr):
            delattr(app.state, attr)


def wait_status(client, run_id, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = client.get(f"/api/agent/runs/{run_id}").json()
        if r["status"] in ("done", "failed", "cancelled"):
            return r
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def read_sse(client, run_id, after=0):
    events = []
    with client.stream("GET", f"/api/agent/runs/{run_id}/events?after={after}") as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        event = None
        for line in r.iter_lines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                events.append((event, json.loads(line[6:])))
                if event == "end":
                    break
    return events


def test_pages_served(make_client):
    c = make_client()
    assert "Qanday video kerak?" in c.get("/").text
    assert "Monitoring" in c.get("/monitor").text
    assert c.get("/static/app.js").status_code == 200
    assert "ss_sid" in c.cookies


def test_agent_run_with_sse(make_client, happy_script):
    c = make_client(happy_script)
    r = c.post("/api/agent/runs", json={"prompt": "Kranni almashtirish videosi", "mode": "auto", "languages": ["uz"]})
    assert r.status_code == 202, r.text
    run_id = r.json()["id"]
    events = read_sse(c, run_id)
    kinds = [d["kind"] for e, d in events if e == "step"]
    assert kinds[0] == "user" and "videos" in kinds and "clip" in kinds and kinds[-1] == "done"
    end = events[-1]
    assert end[0] == "end" and end[1]["status"] == "done"
    assert end[1]["results"]["clips"][0]["job_id"] == "j1"
    assert end[1]["usage"]["tool_calls"] == 5

    # resume: after=N faqat yangi qadamlarni beradi
    last_id = [d["id"] for e, d in events if e == "step"][-1]
    again = read_sse(c, run_id, after=last_id)
    assert [e for e, _ in again] == ["end"]

    runs = c.get("/api/agent/runs").json()
    assert runs[0]["id"] == run_id and runs[0]["clip_count"] == 1
    steps = c.get(f"/api/agent/runs/{run_id}/steps").json()
    assert len(steps) == len(kinds)


def test_agent_followup_and_ownership(make_client, happy_script):
    c = make_client(happy_script + [msg([{"type": "text", "text": "Qo'shimcha javob"}], stop_reason="end_turn")])
    run_id = c.post("/api/agent/runs", json={"prompt": "Kran videosi"}).json()["id"]
    wait_status(c, run_id)
    r = c.post(f"/api/agent/runs/{run_id}/messages", json={"text": "rahmat, yana bitta"})
    assert r.status_code == 202
    assert wait_status(c, run_id)["summary"] == "Qo'shimcha javob"

    other = TestClient(app)  # boshqa brauzer (boshqa cookie)
    r = other.post(f"/api/agent/runs/{run_id}/messages", json={"text": "begona"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "FORBIDDEN"
    assert other.get("/api/agent/runs").json() == []


def test_agent_cancel(make_client):
    import asyncio

    async def slow(_kwargs):
        await asyncio.sleep(30)

    c = make_client([slow])
    run_id = c.post("/api/agent/runs", json={"prompt": "uzoq ish"}).json()["id"]
    time.sleep(0.2)
    assert c.post(f"/api/agent/runs/{run_id}/cancel").json() == {"cancelled": True}
    r = wait_status(c, run_id)
    assert r["status"] == "cancelled" and r["error"]["code"] == "CANCELLED"


def test_agent_unavailable(make_client, monkeypatch):
    import web.agent.llm as llm

    monkeypatch.setattr(llm, "claude_credentials_present", lambda _s: False)
    c = make_client(agent_available=False)
    r = c.post("/api/agent/runs", json={"prompt": "kran videosi"})
    assert r.status_code == 503 and "LLM_API_KEY" in r.json()["error"]["message"]
    st = c.get("/api/status").json()
    assert st["agent"] is False and st["backend"] is True and st["model"] == "claude-opus-5-5" and "LLM_API_KEY" in st["reason"]


def test_agent_validation_and_rate_limit(make_client, settings, monkeypatch):
    c = make_client([msg([{"type": "text", "text": "ok"}], stop_reason="end_turn")])
    r = c.post("/api/agent/runs", json={"prompt": "  a "})
    assert r.status_code == 422 and r.json()["error"]["message"].startswith("So'rov")
    assert c.post("/api/agent/runs", json={"prompt": "abc", "mode": "bad"}).status_code == 422
    monkeypatch.setattr(settings, "agent_rate_limit_per_hour", 1)
    for _ in range(3):
        db.create_run("x", mode="auto", options={}, client_key="ip:testclient", model="m")
    r = c.post("/api/agent/runs", json={"prompt": "kran videosi"})
    assert r.status_code == 429 and r.json()["error"]["code"] == "RATE_LIMITED"
    assert c.get("/api/agent/runs/nope").status_code == 404


def test_clip_proxy_and_files(make_client, fake_bot):
    c = make_client()
    r = c.post("/api/clips", json={"url": "youtube", "ranges": "1:00-1:30"})
    assert r.status_code == 422 and r.json()["error"]["field"] == "url" and "Havola" in r.json()["error"]["message"]
    r = c.post("/api/clips", json={"url": "not-a-video-link", "ranges": "1:00-1:30"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "INVALID_URL"
    r = c.post("/api/clips", json={"url": "https://www.youtube.com/watch?v=aaa"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "INVALID_TIME_RANGE"
    r = c.post("/api/clips", json={"url": "https://www.youtube.com/watch?v=bad", "ranges": "9:00-9:30"})
    assert r.status_code == 400 and r.json()["error"] == {"code": "RANGE_OUT_OF_BOUNDS", "message": "Boshlanish vaqti video davomiyligidan katta."}

    r = c.post("/api/clips", json={"url": "https://www.youtube.com/watch?v=aaa", "ranges": "1:00-1:30"})
    assert r.status_code == 202
    job_id = r.json()["jobs"][0]["id"]
    assert fake_bot.calls[-1][2] == {"url": "https://www.youtube.com/watch?v=aaa", "ranges": "1:00-1:30"}

    fake_bot.jobs[job_id].update(status="done", progress=100, download_url="http://bot.internal:8000/files/tok123")
    jobs = c.get(f"/api/jobs?ids={job_id},missing1").json()
    assert jobs[0]["download_url"] == "/files/tok123" and jobs[1]["status"] == "missing"

    f = c.get("/files/tok123")
    assert f.status_code == 200 and f.content == b"MP4DATA" * 100
    assert f.headers["content-type"] == "video/mp4" and "clip.mp4" in f.headers["content-disposition"]
    old = c.get("/files/old")
    assert old.status_code == 410 and "muddati" in old.json()["error"]["message"]

    assert c.post("/api/downloads", json={"url": "https://www.youtube.com/watch?v=aaa"}).json()["jobs"][0]["id"] == "full1"


def test_backend_down(make_client, fake_bot):
    c = make_client()
    fake_bot.down = True
    r = c.post("/api/clips", json={"url": "https://www.youtube.com/watch?v=aaa", "ranges": "1:00-1:30"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "BACKEND_UNAVAILABLE"
    h = c.get("/health")
    assert h.status_code == 200 and h.json()["status"] == "degraded"
    assert c.get("/api/status").json()["backend"] is False


def test_health_metrics_admin(make_client):
    c = make_client()
    h = c.get("/health").json()
    assert h["status"] == "ok" and h["database"] is True and h["agent"]["model"] == "claude-opus-5-5"
    m = c.get("/metrics").text
    assert "web_agent_active" in m and "web_http_requests_total" in m
    assert c.get("/api/admin/overview").status_code == 401
    ov = c.get("/api/admin/overview", headers=ADMIN).json()
    assert ov["backend"]["queues"]["media"] == 2 and "cpu_percent" in ov["website"]["system"]
    assert c.get("/api/admin/overview?token=test-admin").status_code == 200
    ev = c.get("/api/admin/events", headers=ADMIN).json()
    assert ev[0]["kind"] == "job_done"


def test_logs_written(make_client, happy_script, settings):
    c = make_client(happy_script)
    run_id = c.post("/api/agent/runs", json={"prompt": "Kran videosi"}).json()["id"]
    wait_status(c, run_id)
    agent_log = (settings.log_dir / "agent.jsonl").read_text()
    lines = [json.loads(x) for x in agent_log.splitlines() if run_id in x]
    events = {x["event"] for x in lines}
    assert {"model_turn", "tool_call", "run_done"} <= events
    assert (settings.log_dir / "web.log").exists()


def test_timestamps_have_timezone(make_client, happy_script):
    c = make_client(happy_script)
    run_id = c.post("/api/agent/runs", json={"prompt": "Kran videosi"}).json()["id"]
    r = wait_status(c, run_id)
    assert r["created_at"].endswith("+00:00") and r["finished_at"].endswith("+00:00")
    assert c.get(f"/api/agent/runs/{run_id}/steps").json()[0]["ts"].endswith("+00:00")
