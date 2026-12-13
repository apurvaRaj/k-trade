"""JSON logging, correlation context and secret redaction."""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from algot.observability import REDACTED, Redactor, configure_logging, log_context

SECRET = "kite-secret-9f8e7d6c"


@pytest.fixture
def stream() -> Iterator[io.StringIO]:
    buf = io.StringIO()
    root = logging.getLogger()
    saved = (list(root.handlers), root.level)
    configure_logging(level="DEBUG", json_format=True, secrets=[SECRET], stream=buf)
    yield buf
    root.handlers[:] = saved[0]
    root.setLevel(saved[1])


def _lines(buf: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in buf.getvalue().splitlines()]


def test_json_lines_with_context(stream: io.StringIO) -> None:
    log = logging.getLogger("algot.test")
    with log_context(run_id="run-1", correlation_id="corr-1"):
        with log_context(client_order_id="S123"):
            log.info("placed %s", "order", extra={"qty": 5})
        log.warning("outside order")
    log.info("no context")
    first, second, third = _lines(stream)
    assert first["msg"] == "placed order"
    assert first["level"] == "INFO"
    assert first["logger"] == "algot.test"
    assert first["run_id"] == "run-1"
    assert first["correlation_id"] == "corr-1"
    assert first["client_order_id"] == "S123"
    assert first["qty"] == 5
    assert str(first["ts"]).endswith("+00:00")
    assert "client_order_id" not in second
    assert second["run_id"] == "run-1"
    assert "run_id" not in third


@pytest.mark.req("NFR-07")
def test_known_secret_value_never_logged(stream: io.StringIO) -> None:
    log = logging.getLogger("algot.test")
    log.info("using key %s", SECRET)
    log.info("payload", extra={"response": {"data": f"x{SECRET}y"}, "items": [SECRET]})
    try:
        raise RuntimeError(f"auth failed for {SECRET}")
    except RuntimeError:
        log.exception("broker error")
    output = stream.getvalue()
    assert SECRET not in output
    assert REDACTED in output
    assert "RuntimeError" in output  # traceback kept, secret removed


@pytest.mark.req("NFR-07")
@pytest.mark.parametrize(
    ("message", "leak"),
    [
        ("access_token=abc123xyz&x=1", "abc123xyz"),
        ('{"api_secret": "s3cr3tvalue"}', "s3cr3tvalue"),
        ("Authorization: token key:tok987654", "key:tok987654"),
        ("Authorization: Bearer eyJhbGciOi", "eyJhbGciOi"),
        ("connecting to postgresql://algot:dbpass42@localhost/algot", "dbpass42"),
        ("request_token: rq-55555", "rq-55555"),
    ],
)
def test_secret_shaped_patterns_redacted(stream: io.StringIO, message: str, leak: str) -> None:
    logging.getLogger("algot.test").info(message)
    output = stream.getvalue()
    assert leak not in output
    assert REDACTED in output


@pytest.mark.req("NFR-07")
def test_secret_named_extra_fields_redacted(stream: io.StringIO) -> None:
    logging.getLogger("algot.test").info(
        "session", extra={"access_token": "whatever", "headers": {"Authorization": "x"}}
    )
    (line,) = _lines(stream)
    assert line["access_token"] == REDACTED
    assert line["headers"] == {"Authorization": REDACTED}


def test_secrets_registered_later_are_redacted() -> None:
    buf = io.StringIO()
    root = logging.getLogger()
    saved = (list(root.handlers), root.level)
    try:
        redactor = configure_logging(json_format=False, stream=buf)
        redactor.add(["daily-token-0001"])
        logging.getLogger("algot.test").warning("token daily-token-0001 stored")
    finally:
        root.handlers[:] = saved[0]
        root.setLevel(saved[1])
    assert "daily-token-0001" not in buf.getvalue()
    assert "WARNING" in buf.getvalue()  # text format used


def test_redactor_ignores_trivially_short_values() -> None:
    r = Redactor(["ab", "longer-secret"])
    assert r.text("ab longer-secret") == f"ab {REDACTED}"


def test_stack_info_redacted(stream: io.StringIO) -> None:
    logging.getLogger("algot.test").info("with stack %s", SECRET, stack_info=True)
    (line,) = _lines(stream)
    assert "stack" in line
    assert SECRET not in json.dumps(line)


def test_rotating_log_file_keeps_a_bounded_number_of_files(tmp_path: Path) -> None:
    path = tmp_path / "logs" / "engine.log"
    configure_logging(file_path=path, max_bytes=2_000, backups=2, stream=io.StringIO())
    for i in range(200):
        logging.getLogger("t").info("line %d %s", i, "x" * 50)
    files = sorted(p.name for p in path.parent.iterdir())
    assert files == ["engine.log", "engine.log.1", "engine.log.2"]
    assert json.loads(path.read_text().splitlines()[-1])["msg"].startswith("line 199")


def test_an_unwritable_log_file_never_stops_the_process(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    configure_logging(file_path=blocker / "engine.log", stream=io.StringIO())
    logging.getLogger("t").info("still logging")
