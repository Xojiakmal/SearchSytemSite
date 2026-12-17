"""Saytning o'z bazasi: agent sessiyalari (runs) va ularning qadamlari (steps)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text, create_engine, event, func, select, update
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from web.config import get_settings


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class AgentRun(Base):
    __tablename__ = "agent_runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # queued | running | done | failed | cancelled
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    mode: Mapped[str] = mapped_column(String(8), default="auto")  # auto = topish + kesish, find = faqat topish
    prompt: Mapped[str] = mapped_column(Text)
    options: Mapped[dict] = mapped_column(JSON, default=dict)
    client_key: Mapped[str] = mapped_column(String(64), default="", index=True)
    model: Mapped[str] = mapped_column(String(64), default="")
    summary: Mapped[str | None] = mapped_column(Text)
    results: Mapped[dict] = mapped_column(JSON, default=dict)  # {"items": [...], "clips": [...], "candidates": [...]}
    messages: Mapped[list] = mapped_column(JSON, default=list)  # Claude suhbati (davom ettirish uchun)
    container_id: Mapped[str | None] = mapped_column(String(128))
    error_code: Mapped[str | None] = mapped_column(String(48))
    error_message: Mapped[str | None] = mapped_column(Text)
    turns: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int | None] = mapped_column(Integer)


class AgentStep(Base):
    __tablename__ = "agent_steps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(32), ForeignKey("agent_runs.id", ondelete="CASCADE"), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # status | user | thinking | text | tool | videos | clip | results | error | done
    kind: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict] = mapped_column(JSON, default=dict)


_engine = None
_Session = None


def _make_engine():
    url = get_settings().database_url
    kwargs: dict[str, Any] = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
    eng = create_engine(url, **kwargs)
    if url.startswith("sqlite"):
        @event.listens_for(eng, "connect")
        def _pragma(conn, _rec):  # WAL: bir vaqtda o'qish va yozish
            cur = conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()
    return eng


def get_sessionmaker():
    global _engine, _Session
    if _Session is None:
        _engine = _make_engine()
        _Session = sessionmaker(_engine, expire_on_commit=False)
    return _Session


def init_db() -> None:
    get_sessionmaker()
    Base.metadata.create_all(_engine)


def reset_engine() -> None:
    """Testlar uchun."""
    global _engine, _Session
    if _engine is not None:
        _engine.dispose()
    _engine = _Session = None


# ------------------------------------------------------------------ repo
def create_run(prompt: str, *, mode: str, options: dict, client_key: str, model: str) -> AgentRun:
    with get_sessionmaker()() as s:
        run = AgentRun(prompt=prompt, mode=mode, options=options, client_key=client_key, model=model,
                       results={}, messages=[])
        s.add(run)
        s.commit()
        return run


def get_run(run_id: str) -> AgentRun | None:
    with get_sessionmaker()() as s:
        return s.get(AgentRun, run_id)


def update_run(run_id: str, **fields) -> None:
    with get_sessionmaker()() as s:
        s.execute(update(AgentRun).where(AgentRun.id == run_id).values(**fields))
        s.commit()


def add_usage(run_id: str, *, turns: int = 0, tool_calls: int = 0, input_tokens: int = 0, output_tokens: int = 0,
              cache_read_tokens: int = 0) -> None:
    with get_sessionmaker()() as s:
        s.execute(update(AgentRun).where(AgentRun.id == run_id).values(
            turns=AgentRun.turns + turns, tool_calls=AgentRun.tool_calls + tool_calls,
            input_tokens=AgentRun.input_tokens + input_tokens, output_tokens=AgentRun.output_tokens + output_tokens,
            cache_read_tokens=AgentRun.cache_read_tokens + cache_read_tokens,
        ))
        s.commit()


def add_step(run_id: str, kind: str, title: str = "", data: dict | None = None) -> int:
    with get_sessionmaker()() as s:
        step = AgentStep(run_id=run_id, kind=kind, title=title[:2000], data=data or {})
        s.add(step)
        s.commit()
        return step.id


def steps_after(run_id: str, after_id: int = 0, limit: int = 500) -> list[AgentStep]:
    with get_sessionmaker()() as s:
        q = select(AgentStep).where(AgentStep.run_id == run_id, AgentStep.id > after_id).order_by(AgentStep.id).limit(limit)
        return list(s.scalars(q))


def list_runs(client_key: str | None = None, limit: int = 30) -> list[AgentRun]:
    with get_sessionmaker()() as s:
        q = select(AgentRun).order_by(AgentRun.created_at.desc()).limit(limit)
        if client_key is not None:
            q = q.where(AgentRun.client_key == client_key)
        return list(s.scalars(q))


def count_recent_runs(client_key: str, hours: int = 1) -> int:
    since = utcnow() - timedelta(hours=hours)
    with get_sessionmaker()() as s:
        return s.scalar(select(func.count()).select_from(AgentRun).where(
            AgentRun.client_key == client_key, AgentRun.created_at >= since)) or 0


def fail_stale_runs() -> int:
    """Server qayta ishga tushganda yarim qolgan sessiyalarni yopadi."""
    with get_sessionmaker()() as s:
        res = s.execute(update(AgentRun).where(AgentRun.status.in_(("queued", "running"))).values(
            status="failed", error_code="INTERRUPTED", finished_at=utcnow(),
            error_message="Server qayta ishga tushdi — agent to'xtatildi. Qaytadan yuboring."))
        s.commit()
        return res.rowcount or 0


def stats(hours: int = 24) -> dict[str, Any]:
    since = utcnow() - timedelta(hours=hours)
    with get_sessionmaker()() as s:
        rows = s.execute(
            select(AgentRun.status, func.count(), func.avg(AgentRun.duration_ms), func.sum(AgentRun.input_tokens),
                   func.sum(AgentRun.output_tokens), func.sum(AgentRun.cache_read_tokens), func.sum(AgentRun.tool_calls))
            .where(AgentRun.created_at >= since).group_by(AgentRun.status)
        ).all()
        errors = s.execute(
            select(AgentRun.error_code, func.count()).where(AgentRun.created_at >= since, AgentRun.error_code.is_not(None))
            .group_by(AgentRun.error_code)
        ).all()
    by_status = {r[0]: r[1] for r in rows}
    durations = [(r[1], r[2]) for r in rows if r[0] == "done" and r[2] is not None]
    return {
        "window_hours": hours,
        "runs": sum(by_status.values()),
        "by_status": by_status,
        "avg_duration_ms": int(durations[0][1]) if durations else None,
        "input_tokens": int(sum(r[3] or 0 for r in rows)),
        "output_tokens": int(sum(r[4] or 0 for r in rows)),
        "cache_read_tokens": int(sum(r[5] or 0 for r in rows)),
        "tool_calls": int(sum(r[6] or 0 for r in rows)),
        "errors": {r[0]: r[1] for r in errors},
    }
