"""Bot (backend) REST API uchun asinxron klient.

Bot qidiruv, yuklash va kesishni Celery navbatlarida bajaradi; yt-dlp so'rovlari proksi va
User-Agent rotatsiyasi bilan o'tadi. Sayt faqat shu API orqali ishlaydi.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, AsyncIterator

import httpx

from web.config import get_settings
from web.errors import BotApiError, BotUnavailableError, NotFoundError

log = logging.getLogger(__name__)


def _error_from_response(r: httpx.Response) -> Exception:
    try:
        body = r.json()
    except ValueError:
        body = {}
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        e = body["error"]
        return BotApiError(e.get("message") or "Xatolik", code=e.get("code") or "BACKEND_ERROR",
                           status=429 if r.status_code == 429 else 400)
    detail = body.get("detail") if isinstance(body, dict) else None
    if r.status_code == 404:
        return NotFoundError(detail if isinstance(detail, str) else "Topilmadi.")
    if r.status_code == 410:
        return BotApiError(detail if isinstance(detail, str) else "Fayl muddati tugagan.", code="EXPIRED", status=410)
    if r.status_code == 422:
        msg = detail if isinstance(detail, str) else "Kiritilgan ma'lumot noto'g'ri (vaqt yoki havola formatini tekshiring)."
        return BotApiError(msg, code="VALIDATION", status=422)
    if r.status_code in (401, 403):
        return BotUnavailableError("Sayt bot API'siga ulana olmadi: API kaliti noto'g'ri (BOT_API_KEY).",
                                   code="BACKEND_AUTH")
    if r.status_code >= 500:
        return BotUnavailableError(detail=f"bot {r.status_code}: {r.text[:300]}")
    return BotApiError(detail if isinstance(detail, str) else f"Backend xatosi ({r.status_code})",
                       code="BACKEND_ERROR", status=r.status_code)


def file_path_from_download_url(url: str | None) -> str | None:
    """Bot bergan to'liq havoladan sayt ichidagi `/files/<token>` yo'lini ajratadi."""
    if not url or "/files/" not in url:
        return None
    return "/files/" + url.split("/files/", 1)[1].split("?")[0]


def public_job(job: dict[str, Any]) -> dict[str, Any]:
    """Vazifani brauzer uchun tayyorlaydi: yuklab olish havolasi sayt domeniga o'tkaziladi."""
    out = dict(job)
    out["download_url"] = file_path_from_download_url(job.get("download_url"))
    return out


class BotClient:
    def __init__(self, base_url: str | None = None, *, api_key: str | None = None, admin_token: str | None = None,
                 timeout: float | None = None, transport: httpx.AsyncBaseTransport | None = None):
        s = get_settings()
        headers = {"User-Agent": "SearchingSystem-Web/1.0"}
        key = api_key if api_key is not None else s.bot_api_key
        if key:
            headers["X-API-Key"] = key
        self.admin_token = admin_token if admin_token is not None else s.bot_admin_token
        self._client = httpx.AsyncClient(
            base_url=(base_url or s.bot_api_url).rstrip("/"), headers=headers,
            timeout=httpx.Timeout(timeout or s.bot_timeout, connect=5.0), transport=transport,
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(self, method: str, path: str, **kwargs) -> Any:
        started = time.monotonic()
        try:
            r = await self._client.request(method, path, **kwargs)
        except httpx.TimeoutException as e:
            raise BotUnavailableError("Video xizmati javob bermadi (vaqt tugadi). Birozdan keyin qayta urinib ko'ring.",
                                      detail=str(e)) from e
        except httpx.HTTPError as e:
            raise BotUnavailableError(detail=f"{type(e).__name__}: {e}") from e
        log.debug("bot %s %s -> %s (%.0f ms)", method, path, r.status_code, (time.monotonic() - started) * 1000)
        if r.status_code >= 400:
            raise _error_from_response(r)
        return r.json()

    # ------------------------------------------------------------ qidiruv
    async def start_search(self, topic: str, *, languages: list[str] | None = None,
                           platforms: list[str] | None = None, direction: str | None = None,
                           queries: dict[str, str] | None = None) -> dict:
        body: dict[str, Any] = {"topic": topic}
        if queries:
            body["queries"] = queries
        if languages:
            body["languages"] = languages
        if platforms:
            body["platforms"] = platforms
        if direction:
            body["direction"] = direction
        return await self._request("POST", "/api/search", json=body)

    async def get_search(self, search_id: str, *, offset: int = 0, limit: int = 30) -> dict:
        return await self._request("GET", f"/api/search/{search_id}", params={"offset": offset, "limit": limit})

    async def search_and_wait(self, topic: str, *, languages: list[str] | None = None,
                              platforms: list[str] | None = None, limit: int = 15,
                              wait_seconds: float = 150, poll: float = 1.5,
                              queries: dict[str, str] | None = None) -> dict:
        started = await self.start_search(topic, languages=languages, platforms=platforms, queries=queries)
        deadline = time.monotonic() + wait_seconds
        while True:
            res = await self.get_search(started["id"], limit=limit)
            if res.get("status") in ("done", "failed"):
                return res
            if time.monotonic() > deadline:
                res["status"] = "timeout"
                return res
            await asyncio.sleep(poll)

    async def catalog(self) -> Any:
        return await self._request("GET", "/api/catalog")

    async def library(self, direction: str | None = None, limit: int = 30) -> Any:
        params: dict[str, Any] = {"limit": limit}
        if direction:
            params["direction"] = direction
        return await self._request("GET", "/api/library", params=params)

    # ------------------------------------------------------------ videoni o'rganish
    async def video_info(self, url: str) -> dict:
        return await self._request("GET", "/api/videos/info", params={"url": url}, timeout=90)

    async def transcript(self, url: str, *, lang: str | None = None, start: float | None = None,
                         end: float | None = None, max_chars: int = 12000) -> dict:
        params: dict[str, Any] = {"url": url, "max_chars": max_chars}
        if lang:
            params["lang"] = lang
        if start is not None:
            params["start"] = start
        if end is not None:
            params["end"] = end
        return await self._request("GET", "/api/videos/transcript", params=params, timeout=90)

    # ------------------------------------------------------------ vazifalar
    async def create_clips(self, url: str, *, ranges: str | None = None, start: float | str | None = None,
                           end: float | str | None = None) -> list[dict]:
        body: dict[str, Any] = {"url": url}
        if ranges:
            body["ranges"] = ranges
        else:
            body["start"], body["end"] = start, end
        res = await self._request("POST", "/api/clips", json=body)
        return [public_job(j) for j in res.get("jobs", [])]

    async def create_download(self, url: str) -> list[dict]:
        res = await self._request("POST", "/api/downloads", json={"url": url})
        return [public_job(j) for j in res.get("jobs", [])]

    async def get_job(self, job_id: str) -> dict:
        return public_job(await self._request("GET", f"/api/jobs/{job_id}"))

    # ------------------------------------------------------------ fayllar
    async def open_file(self, token: str, range_header: str | None = None) -> tuple[httpx.Response, AsyncIterator[bytes]]:
        """Bot'dagi tayyor faylni stream qiladi (katta fayllar xotiraga yuklanmaydi; Range qo'llab-quvvatlanadi)."""
        try:
            headers = {"Range": range_header} if range_header else None
            req = self._client.build_request("GET", f"/files/{token}", headers=headers, timeout=httpx.Timeout(60, connect=5))
            r = await self._client.send(req, stream=True)
        except httpx.HTTPError as e:
            raise BotUnavailableError(detail=str(e)) from e
        if r.status_code >= 400:
            await r.aread()
            await r.aclose()
            raise _error_from_response(r)

        async def body():
            try:
                async for chunk in r.aiter_bytes(256 * 1024):
                    yield chunk
            finally:
                await r.aclose()

        return r, body()

    # ------------------------------------------------------------ monitoring
    async def health(self, workers: bool = False) -> dict:
        try:
            r = await self._client.get("/health", params={"workers": str(workers).lower()}, timeout=15)
            return r.json()
        except (httpx.HTTPError, ValueError) as e:
            return {"status": "fail", "error": f"{type(e).__name__}: {e}"}

    async def admin_stats(self, hours: int = 24) -> dict | None:
        if not self.admin_token:
            return None
        return await self._request("GET", "/api/admin/stats", params={"hours": hours},
                                   headers={"Authorization": f"Bearer {self.admin_token}"})

    async def admin_events(self, limit: int = 50, level: str | None = None) -> list | None:
        if not self.admin_token:
            return None
        params: dict[str, Any] = {"limit": limit}
        if level:
            params["level"] = level
        return await self._request("GET", "/api/admin/events", params=params,
                                   headers={"Authorization": f"Bearer {self.admin_token}"})
