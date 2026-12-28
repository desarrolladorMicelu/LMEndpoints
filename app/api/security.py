"""Seguridad HTTP: autenticación de solicitudes GHL y rate limiting."""

from __future__ import annotations

import threading
import time
from collections import defaultdict

from app.core.config import Settings
from app.core.security import constant_time_equals


class RateLimiter:
    """Rate limiter de ventana deslizante en memoria (por instancia)."""

    def __init__(self, settings: Settings) -> None:
        self.max_requests = settings.rate_limit_max_requests
        self.window_seconds = settings.rate_limit_window_seconds
        self._lock = threading.Lock()
        self._hits: dict[str, list[float]] = defaultdict(list)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            hits = [ts for ts in self._hits[key] if ts > cutoff]
            if len(hits) >= self.max_requests:
                self._hits[key] = hits
                return False
            hits.append(now)
            self._hits[key] = hits
            return True


def api_key_is_valid(provided: str | None, settings: Settings) -> bool:
    if not provided:
        return False
    return constant_time_equals(provided.strip(), settings.integration_api_key)
