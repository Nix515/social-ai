import json
import logging
import re
import sys
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone

from fastapi import Request

correlation_id: ContextVar[str] = ContextVar("correlation_id", default="-")
_SECRET_PATTERN = re.compile(
    r"(?i)\b(access[_ -]?token|refresh[_ -]?token|authorization|client[_ -]?secret)"
    r"(\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;}]+)"
)
_BEARER_PATTERN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*")


def redact_secrets(value: str) -> str:
    value = _BEARER_PATTERN.sub("Bearer [REDACTED]", value)
    return _SECRET_PATTERN.sub(r"\1\2[REDACTED]", value)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        message = redact_secrets(record.getMessage())
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": message,
            "correlation_id": correlation_id.get(),
        }
        if record.exc_info:
            payload["exception"] = redact_secrets(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=True)


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())


async def correlation_middleware(request: Request, call_next):
    value = request.headers.get("x-correlation-id") or str(uuid.uuid4())
    token = correlation_id.set(value[:128])
    try:
        response = await call_next(request)
        response.headers["x-correlation-id"] = correlation_id.get()
        return response
    finally:
        correlation_id.reset(token)
