"""JSON-lines logging with correlation context and secret redaction (NFR-07, NFR-09).

Every record carries run_id, correlation_id and client_order_id when set in the current
context. A redaction filter runs on every handler, so no secret reaches stdout or disk,
whether it arrives in the message, its arguments, extra fields or a traceback.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import re
import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

REDACTED = "[REDACTED]"

_run_id: ContextVar[str | None] = ContextVar("run_id", default=None)
_correlation_id: ContextVar[str | None] = ContextVar("correlation_id", default=None)
_client_order_id: ContextVar[str | None] = ContextVar("client_order_id", default=None)

# Values after these keys are redacted wherever they appear in text.
_KEY_VALUE = re.compile(
    r"(?i)(\b(?:access_token|request_token|api_key|api_secret|secret|password|passwd|token)"
    r"\b[\"']?\s*[:=]\s*[\"']?)([^\s\"',;&}]+)"
)
_AUTH_HEADER = re.compile(r"(?i)(authorization\s*[:=]\s*[\"']?(?:bearer|token)\s+)([^\s\"',;]+)")
_URL_PASSWORD = re.compile(r"(?i)([a-z][a-z0-9+.-]*://[^:/\s@]+:)([^@\s]+)(@)")

_SECRET_FIELD = re.compile(r"(?i)(secret|token|password|passwd|api_key|authorization)")

# Attributes every LogRecord has; anything else came from `extra=`.
_STANDARD_ATTRS = frozenset(
    vars(logging.LogRecord("x", logging.INFO, "x", 0, "x", None, None)).keys()
) | {"message", "asctime", "taskName"}


@contextmanager
def log_context(
    *,
    run_id: str | None = None,
    correlation_id: str | None = None,
    client_order_id: str | None = None,
) -> Iterator[None]:
    """Bind ids to every log record emitted inside the block (asyncio-task safe)."""
    tokens = []
    if run_id is not None:
        tokens.append((_run_id, _run_id.set(run_id)))
    if correlation_id is not None:
        tokens.append((_correlation_id, _correlation_id.set(correlation_id)))
    if client_order_id is not None:
        tokens.append((_client_order_id, _client_order_id.set(client_order_id)))
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


class Redactor:
    """Removes known secret values and secret-shaped patterns from text."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        # Longest first so a secret containing another is removed whole. Very short values are
        # skipped: redacting "a" everywhere would destroy logs without protecting anything.
        self._secrets = sorted({s for s in secrets if len(s) >= 4}, key=len, reverse=True)

    def add(self, secrets: Iterable[str]) -> None:
        self._secrets = sorted(
            {*self._secrets, *(s for s in secrets if len(s) >= 4)}, key=len, reverse=True
        )

    def text(self, value: str) -> str:
        for secret in self._secrets:
            value = value.replace(secret, REDACTED)
        value = _AUTH_HEADER.sub(rf"\1{REDACTED}", value)
        value = _URL_PASSWORD.sub(rf"\1{REDACTED}\3", value)
        return _KEY_VALUE.sub(rf"\1{REDACTED}", value)

    def value(self, key: str, value: Any) -> Any:
        if _SECRET_FIELD.search(key) and value is not None:
            return REDACTED
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {k: self.value(str(k), v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [self.value(key, v) for v in value]
        return value


class RedactionFilter(logging.Filter):
    """Rewrites each record in place before any handler formats it."""

    def __init__(self, redactor: Redactor) -> None:
        super().__init__()
        self.redactor = redactor

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self.redactor.text(record.getMessage())
        record.args = None
        if record.exc_info:
            formatter = logging.Formatter()
            record.exc_text = self.redactor.text(formatter.formatException(record.exc_info))
            record.exc_info = None
        if record.stack_info:
            record.stack_info = self.redactor.text(record.stack_info)
        for key in list(vars(record)):
            if key not in _STANDARD_ATTRS:
                setattr(record, key, self.redactor.value(key, getattr(record, key)))
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, var in (
            ("run_id", _run_id),
            ("correlation_id", _correlation_id),
            ("client_order_id", _client_order_id),
        ):
            value = var.get()
            if value is not None:
                payload[key] = value
        for key, value in vars(record).items():
            if key not in _STANDARD_ATTRS and key not in payload:
                payload[key] = value
        if record.exc_text:
            payload["exc"] = record.exc_text
        if record.stack_info:
            payload["stack"] = record.stack_info
        return json.dumps(payload, default=str, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    """Human-readable format for backtests and local runs."""

    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)-7s %(name)s: %(message)s")


def configure_logging(
    *,
    level: str = "INFO",
    json_format: bool = True,
    secrets: Iterable[str] = (),
    stream: TextIO | None = None,
    file_path: Path | None = None,
    max_bytes: int = 50 * 1024 * 1024,
    backups: int = 40,
) -> Redactor:
    """Configure the root logger once at process start. Returns the redactor so callers can
    register secrets that appear later, such as the daily Kite access token."""
    redactor = Redactor(secrets)
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter() if json_format else TextFormatter())
    handler.addFilter(RedactionFilter(redactor))
    root = logging.getLogger()
    for old in list(root.handlers):
        root.removeHandler(old)
    root.addHandler(handler)
    if file_path is not None:
        try:  # a log file that cannot be opened must never stop the process
            file_path.parent.mkdir(parents=True, exist_ok=True)
            fh = logging.handlers.RotatingFileHandler(
                file_path, maxBytes=max_bytes, backupCount=backups, encoding="utf-8"
            )
            fh.setFormatter(JsonFormatter() if json_format else TextFormatter())
            fh.addFilter(RedactionFilter(redactor))
            root.addHandler(fh)
        except OSError as exc:
            logging.getLogger(__name__).warning("log file %s unavailable: %s", file_path, exc)
    root.setLevel(level)
    logging.getLogger("alembic").setLevel(logging.WARNING)
    logging.captureWarnings(True)
    return redactor


__all__ = [
    "REDACTED",
    "JsonFormatter",
    "RedactionFilter",
    "Redactor",
    "configure_logging",
    "log_context",
]
