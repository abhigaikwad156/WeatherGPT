"""Bounded, process-local performance summaries for chatbot requests."""

import logging
from collections import Counter, deque
from threading import Lock

logger = logging.getLogger(__name__)
_lock = Lock()
_chat_durations_ms: deque[float] = deque(maxlen=1000)
_cache_lookups: Counter[str] = Counter()
_cache_hits: Counter[str] = Counter()


def record_chat_request(duration_ms: float) -> None:
    with _lock:
        _chat_durations_ms.append(duration_ms)
        ordered = sorted(_chat_durations_ms)
        p50 = _percentile(ordered, 0.50)
        p95 = _percentile(ordered, 0.95)
        samples = len(ordered)
    logger.info(
        "chat request complete duration_ms=%d p50_ms=%d p95_ms=%d latency_sample_count=%d",
        round(duration_ms),
        round(p50),
        round(p95),
        samples,
    )


def record_cache_lookup(cache_name: str, *, hit: bool) -> None:
    with _lock:
        _cache_lookups[cache_name] += 1
        if hit:
            _cache_hits[cache_name] += 1
        lookups = _cache_lookups[cache_name]
        hits = _cache_hits[cache_name]
    logger.info(
        "cache lookup cache=%s outcome=%s hit_rate=%.3f lookup_count=%d",
        cache_name,
        "hit" if hit else "miss",
        hits / lookups,
        lookups,
    )


def _percentile(ordered: list[float], percentile: float) -> float:
    return ordered[max(0, min(len(ordered) - 1, int(len(ordered) * percentile + 0.5) - 1))]
