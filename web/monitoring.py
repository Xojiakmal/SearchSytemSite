"""Monitoring: tizim resurslari, Prometheus metrikalari, oddiy rate limiter."""

from __future__ import annotations

import os
import threading
import time
from collections import defaultdict, deque

import psutil
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram, generate_latest

from web.config import get_settings

STARTED_AT = time.time()
REGISTRY = CollectorRegistry()
HTTP_REQUESTS = Counter("web_http_requests_total", "HTTP so'rovlar", ["method", "route", "status"], registry=REGISTRY)
HTTP_LATENCY = Histogram("web_http_request_seconds", "HTTP javob vaqti", ["route"], registry=REGISTRY,
                         buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10))
AGENT_ACTIVE = Gauge("web_agent_active", "Hozir ishlayotgan agentlar", registry=REGISTRY)
AGENT_RUNS = Gauge("web_agent_runs_24h", "Oxirgi 24 soatdagi agent sessiyalari", ["status"], registry=REGISTRY)
AGENT_TOKENS = Gauge("web_agent_tokens_24h", "Oxirgi 24 soatdagi AI tokenlari", ["kind"], registry=REGISTRY)
CPU = Gauge("web_system_cpu_percent", "CPU %", registry=REGISTRY)
MEM = Gauge("web_system_memory_percent", "RAM %", registry=REGISTRY)
DISK = Gauge("web_system_disk_percent", "Disk %", registry=REGISTRY)


def system_stats() -> dict:
    s = get_settings()
    proc = psutil.Process(os.getpid())
    vm = psutil.virtual_memory()
    disk = psutil.disk_usage(str(s.data_dir))
    return {
        "cpu_percent": psutil.cpu_percent(interval=None),
        "cpu_count": psutil.cpu_count(),
        "load_avg": [round(x, 2) for x in os.getloadavg()] if hasattr(os, "getloadavg") else None,
        "mem_percent": vm.percent,
        "mem_used_mb": round(vm.used / 2**20),
        "mem_total_mb": round(vm.total / 2**20),
        "disk_percent": disk.percent,
        "disk_free_gb": round(disk.free / 2**30, 1),
        "process_rss_mb": round(proc.memory_info().rss / 2**20, 1),
        "process_threads": proc.num_threads(),
        "uptime_seconds": int(time.time() - STARTED_AT),
    }


def render_metrics(agent_active: int, agent_stats: dict) -> tuple[bytes, str]:
    sysd = system_stats()
    CPU.set(sysd["cpu_percent"])
    MEM.set(sysd["mem_percent"])
    DISK.set(sysd["disk_percent"])
    AGENT_ACTIVE.set(agent_active)
    for status in ("queued", "running", "done", "failed", "cancelled"):
        AGENT_RUNS.labels(status).set(agent_stats.get("by_status", {}).get(status, 0))
    for kind in ("input", "output", "cache_read"):
        AGENT_TOKENS.labels(kind).set(agent_stats.get(f"{kind}_tokens", 0))
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST


class RateLimiter:
    """Sirpanuvchi oyna: `key` uchun `window` soniyada ko'pi bilan `limit` ta so'rov."""

    def __init__(self, limit: int, window: float):
        self.limit, self.window = limit, window
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str) -> bool:
        """True — ruxsat; False — limit oshdi."""
        if self.limit <= 0:
            return True
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] > self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            if len(self._hits) > 10_000:  # xotirani tozalash
                for k in [k for k, v in self._hits.items() if not v]:
                    self._hits.pop(k, None)
            return True
