"""Config loading, layering, hard ceilings and secret handling."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

from algot.settings import (
    HARD_MAX_OPEN_POSITIONS,
    HARD_VENTURE_STOP_INR,
    ConfigError,
    load_settings,
)
from tests.conftest import CONFIG_DIR


def _write_config(tmp_path: Path, override: dict[str, Any], env: str = "paper") -> Path:
    base = yaml.safe_load((CONFIG_DIR / "base.yaml").read_text())
    (tmp_path / "base.yaml").write_text(yaml.safe_dump(base))
    (tmp_path / f"{env}.yaml").write_text(yaml.safe_dump(override))
    return tmp_path


@pytest.mark.parametrize("env", ["backtest", "paper"])
def test_repo_config_loads_for_each_environment(env: str) -> None:
    s = load_settings(env, CONFIG_DIR, environ={})
    assert s.config.environment == env
    assert s.config.capital.capital_inr == Decimal("100000")
    assert s.config.capital.venture_stop_inr == HARD_VENTURE_STOP_INR
    assert s.config.product == "MIS"


def test_environment_file_overrides_base(tmp_path: Path) -> None:
    cfg = _write_config(tmp_path, {"risk": {"max_open_positions": 2}})
    s = load_settings("paper", cfg, environ={})
    assert s.config.risk.max_open_positions == 2
    assert s.config.risk.daily_loss_cap_inr == Decimal("1500")  # untouched sibling kept


def test_config_hash_is_stable_and_changes_with_content(tmp_path: Path) -> None:
    a = load_settings("paper", CONFIG_DIR, environ={})
    b = load_settings("paper", CONFIG_DIR, environ={"ALGOT_KITE_API_KEY": "abcd1234"})
    assert a.config_hash == b.config_hash  # secrets are not part of the config hash
    changed = load_settings(
        "paper", _write_config(tmp_path, {"risk": {"max_orders_per_day": 39}}), environ={}
    )
    assert changed.config_hash != a.config_hash


@pytest.mark.req("A-HARD-CEILINGS")
@pytest.mark.parametrize(
    ("override", "fragment"),
    [
        ({"capital": {"venture_stop_inr": 30000}}, "venture_stop_inr"),
        ({"capital": {"leverage": 2}}, "leverage"),
        ({"risk": {"max_open_positions": HARD_MAX_OPEN_POSITIONS + 1}}, "max_open_positions"),
        ({"risk": {"max_order_notional_inr": 200000}}, "max_order_notional_inr"),
        ({"session": {"flatten": "15:25", "flatten_escalate": "15:26"}}, "hard order window"),
        ({"session": {"entry_window_start": "09:10"}}, "hard order window"),
        ({"product": "CNC"}, "product"),
        ({"oms": {"modify_soft_cap": 25}}, "modify_soft_cap"),
    ],
)
def test_hard_ceilings_cannot_be_raised_by_config(
    tmp_path: Path, override: dict[str, Any], fragment: str
) -> None:
    with pytest.raises(ConfigError, match=fragment):
        load_settings("paper", _write_config(tmp_path, override), environ={})


@pytest.mark.parametrize(
    ("override", "fragment"),
    [
        ({"session": {"entry_window_end": "09:19"}}, "strictly increasing"),
        ({"exit_pricing": {"ladder_offsets_pct": [0.5, 0.25]}}, "strictly increasing"),
        ({"exit_pricing": {"ladder_offsets_pct": [0, 0.5]}}, "positive"),
        ({"exit_pricing": {"step_seconds": 10, "escalate_seconds": 5}}, "escalate_seconds"),
        ({"risk": {"daily_loss_cap_inr": 25000}}, "daily_loss_cap_inr"),
        ({"capital": {"capital_inr": 50000}}, "max_order_notional_inr"),
        ({"risk": {"unexpected_key": 1}}, "unexpected_key"),
    ],
)
def test_inconsistent_config_is_rejected(
    tmp_path: Path, override: dict[str, Any], fragment: str
) -> None:
    with pytest.raises(ConfigError, match=fragment):
        load_settings("paper", _write_config(tmp_path, override), environ={})


@pytest.mark.req("NFR-07")
@pytest.mark.parametrize(
    "override",
    [
        {"kite_api_secret": "x"},
        {"telegram": {"bot_token": "x"}},
        {"database": {"password": "x"}},
        {"brokers": [{"api_key": "x"}]},
    ],
)
def test_secrets_in_yaml_are_refused(tmp_path: Path, override: dict[str, Any]) -> None:
    with pytest.raises(ConfigError, match="secret-like keys"):
        load_settings("paper", _write_config(tmp_path, override), environ={})


@pytest.mark.req("NFR-07")
def test_repo_config_files_contain_no_secrets() -> None:
    for path in CONFIG_DIR.glob("*.yaml"):
        text = path.read_text().lower()
        for word in ("secret", "token", "password", "api_key"):
            # Comments may mention secrets; keys may not (enforced by the loader too).
            for line in text.splitlines():
                key = line.split("#", 1)[0]
                assert word not in key, f"{path.name}: {line}"


def test_secrets_come_from_environment() -> None:
    s = load_settings(
        "paper",
        CONFIG_DIR,
        environ={"ALGOT_DATABASE_URL": "postgresql://u:pw@h/db", "OTHER": "ignored"},
    )
    assert s.require_database_url() == "postgresql://u:pw@h/db"
    assert "pw" not in repr(s.secrets)
    assert "postgresql://u:pw@h/db" in s.secrets.values()
    assert "postgresql://u:pw@h/db" not in s.config_text


def test_missing_database_url_is_a_config_error() -> None:
    s = load_settings("paper", CONFIG_DIR, environ={})
    with pytest.raises(ConfigError, match="ALGOT_DATABASE_URL"):
        s.require_database_url()


def test_secrets_default_to_process_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALGOT_TELEGRAM_BOT_TOKEN", "tg-token-123")
    s = load_settings("paper", CONFIG_DIR)
    assert s.secrets.telegram_bot_token is not None
    assert s.secrets.telegram_bot_token.get_secret_value() == "tg-token-123"


LIVE_SECRETS = {
    "ALGOT_DATABASE_URL": "postgresql://u:p@h/db",
    "ALGOT_KITE_API_KEY": "key12345",
    "ALGOT_KITE_API_SECRET": "secret12345",
}


def test_live_requires_explicit_confirmation() -> None:
    with pytest.raises(ConfigError, match="--confirm-live"):
        load_settings("live", CONFIG_DIR, environ=LIVE_SECRETS)


def test_live_requires_broker_secrets() -> None:
    with pytest.raises(ConfigError, match="ALGOT_KITE_API_SECRET"):
        load_settings(
            "live",
            CONFIG_DIR,
            live_confirmed=True,
            environ={k: v for k, v in LIVE_SECRETS.items() if k != "ALGOT_KITE_API_SECRET"},
        )


def test_live_loads_when_confirmed_with_secrets() -> None:
    s = load_settings("live", CONFIG_DIR, live_confirmed=True, environ=LIVE_SECRETS)
    assert s.config.environment == "live"
    assert s.live_confirmed


@pytest.mark.parametrize(
    ("setup", "fragment"),
    [
        ("missing", "config file not found"),
        ("bad_yaml", "invalid YAML"),
        ("not_mapping", "mapping at the top level"),
    ],
)
def test_unreadable_config_files(tmp_path: Path, setup: str, fragment: str) -> None:
    (tmp_path / "base.yaml").write_text((CONFIG_DIR / "base.yaml").read_text())
    if setup == "bad_yaml":
        (tmp_path / "paper.yaml").write_text("risk: [unclosed")
    elif setup == "not_mapping":
        (tmp_path / "paper.yaml").write_text("- a\n- b\n")
    with pytest.raises(ConfigError, match=fragment):
        load_settings("paper", tmp_path, environ={})


def test_empty_environment_file_is_allowed(tmp_path: Path) -> None:
    (tmp_path / "base.yaml").write_text((CONFIG_DIR / "base.yaml").read_text())
    (tmp_path / "paper.yaml").write_text("")
    assert load_settings("paper", tmp_path, environ={}).config.environment == "paper"


def test_unknown_environment() -> None:
    with pytest.raises(ConfigError, match="unknown environment"):
        load_settings("prod", CONFIG_DIR, environ={})
