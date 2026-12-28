"""Logging estructurado con redacción de datos sensibles."""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog

SENSITIVE_KEY_PARTS = (
    "token",
    "secret",
    "password",
    "authorization",
    "api_key",
    "apikey",
    "codigo_servicio",
    "credential",
    "fullname",
    "full_name",
    "patientid",
    "patient_id",
    "idpaciente",
    "name",
)

REDACTED = "***REDACTED***"


def _redact_value(key: str, value: Any) -> Any:
    lowered = key.lower()
    if any(part in lowered for part in SENSITIVE_KEY_PARTS):
        if key.lower() in {"patientreference", "patient_reference"}:
            return value
        return REDACTED
    if isinstance(value, dict):
        return {k: _redact_value(str(k), v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_value(key, item) for item in value]
    return value


def redact_event(_logger: Any, _method: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    for key in list(event_dict.keys()):
        if key in {"event", "level", "timestamp", "logger", "requestId", "request_id"}:
            continue
        event_dict[key] = _redact_value(str(key), event_dict[key])
    return event_dict


def configure_logging(level: str, *, json_logs: bool = True) -> None:
    shared_processors = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        redact_event,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]
    if json_logs:
        renderer: Any = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.dev.ConsoleRenderer(colors=False)

    structlog.configure(
        processors=[*shared_processors, renderer],
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, level.upper(), logging.INFO)
        ),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )

    # Silenciar logs ruidosos de librerías (evita credenciales/URLs con datos).
    for noisy in ("httpx", "httpcore", "uvicorn.access", "mcp", "mcp.server"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str = "lm") -> Any:
    return structlog.get_logger(name)
