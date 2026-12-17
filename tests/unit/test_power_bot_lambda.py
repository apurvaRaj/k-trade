"""deploy/aws/power-bot: the Lambda that starts the server from Telegram (ADR-0028)."""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "deploy" / "aws" / "power-bot" / "lambda_function.py"
NOW = 1_797_593_400.0  # Fri 18 Dec 2026 17:00 IST
ENV = {"INSTANCE_ID": "i-0825d9c228688dc8a", "ALLOWED_CHAT_ID": "4242", "WEBHOOK_SECRET": "s3cr3t"}


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("algot_power_bot", SRC)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


bot = _load()


class FakeEc2:
    def __init__(self, state: str = "stopped", *, fail: bool = False) -> None:
        self.state = state
        self.fail = fail
        self.started: list[list[str]] = []

    def describe_instances(self, *, InstanceIds: list[str]) -> dict[str, Any]:
        if self.fail:
            raise PermissionError("denied")
        assert InstanceIds == [ENV["INSTANCE_ID"]]
        return {"Reservations": [{"Instances": [{"State": {"Name": self.state}}]}]}

    def start_instances(self, *, InstanceIds: list[str]) -> dict[str, Any]:
        self.started.append(InstanceIds)
        return {"StartingInstances": [{"CurrentState": {"Name": "pending"}}]}


def _event(
    text: str,
    *,
    chat: int = 4242,
    age_s: int = 5,
    secret: str = ENV["WEBHOOK_SECRET"],
    b64: bool = False,
) -> dict[str, Any]:
    update = {"update_id": 1, "message": {"chat": {"id": chat}, "date": NOW - age_s, "text": text}}
    body = json.dumps(update)
    return {
        "headers": {"x-telegram-bot-api-secret-token": secret},
        "body": base64.b64encode(body.encode()).decode() if b64 else body,
        "isBase64Encoded": b64,
    }


def _call(event: dict[str, Any], ec2: FakeEc2) -> tuple[int, dict[str, Any]]:
    out = bot.respond(event, env=ENV, ec2_factory=lambda: ec2, now=NOW)
    return out["statusCode"], json.loads(out["body"])


def test_startserver_starts_only_the_configured_stopped_instance() -> None:
    ec2 = FakeEc2("stopped")
    status, body = _call(_event("/startserver@AlgoTPowerBot", b64=True), ec2)
    assert status == 200
    assert ec2.started == [[ENV["INSTANCE_ID"]]]
    assert body["method"] == "sendMessage"
    assert body["chat_id"] == 4242
    assert body["text"].startswith("Starting the server (pending)")


@pytest.mark.parametrize(
    ("state", "expect"),
    [
        ("running", "already running"),
        ("stopping", "once it has stopped"),
        ("pending", "once it has stopped"),
        ("shutting-down", "not starting it"),
    ],
)
def test_startserver_leaves_other_states_alone(state: str, expect: str) -> None:
    ec2 = FakeEc2(state)
    _, body = _call(_event("/startserver"), ec2)
    assert expect in body["text"]
    assert ec2.started == []


def test_server_reports_state_and_unknown_commands_get_help() -> None:
    _, body = _call(_event("/server"), FakeEc2("running"))
    assert body["text"] == "Server is running (17:00 IST)."
    ec2 = FakeEc2()
    _, body = _call(_event("/start"), ec2)  # Telegram's first-contact command never starts it
    assert body["text"] == bot.HELP
    _, body = _call(_event("hello"), ec2)
    assert body["text"] == bot.HELP
    assert ec2.started == []


def test_wrong_secret_is_403_and_does_nothing() -> None:
    ec2 = FakeEc2()
    assert _call(_event("/startserver", secret="nope"), ec2) == (403, {})
    no_header = {"body": _event("/startserver")["body"]}
    assert _call(no_header, ec2) == (403, {})
    out = bot.respond(
        _event("/startserver"), env={**ENV, "WEBHOOK_SECRET": ""}, ec2_factory=lambda: ec2, now=NOW
    )
    assert out["statusCode"] == 403
    assert ec2.started == []


def test_other_chats_are_silent_and_stale_messages_refused() -> None:
    ec2 = FakeEc2()
    assert _call(_event("/startserver", chat=999), ec2) == (200, {})
    _, body = _call(_event("/startserver", age_s=600), ec2)
    assert "too old" in body["text"]
    assert ec2.started == []


def test_bad_body_and_aws_errors_are_answered_not_raised() -> None:
    event = _event("/startserver")
    event["body"] = "not json"
    assert _call(event, FakeEc2()) == (200, {})
    _, body = _call(_event("/startserver"), FakeEc2(fail=True))
    assert body["text"] == (
        "EC2 refused: PermissionError. Check the function's log and permissions."
    )


def test_parse_command_and_policies() -> None:
    assert bot.parse_command(" /StartServer@x now") == "startserver"
    assert bot.parse_command("/") is None
    assert bot.parse_command("startserver") is None
    policy = json.loads((SRC.parent / "lambda-policy.json").read_text())
    actions = {s["Action"]: s["Resource"] for s in policy["Statement"]}
    assert set(actions) == {"ec2:StartInstances", "ec2:DescribeInstances"}  # no stop, no *
    assert actions["ec2:StartInstances"].endswith(":instance/INSTANCE_ID")
    stop = json.loads((ROOT / "deploy" / "aws" / "self-stop-policy.json").read_text())
    (only,) = stop["Statement"]
    assert only["Action"] == "ec2:StopInstances"
    assert only["Resource"].endswith(":instance/INSTANCE_ID")
