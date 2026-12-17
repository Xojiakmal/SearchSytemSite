"""SearchingSystem veb-sayti: AI agent, kesish, fayllar va monitoring.

Ishga tushirish:  uv run uvicorn web.main:app --port 8080
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import secrets
import time
from contextlib import asynccontextmanager
from datetime import timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from web import db
from web.agent.runner import AgentService
from web.bot_client import BotClient
from web.config import get_settings
from web.errors import AgentUnavailableError, NotFoundError, RateLimitedError, ValidationError, WebError
from web.logging_setup import setup_logging
from web.monitoring import HTTP_LATENCY, HTTP_REQUESTS, RateLimiter, render_metrics, system_stats

log = logging.getLogger("web")
STATIC_DIR = Path(__file__).parent / "static"
SID_COOKIE = "ss_sid"
FINAL_STATUSES = ("done", "failed", "cancelled")

job_limiter = RateLimiter(limit=30, window=60)
search_limiter = RateLimiter(limit=20, window=60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    db.init_db()
    stale = db.fail_stale_runs()
    if stale:
        log.warning("%d ta yarim qolgan agent sessiyasi yopildi", stale)
    app.state.bot = app.state.bot if hasattr(app.state, "bot") else BotClient()
    app.state.agent = app.state.agent if hasattr(app.state, "agent") else AgentService(app.state.bot)
    s = get_settings()
    svc = app.state.agent
    log.info("Sayt ishga tushdi: bot=%s, agent=%s (%s, model=%s)", s.bot_api_url,
             "yoqilgan" if svc.available else f"SOZLANMAGAN — {svc.unavailable_reason}", svc.provider.label,
             svc.provider.model or "-")
    yield
    await app.state.agent.shutdown()
    await app.state.bot.aclose()


app = FastAPI(title="SearchingSystem Web", version="1.0.0", lifespan=lifespan,
              description="AI agent orqali video qidirish va kesish sayti")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# ------------------------------------------------------------------ middleware / xatolar
@app.middleware("http")
async def observe(request: Request, call_next):
    started = time.monotonic()
    try:
        response = await call_next(request)
    except Exception:
        log.exception("%s %s — ishlov berilmagan xato", request.method, request.url.path)
        response = JSONResponse(status_code=500, content={"error": WebError().to_dict()})
    route = getattr(request.scope.get("route"), "path", "other")
    elapsed = time.monotonic() - started
    HTTP_REQUESTS.labels(request.method, route, str(response.status_code)).inc()
    HTTP_LATENCY.labels(route).observe(elapsed)
    if not request.url.path.startswith(("/static", "/metrics", "/health")) and not route.endswith("/events"):
        log.info("%s %s -> %s (%.0f ms)", request.method, request.url.path, response.status_code, elapsed * 1000)
    if SID_COOKIE not in request.cookies:
        response.set_cookie(SID_COOKIE, getattr(request.state, "sid", secrets.token_urlsafe(16)),
                            max_age=365 * 24 * 3600, httponly=True, samesite="lax")
    return response


@app.exception_handler(WebError)
async def web_error_handler(_request: Request, exc: WebError):
    if exc.status >= 500:
        log.warning("%s: %s (%s)", exc.code, exc.message, exc.detail)
    return JSONResponse(status_code=exc.status, content={"error": exc.to_dict()})


FIELD_MESSAGES = {
    "prompt": "So'rov 3 dan 2000 belgigacha bo'lishi kerak.",
    "url": "Havola noto'g'ri. To'liq havolani kiriting, masalan: https://youtu.be/dQw4w9WgXcQ",
    "text": "Xabar 1 dan 2000 belgigacha bo'lishi kerak.",
    "topic": "Mavzu 2 dan 200 belgigacha bo'lishi kerak.",
    "mode": "Rejim noto'g'ri (auto yoki find).",
}


@app.exception_handler(RequestValidationError)
async def validation_handler(_request: Request, exc: RequestValidationError):
    errors = exc.errors()
    field = next((str(e["loc"][-1]) for e in errors if e.get("loc")), "")
    message = FIELD_MESSAGES.get(field) or f"Kiritilgan ma'lumot noto'g'ri: {field or 'so`rov'}."
    return JSONResponse(status_code=422, content={"error": {"code": "VALIDATION", "message": message, "field": field}})


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def visitor(request: Request) -> str:
    sid = request.cookies.get(SID_COOKIE)
    if not sid:
        sid = secrets.token_urlsafe(16)
        request.state.sid = sid
    return sid


def bot(request: Request) -> BotClient:
    return request.app.state.bot


def agent(request: Request) -> AgentService:
    return request.app.state.agent


def require_admin(authorization: str | None = Header(default=None), token: str | None = Query(default=None)) -> None:
    s = get_settings()
    if not s.admin_token:
        if s.environment in ("dev", "test"):
            return
        raise WebError("ADMIN_TOKEN sozlanmagan.", code="ADMIN_DISABLED", status=503)
    supplied = token or (authorization[7:] if authorization and authorization.lower().startswith("bearer ") else "")
    if not hmac.compare_digest(supplied or "", s.admin_token):
        raise WebError("Admin token noto'g'ri.", code="UNAUTHORIZED", status=401)


def check_video_url(url: str) -> str:
    url = (url or "").strip()
    if url.lower().startswith("www."):
        url = "https://" + url
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or "." not in parts.hostname:
        raise ValidationError("Havola noto'g'ri. To'liq havolani kiriting, masalan: https://youtu.be/dQw4w9WgXcQ",
                              code="INVALID_URL")
    return url


# ------------------------------------------------------------------ sahifalar
@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/monitor", include_in_schema=False)
def monitor_page():
    return FileResponse(STATIC_DIR / "monitor.html")


# ------------------------------------------------------------------ AI agent
class AgentRunIn(BaseModel):
    prompt: str = Field(min_length=3, max_length=2000)
    mode: Literal["auto", "find"] = "auto"
    languages: list[str] | None = Field(default=None, max_length=3)
    platforms: list[str] | None = Field(default=None, max_length=14)
    max_results: int | None = Field(default=None, ge=1, le=20)
    clip_length: str | None = Field(default=None, max_length=40)

    @field_validator("prompt")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if len(v) < 3:
            raise ValueError("So'rov juda qisqa")
        return v


class FollowupIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


def iso(dt) -> str | None:
    """SQLite vaqt zonasini saqlamaydi — vaqtlar UTC'da yoziladi."""
    if dt is None:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat()


def run_to_dict(run: db.AgentRun, *, full: bool = True) -> dict[str, Any]:
    results = run.results or {}
    d = {
        "id": run.id, "status": run.status, "mode": run.mode, "prompt": run.prompt, "options": run.options,
        "created_at": iso(run.created_at), "finished_at": iso(run.finished_at),
        "duration_ms": run.duration_ms, "summary": run.summary,
        "error": {"code": run.error_code, "message": run.error_message} if run.error_code else None,
        "clip_count": len(results.get("clips") or []),
    }
    if full:
        d["results"] = {"report": results.get("report"), "clips": results.get("clips") or []}
        d["usage"] = {"turns": run.turns, "tool_calls": run.tool_calls, "input_tokens": run.input_tokens,
                      "output_tokens": run.output_tokens, "cache_read_tokens": run.cache_read_tokens, "model": run.model}
    return d


def _ensure_agent(svc: AgentService) -> None:
    if not svc.available:
        raise AgentUnavailableError(f"{svc.unavailable_reason} Hozircha «Kesish» bo'limidan foydalanishingiz mumkin.")


@app.post("/api/agent/runs", status_code=202, tags=["agent"])
async def create_run(body: AgentRunIn, request: Request, svc: AgentService = Depends(agent)):
    s = get_settings()
    _ensure_agent(svc)
    ip_key = f"ip:{client_ip(request)}"
    recent = await asyncio.to_thread(db.count_recent_runs, ip_key, 1)
    if s.agent_rate_limit_per_hour and recent >= s.agent_rate_limit_per_hour:
        raise RateLimitedError(f"Bir soatda ko'pi bilan {s.agent_rate_limit_per_hour} ta agent so'rovi. Birozdan keyin urinib ko'ring.")
    options = body.model_dump(exclude={"prompt", "mode"}, exclude_none=True)
    options["sid"] = visitor(request)
    options["provider"] = svc.provider.name
    run = await asyncio.to_thread(db.create_run, body.prompt, mode=body.mode, options=options,
                                  client_key=ip_key, model=svc.model_id)
    db.add_step(run.id, "user", body.prompt, {"mode": body.mode})
    svc.start(run.id)
    log.info("Agent sessiyasi %s: %s [%s]", run.id, body.prompt[:120], body.mode)
    return {"id": run.id, "status": run.status, "events_url": f"/api/agent/runs/{run.id}/events"}


@app.get("/api/agent/runs", tags=["agent"])
async def my_runs(request: Request, limit: int = Query(20, ge=1, le=100)):
    sid = visitor(request)
    runs = await asyncio.to_thread(db.list_runs, None, 300)
    mine = [r for r in runs if (r.options or {}).get("sid") == sid][:limit]
    return [run_to_dict(r, full=False) for r in mine]


def _get_run_or_404(run_id: str) -> db.AgentRun:
    run = db.get_run(run_id)
    if run is None:
        raise NotFoundError("Agent sessiyasi topilmadi.")
    return run


@app.get("/api/agent/runs/{run_id}", tags=["agent"])
async def get_run(run_id: str):
    run = await asyncio.to_thread(_get_run_or_404, run_id)
    return run_to_dict(run)


@app.get("/api/agent/runs/{run_id}/steps", tags=["agent"])
async def get_steps(run_id: str, after: int = Query(0, ge=0)):
    await asyncio.to_thread(_get_run_or_404, run_id)
    steps = await asyncio.to_thread(db.steps_after, run_id, after)
    return [step_to_dict(s) for s in steps]


def step_to_dict(st: db.AgentStep) -> dict:
    return {"id": st.id, "ts": iso(st.ts), "kind": st.kind, "title": st.title, "data": st.data}


@app.get("/api/agent/runs/{run_id}/events", tags=["agent"])
async def run_events(run_id: str, request: Request, after: int = Query(0, ge=0)):
    """Server-Sent Events: agent qadamlari jonli. `end` hodisasi bilan tugaydi."""
    await asyncio.to_thread(_get_run_or_404, run_id)
    last_event = request.headers.get("last-event-id")
    last = int(last_event) if last_event and last_event.isdigit() else after

    async def stream():
        nonlocal last
        last_ping = time.monotonic()
        yield "retry: 2000\n\n"
        while True:
            if await request.is_disconnected():
                return
            steps = await asyncio.to_thread(db.steps_after, run_id, last)
            for st in steps:
                last = st.id
                yield f"id: {st.id}\nevent: step\ndata: {json.dumps(step_to_dict(st), ensure_ascii=False, default=str)}\n\n"
            if not steps:
                run = await asyncio.to_thread(db.get_run, run_id)
                if run is None or run.status in FINAL_STATUSES:
                    payload = run_to_dict(run) if run else {"status": "missing"}
                    yield f"event: end\ndata: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"
                    return
                if time.monotonic() - last_ping > 15:
                    last_ping = time.monotonic()
                    yield ": ping\n\n"
            await asyncio.sleep(0.4)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/agent/runs/{run_id}/messages", status_code=202, tags=["agent"])
async def followup(run_id: str, body: FollowupIn, request: Request, svc: AgentService = Depends(agent)):
    _ensure_agent(svc)
    run = await asyncio.to_thread(_get_run_or_404, run_id)
    if run.status not in FINAL_STATUSES:
        raise WebError("Agent hali ishlayapti — tugashini kuting yoki to'xtating.", code="BUSY", status=409)
    if not run.messages:
        raise WebError("Bu sessiyani davom ettirib bo'lmaydi — yangi so'rov yuboring.", code="NOT_RESUMABLE", status=409)
    if (run.options or {}).get("sid") != visitor(request):
        raise WebError("Bu sessiya sizga tegishli emas.", code="FORBIDDEN", status=403)
    if (run.options or {}).get("provider", "anthropic") != svc.provider.name:
        raise WebError("Bu suhbat boshqa AI xizmati bilan boshlangan — yangi so'rov yuboring.", code="NOT_RESUMABLE", status=409)
    await asyncio.to_thread(db.update_run, run_id, status="queued", finished_at=None)
    db.add_step(run_id, "user", body.text.strip(), {"followup": True})
    svc.start(run_id, followup=body.text.strip())
    return {"id": run_id, "status": "queued"}


@app.post("/api/agent/runs/{run_id}/cancel", tags=["agent"])
async def cancel_run(run_id: str, request: Request, svc: AgentService = Depends(agent)):
    run = await asyncio.to_thread(_get_run_or_404, run_id)
    if (run.options or {}).get("sid") != visitor(request):
        raise WebError("Bu sessiya sizga tegishli emas.", code="FORBIDDEN", status=403)
    return {"cancelled": svc.cancel(run_id)}


# ------------------------------------------------------------------ kesish / yuklash (bot'ga proksi)
class ClipIn(BaseModel):
    url: str = Field(min_length=8, max_length=2048)
    ranges: str | None = Field(default=None, max_length=500)
    start: float | str | None = None
    end: float | str | None = None


class DownloadIn(BaseModel):
    url: str = Field(min_length=8, max_length=2048)


def _limit(limiter: RateLimiter, request: Request) -> None:
    if not limiter.hit(client_ip(request)):
        raise RateLimitedError()


@app.post("/api/clips", status_code=202, tags=["jobs"])
async def create_clips(body: ClipIn, request: Request, b: BotClient = Depends(bot)):
    _limit(job_limiter, request)
    url = check_video_url(body.url)
    if not body.ranges and body.start in (None, ""):
        raise ValidationError("Vaqt oralig'ini kiriting, masalan: 1:20-2:35", code="INVALID_TIME_RANGE")
    jobs = await b.create_clips(url, ranges=body.ranges, start=body.start, end=body.end)
    return {"jobs": jobs}


@app.post("/api/downloads", status_code=202, tags=["jobs"])
async def create_download(body: DownloadIn, request: Request, b: BotClient = Depends(bot)):
    _limit(job_limiter, request)
    return {"jobs": await b.create_download(check_video_url(body.url))}


@app.get("/api/jobs", tags=["jobs"])
async def jobs_by_ids(ids: str = Query(..., max_length=2000), b: BotClient = Depends(bot)):
    """Brauzer saqlagan vazifalar holati (vergul bilan ajratilgan id'lar)."""
    wanted = [i for i in dict.fromkeys(x.strip() for x in ids.split(",")) if i][:50]

    async def one(job_id: str):
        try:
            return await b.get_job(job_id)
        except NotFoundError:
            return {"id": job_id, "status": "missing"}

    return await asyncio.gather(*(one(i) for i in wanted))


@app.get("/api/jobs/{job_id}", tags=["jobs"])
async def get_job(job_id: str, b: BotClient = Depends(bot)):
    return await b.get_job(job_id)


@app.get("/files/{token}", tags=["files"])
async def download_file(token: str, request: Request, b: BotClient = Depends(bot)):
    r, body = await b.open_file(token, request.headers.get("range"))
    keep = ("content-disposition", "content-length", "content-range", "accept-ranges", "last-modified", "etag")
    headers = {k: v for k, v in r.headers.items() if k.lower() in keep}
    return StreamingResponse(body, status_code=r.status_code, media_type=r.headers.get("content-type", "video/mp4"),
                             headers=headers)


# ------------------------------------------------------------------ oddiy qidiruv va katalog (bot'ga proksi)
class SearchIn(BaseModel):
    topic: str = Field(min_length=2, max_length=200)
    languages: list[str] | None = None
    platforms: list[str] | None = None


@app.post("/api/search", status_code=202, tags=["search"])
async def search(body: SearchIn, request: Request, b: BotClient = Depends(bot)):
    _limit(search_limiter, request)
    return await b.start_search(body.topic, languages=body.languages, platforms=body.platforms)


@app.get("/api/search/{search_id}", tags=["search"])
async def search_result(search_id: str, limit: int = Query(30, ge=1, le=100), b: BotClient = Depends(bot)):
    return await b.get_search(search_id, limit=limit)


@app.get("/api/catalog", tags=["search"])
async def catalog(b: BotClient = Depends(bot)):
    return await b.catalog()


# ------------------------------------------------------------------ holat va monitoring
@app.get("/api/status", tags=["monitoring"])
async def public_status(request: Request):
    """Sayt sahifasi uchun: agent mavjudmi, bot ishlayaptimi."""
    svc: AgentService = request.app.state.agent
    h = await request.app.state.bot.health()
    return {"agent": svc.available, "backend": h.get("status", "fail") != "fail", "service": svc.provider.label,
            "model": svc.provider.model, "reason": svc.unavailable_reason}


@app.get("/health", tags=["monitoring"])
async def health(request: Request, deep: bool = False):
    svc: AgentService = request.app.state.agent
    bot_h = await request.app.state.bot.health(workers=deep)
    try:
        await asyncio.to_thread(db.count_recent_runs, "health", 1)
        db_ok = True
    except Exception as e:  # pragma: no cover
        log.error("Baza tekshiruvi: %s", e)
        db_ok = False
    status = "ok"
    if not db_ok or bot_h.get("status") == "fail":
        status = "fail" if not db_ok else "degraded"
    elif not svc.available or bot_h.get("status") == "degraded":
        status = "degraded"
    body = {"status": status, "database": db_ok, "backend": bot_h, "agent": {**svc.describe(), "active": svc.active}}
    return JSONResponse(status_code=503 if status == "fail" else 200, content=body)


@app.get("/metrics", tags=["monitoring"])
async def metrics(request: Request):
    st = await asyncio.to_thread(db.stats, 24)
    data, ctype = render_metrics(request.app.state.agent.active, st)
    return Response(content=data, media_type=ctype)


@app.get("/api/admin/overview", tags=["admin"], dependencies=[Depends(require_admin)])
async def admin_overview(request: Request, hours: int = Query(24, ge=1, le=24 * 30)):
    b: BotClient = request.app.state.bot
    svc: AgentService = request.app.state.agent
    agent_stats, runs = await asyncio.gather(asyncio.to_thread(db.stats, hours), asyncio.to_thread(db.list_runs, None, 30))
    try:
        backend = await b.admin_stats(hours)
        backend_error = None if backend is not None else "BOT_ADMIN_TOKEN sozlanmagan — bot statistikasi ko'rsatilmaydi."
    except WebError as e:
        backend, backend_error = None, e.message
    return {
        "website": {"system": await asyncio.to_thread(system_stats), "agent": agent_stats, "active_agents": svc.active,
                    "agent_available": svc.available, "agent_info": svc.describe()},
        "runs": [run_to_dict(r, full=False) | {"usage": {"tokens": r.input_tokens + r.output_tokens,
                                                         "tool_calls": r.tool_calls, "turns": r.turns}} for r in runs],
        "backend": backend,
        "backend_error": backend_error,
        "backend_health": await b.health(workers=True),
    }


@app.get("/api/admin/events", tags=["admin"], dependencies=[Depends(require_admin)])
async def admin_events(request: Request, limit: int = Query(50, ge=1, le=500), level: str | None = None):
    try:
        return await request.app.state.bot.admin_events(limit, level) or []
    except WebError as e:
        return JSONResponse(status_code=e.status, content={"error": e.to_dict()})


@app.get("/api/admin/runs/{run_id}", tags=["admin"], dependencies=[Depends(require_admin)])
async def admin_run(run_id: str):
    run = await asyncio.to_thread(_get_run_or_404, run_id)
    steps = await asyncio.to_thread(db.steps_after, run_id, 0, 1000)
    return run_to_dict(run) | {"steps": [step_to_dict(s) for s in steps]}
