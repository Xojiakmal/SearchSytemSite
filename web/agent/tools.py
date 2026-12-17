"""Agent asboblari: sxemalar (provayderdan mustaqil) va ularni bajaruvchi kod.

Har bir asbob bot API'sini chaqiradi, natijani model uchun ixcham JSON ko'rinishida qaytaradi
va sayt interfeysi uchun qadam (step) yozadi.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from pydantic import BaseModel, Field, ValidationError, field_validator

from web.bot_client import BotClient
from web.config import Settings
from web.errors import WebError

log = logging.getLogger(__name__)

LANGS = ["uz", "en", "ru", "tr", "ja", "zh", "de", "ko", "es"]
PLATFORMS = ["youtube", "instagram", "tiktok", "facebook", "x", "vk", "ok", "rutube", "vimeo", "twitch",
             "dailymotion", "bilibili", "peertube", "niconico"]
MAX_LANGS = 3  # ko'p til = sekin qidiruv


def fmt_ts(sec: float | int | None) -> str:
    if sec is None:
        return "?"
    total = int(round(float(sec)))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# ---------------------------------------------------------------- kirish sxemalari (tekshirish uchun)
class SearchIn(BaseModel):
    topic: str = Field(min_length=2, max_length=200)
    languages: list[str] | None = None
    platforms: list[str] | None = None
    queries: dict[str, str] | None = None
    limit: int = 12

    @field_validator("queries", mode="before")
    @classmethod
    def _queries(cls, v):
        if not isinstance(v, dict):
            return None
        out = {str(k).lower(): " ".join(str(q).split())[:120] for k, q in v.items() if str(k).lower() in LANGS and q}
        return out or None

    @field_validator("limit", mode="before")
    @classmethod
    def _clamp_limit(cls, v):
        # kichik modellar ko'pincha foydalanuvchi so'ragan sonni (masalan, 1) beradi — rad etmay, chegaraga keltiramiz
        try:
            return min(30, max(3, int(v)))
        except (TypeError, ValueError):
            return 12

    @field_validator("languages")
    @classmethod
    def _langs(cls, v):
        return [x for x in dict.fromkeys(v or []) if x in LANGS][:MAX_LANGS] or None

    @field_validator("platforms")
    @classmethod
    def _plats(cls, v):
        return [x for x in (v or []) if x in PLATFORMS] or None


class UrlIn(BaseModel):
    url: str = Field(min_length=8, max_length=2048)


class TranscriptIn(UrlIn):
    lang: str | None = Field(default=None, max_length=16)
    start: float | None = Field(default=None, ge=0)
    end: float | None = Field(default=None, ge=0)


class ClipIn(UrlIn):
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    title: str = Field(default="", max_length=200)
    reason: str = Field(default="", max_length=600)


class Segment(BaseModel):
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    label: str = Field(default="", max_length=200)


class ResultItem(BaseModel):
    url: str
    title: str = ""
    platform: str = ""
    why: str = ""
    segments: list[Segment] = Field(default_factory=list)


class ReportIn(BaseModel):
    summary: str = Field(max_length=4000)
    items: list[ResultItem] = Field(default_factory=list, max_length=30)


# ---------------------------------------------------------------- Claude uchun sxemalar
def tool_definitions(mode: str, settings: Settings) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = [
        {
            "name": "search_videos",
            "description": (
                "Search YouTube and social networks (Instagram reels, TikTok, Facebook, X, VK, OK.ru, Rutube, Vimeo, "
                "Twitch clips) plus Dailymotion, Bilibili and PeerTube for a topic in up to 3 languages at once; the "
                "backend writes per-language queries and returns results ranked by relevance, "
                "views, likes, quality and freshness. Call this first whenever the user wants videos found, and again "
                "with a narrower or rephrased topic when results are weak. Takes 10-60 seconds."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "Concise topic, any language, e.g. 'kran almashtirish' or 'replace kitchen faucet'."},
                    "languages": {"type": "array", "items": {"type": "string", "enum": LANGS},
                                  "maxItems": MAX_LANGS,
                                  "description": "2-3 video languages that fit the request (default: uz, ru, en). "
                                                 "More languages make the search slower."},
                    "platforms": {"type": "array", "items": {"type": "string", "enum": PLATFORMS},
                                  "description": "Omit to search all platforms; restrict only when the user asks "
                                                 "(e.g. only Instagram reels)."},
                    "queries": {"type": "object", "additionalProperties": {"type": "string"},
                                "description": "Your own short search query for each chosen language, written in that "
                                               "language, e.g. {\"uz\": \"oshxona kranini almashtirish\", \"ru\": "
                                               "\"замена кухонного смесителя\", \"en\": \"replace kitchen faucet\"}. "
                                               "Always provide it — it makes the search faster and more accurate."},
                    "limit": {"type": "integer", "description": "How many ranked results to return (3-30, default 12)."},
                },
                "required": ["topic"],
            },
        },
        {
            "name": "get_video_details",
            "description": (
                "Get a video's metadata without downloading it: title, channel, duration, views, description, chapters "
                "(with start/end seconds) and which transcripts exist. Call it for each video you are seriously "
                "considering, and before cutting a video the user linked, to check duration and chapters."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"url": {"type": "string", "description": "Video page URL."}},
                "required": ["url"],
            },
        },
        {
            "name": "get_transcript",
            "description": (
                "Get the video's speech as timestamped text (subtitles or auto-captions, ~20 s chunks, '[m:ss] text'). "
                "Call it to locate the exact moment something is shown or explained before choosing a segment. For long "
                "videos read a window with start/end (seconds); if 'truncated' is true, continue from 'next_start'."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "lang": {"type": "string", "description": "Preferred transcript language code (e.g. en, ru, uz). Omit for the video's original language."},
                    "start": {"type": "number", "description": "Window start in seconds."},
                    "end": {"type": "number", "description": "Window end in seconds."},
                },
                "required": ["url"],
            },
        },
    ]
    if mode == "auto":
        tools.append({
            "name": "create_clip",
            "description": (
                f"Queue cutting one segment of a video into a separate MP4 file (the backend downloads only that part "
                f"and cuts it frame-accurately). Use it for segments you have verified via transcript, chapters, or "
                f"the user's own times. Each clip at most {settings.agent_max_clip_seconds} seconds; at most "
                f"{settings.agent_max_clips} clips per request. Returns a job id; the website tracks progress."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "start": {"type": "number", "description": "Segment start, seconds."},
                    "end": {"type": "number", "description": "Segment end, seconds."},
                    "title": {"type": "string", "description": "Short label for the clip, in the user's language."},
                    "reason": {"type": "string", "description": "One sentence: why this segment answers the request."},
                },
                "required": ["url", "start", "end", "title"],
            },
        })
    tools.append({
        "name": "report_results",
        "description": (
            "Record the final structured answer for the website's result cards: the recommended videos, why each "
            "fits, and the segments (seconds) that matter. Call exactly once, after you finish researching "
            "(and after create_clip calls in AUTO mode), then write your short final message."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "description": "2-4 sentences for the user, in their language."},
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "url": {"type": "string"},
                            "title": {"type": "string"},
                            "platform": {"type": "string"},
                            "why": {"type": "string", "description": "Why this video fits, in the user's language."},
                            "segments": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "start": {"type": "number"},
                                        "end": {"type": "number"},
                                        "label": {"type": "string"},
                                    },
                                    "required": ["start", "end"],
                                },
                            },
                        },
                        "required": ["url", "title"],
                    },
                },
            },
            "required": ["summary", "items"],
        },
    })
    return tools


# ---------------------------------------------------------------- bajaruvchi
Emit = Callable[[str, str, dict | None], None]


@dataclass
class ToolOutcome:
    content: str
    is_error: bool = False


@dataclass
class Toolbox:
    bot: BotClient
    settings: Settings
    mode: str
    emit: Emit
    clips: list[dict[str, Any]] = field(default_factory=list)
    candidates: dict[str, dict[str, Any]] = field(default_factory=dict)
    report: dict[str, Any] | None = None
    durations: dict[str, float] = field(default_factory=dict)

    async def run(self, name: str, raw_input: Any) -> ToolOutcome:
        handler = {
            "search_videos": (SearchIn, self.search_videos),
            "get_video_details": (UrlIn, self.get_video_details),
            "get_transcript": (TranscriptIn, self.get_transcript),
            "create_clip": (ClipIn, self.create_clip),
            "report_results": (ReportIn, self.report_results),
        }.get(name)
        if handler is None or (name == "create_clip" and self.mode != "auto"):
            return ToolOutcome(f"Unknown or unavailable tool: {name}", True)
        model, fn = handler
        try:
            args = model.model_validate(raw_input if isinstance(raw_input, dict) else {})
        except ValidationError as e:
            return ToolOutcome(json.dumps({"INVALID_INPUT": e.errors(include_url=False, include_context=False)},
                                          ensure_ascii=False, default=str), True)
        try:
            result = await fn(args)
        except WebError as e:
            return ToolOutcome(json.dumps({"error": e.code, "message": e.message}, ensure_ascii=False), True)
        return ToolOutcome(result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str))

    # ------------------------------------------------------------ asboblar
    async def search_videos(self, a: SearchIn) -> dict:
        self.emit("tool", f"🔎 Qidirilmoqda: «{a.topic}»", {"tool": "search_videos", "input": a.model_dump(exclude_none=True)})
        started = time.monotonic()
        langs = a.languages or ["uz", "ru", "en"]
        queries = {k: v for k, v in (a.queries or {}).items() if k in langs} or None
        if queries and not a.languages:
            langs = list(dict.fromkeys([*queries, *langs]))[:MAX_LANGS]
        res = await self.bot.search_and_wait(a.topic, languages=a.languages or (langs if queries else None),
                                             platforms=a.platforms, limit=a.limit, queries=queries,
                                             wait_seconds=self.settings.agent_search_wait_seconds)
        status = res.get("status")
        if status == "failed":
            err = res.get("error") or {}
            raise WebError(err.get("message") or "Qidiruv amalga oshmadi.", code=err.get("code") or "SEARCH_FAILED")
        results = res.get("results") or []
        videos = []
        for r in results:
            self.candidates[r["url"]] = r
            if r.get("duration"):
                self.durations[r["url"]] = float(r["duration"])
            videos.append({
                "rank": r.get("rank"), "title": r.get("title"), "url": r.get("url"), "platform": r.get("platform"),
                "channel": r.get("channel"), "duration": fmt_ts(r.get("duration")) if r.get("duration") else None,
                "views": r.get("views"), "likes": r.get("likes"), "lang": r.get("query_lang"),
                "uploaded": r.get("upload_date"), "score": round(r["score"], 3) if r.get("score") is not None else None,
            })
        self.emit("videos", f"{len(videos)} ta video topildi: «{a.topic}»",
                  {"topic": a.topic, "videos": results, "seconds": round(time.monotonic() - started, 1)})
        out: dict[str, Any] = {"status": status, "count": len(videos), "videos": videos}
        if status == "timeout":
            out["note"] = "Search is still running in the backend; these are partial results."
        if not videos:
            out["note"] = "No results. Try a different phrasing, a broader topic, or other languages."
        return out

    async def get_video_details(self, a: UrlIn) -> dict:
        self.emit("tool", "📄 Video ma'lumotlari o'qilmoqda", {"tool": "get_video_details", "url": a.url})
        d = await self.bot.video_info(a.url)
        if d.get("duration"):
            self.durations[a.url] = float(d["duration"])
            if d.get("url"):
                self.durations[d["url"]] = float(d["duration"])
        self.candidates.setdefault(a.url, {"url": d.get("url") or a.url, "title": d.get("title"),
                                           "platform": d.get("platform"), "channel": d.get("channel"),
                                           "duration": d.get("duration"), "views": d.get("views"),
                                           "thumbnail": d.get("thumbnail")})
        return {k: d.get(k) for k in ("title", "channel", "platform", "duration", "duration_text", "upload_date", "views",
                                       "likes", "language", "is_live", "chapters", "transcript_languages",
                                       "auto_caption_original", "has_auto_captions", "tags", "description")}

    async def get_transcript(self, a: TranscriptIn) -> dict:
        window = f" ({fmt_ts(a.start)}–{fmt_ts(a.end)})" if a.start is not None or a.end is not None else ""
        self.emit("tool", f"📝 Subtitr o'qilmoqda{window}", {"tool": "get_transcript", "url": a.url, "lang": a.lang})
        t = await self.bot.transcript(a.url, lang=a.lang, start=a.start, end=a.end, max_chars=12000)
        if t.get("duration"):
            self.durations[a.url] = float(t["duration"])
        return {k: t.get(k) for k in ("title", "duration", "language", "auto_generated", "available_languages",
                                       "truncated", "next_start", "text")}

    async def create_clip(self, a: ClipIn) -> dict:
        s = self.settings
        if len(self.clips) >= s.agent_max_clips:
            raise WebError(f"Bu so'rov uchun kesimlar chegarasi ({s.agent_max_clips} ta) tugadi.", code="CLIP_LIMIT")
        if a.end <= a.start:
            raise WebError("Tugash vaqti boshlanish vaqtidan katta bo'lishi kerak.", code="INVALID_TIME_RANGE")
        if a.end - a.start > s.agent_max_clip_seconds:
            raise WebError(f"Kesim juda uzun: ko'pi bilan {s.agent_max_clip_seconds} soniya.", code="CLIP_TOO_LONG")
        dur = self.durations.get(a.url)
        if dur and a.start >= dur:
            raise WebError(f"Boshlanish vaqti video davomiyligidan ({fmt_ts(dur)}) katta.", code="RANGE_OUT_OF_BOUNDS")
        jobs = await self.bot.create_clips(a.url, start=round(a.start, 2), end=round(min(a.end, dur or a.end), 2))
        job = jobs[0] if jobs else {}
        cand = self.candidates.get(a.url) or {}
        clip = {"job_id": job.get("id"), "url": a.url, "start": a.start, "end": a.end, "title": a.title,
                "reason": a.reason, "video_title": cand.get("title"), "thumbnail": cand.get("thumbnail"),
                "status": job.get("status")}
        self.clips.append(clip)
        self.emit("clip", f"✂️ Kesish navbatga qo'yildi: {a.title or cand.get('title') or a.url} "
                          f"[{fmt_ts(a.start)}–{fmt_ts(a.end)}]", clip)
        return {"queued": True, "job_id": job.get("id"), "status": job.get("status"),
                "range": f"{fmt_ts(a.start)}-{fmt_ts(a.end)}"}

    async def report_results(self, a: ReportIn) -> str:
        items = []
        for it in a.items:
            cand = self.candidates.get(it.url) or {}
            items.append({
                **it.model_dump(),
                "title": it.title or cand.get("title") or it.url,
                "platform": it.platform or cand.get("platform") or "",
                "thumbnail": cand.get("thumbnail"), "channel": cand.get("channel"),
                "duration": cand.get("duration"), "views": cand.get("views"),
            })
        self.report = {"summary": a.summary, "items": items}
        self.emit("results", "📋 Natijalar tayyor", self.report)
        return "Saved. Now write your short final message to the user."
