"""Loglash: konsol + aylanuvchi fayllar.

data/logs/web.log         — barcha jarayonlar
data/logs/web.errors.log  — faqat xatolar
data/logs/agent.jsonl     — agentning har bir qadami (JSON qatorlar: asbob, davomiylik, tokenlar, xato)
"""

from __future__ import annotations

import json
import logging
import logging.handlers
from datetime import datetime, timezone

from web.config import get_settings

_configured = False
agent_log = logging.getLogger("web.agent.events")


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "msg": record.getMessage()}
        payload.update(getattr(record, "data", {}) or {})
        return json.dumps(payload, ensure_ascii=False, default=str)


def setup_logging() -> None:
    global _configured
    if _configured:
        return
    _configured = True
    s = get_settings()
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(s.log_level.upper())

    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root.addHandler(console)

    main = logging.handlers.RotatingFileHandler(s.log_dir / "web.log", maxBytes=10_000_000, backupCount=5, encoding="utf-8")
    main.setFormatter(fmt)
    root.addHandler(main)

    errors = logging.handlers.RotatingFileHandler(s.log_dir / "web.errors.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    errors.setLevel(logging.ERROR)
    errors.setFormatter(fmt)
    root.addHandler(errors)

    events = logging.handlers.RotatingFileHandler(s.log_dir / "agent.jsonl", maxBytes=20_000_000, backupCount=5, encoding="utf-8")
    events.setFormatter(_JsonFormatter())
    agent_log.addHandler(events)
    agent_log.propagate = False
    agent_log.setLevel(logging.INFO)

    for noisy in ("httpx", "httpcore", "anthropic", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def log_agent_event(run_id: str, event: str, **data) -> None:
    agent_log.info(event, extra={"data": {"run_id": run_id, "event": event, **data}})
