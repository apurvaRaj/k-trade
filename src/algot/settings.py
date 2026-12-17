"""Layered, validated configuration.

Layers, later wins: ``config/base.yaml`` -> ``config/<env>.yaml`` -> environment variables.
Environment variables carry secrets only (``ALGOT_*``); YAML files must never hold secrets and
loading refuses any YAML key that looks like one.

Some limits are hard ceilings in code (architecture section 7): a config edit cannot raise
them. Changing a ceiling needs a code change, a pull request and an ADR.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import date, time
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# ---------------------------------------------------------------- hard ceilings (code, not config)
HARD_VENTURE_STOP_INR = Decimal("25000")
HARD_MAX_ORDER_NOTIONAL_INR = Decimal("100000")
HARD_MAX_OPEN_POSITIONS = 5
HARD_MAX_LEVERAGE = Decimal("1")
HARD_ORDER_WINDOW_START = time(9, 15)
HARD_ORDER_WINDOW_END = time(15, 20)
# Kite accepts at most 25 modifications of one order (ADR-0022); paper enforces the same.
HARD_MAX_MODIFICATIONS = 25
# Kite allows 10 order requests a second; NFR-11 asks for under 10 (addendum section 9).
HARD_MAX_ORDER_RATE_PER_SECOND = 9

ENVIRONMENTS = ("backtest", "paper", "live")
Environment = Literal["backtest", "paper", "live"]

_SECRET_KEY = re.compile(r"(secret|token|password|passwd|api_key|apikey|private_key)", re.I)


class ConfigError(Exception):
    """Configuration is missing, malformed or breaks a rule. The engine must not start."""


class _Section(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CapitalConfig(_Section):
    capital_inr: Decimal = Field(gt=0)
    leverage: Decimal = Field(gt=0)
    venture_stop_inr: Decimal = Field(gt=0)

    @model_validator(mode="after")
    def _ceilings(self) -> Self:
        if self.leverage > HARD_MAX_LEVERAGE:
            raise ValueError(f"leverage {self.leverage} exceeds hard ceiling {HARD_MAX_LEVERAGE}")
        if self.venture_stop_inr > HARD_VENTURE_STOP_INR:
            raise ValueError(
                f"venture_stop_inr {self.venture_stop_inr} exceeds hard ceiling "
                f"{HARD_VENTURE_STOP_INR}"
            )
        return self


class RiskConfig(_Section):
    risk_per_trade_pct: Decimal = Field(gt=0, le=Decimal("2"))
    daily_loss_cap_inr: Decimal = Field(gt=0)
    max_open_positions: int = Field(ge=1)
    max_orders_per_day: int = Field(ge=1)
    max_order_notional_inr: Decimal = Field(gt=0)
    entry_collar_pct: Decimal = Field(gt=0, le=Decimal("2"))
    max_consecutive_losses: int = Field(ge=1)
    data_stale_seconds: int = Field(ge=1)
    unknown_order_breaker_seconds: int = Field(ge=1)

    @model_validator(mode="after")
    def _ceilings(self) -> Self:
        if self.max_open_positions > HARD_MAX_OPEN_POSITIONS:
            raise ValueError(
                f"max_open_positions {self.max_open_positions} exceeds hard ceiling "
                f"{HARD_MAX_OPEN_POSITIONS}"
            )
        if self.max_order_notional_inr > HARD_MAX_ORDER_NOTIONAL_INR:
            raise ValueError(
                f"max_order_notional_inr {self.max_order_notional_inr} exceeds hard ceiling "
                f"{HARD_MAX_ORDER_NOTIONAL_INR}"
            )
        return self


class SessionConfig(_Section):
    """Trading-day phase times in IST."""

    timezone: Literal["Asia/Kolkata"] = "Asia/Kolkata"
    pre_open_prep: time
    universe_build: time
    entry_window_start: time
    entry_window_end: time
    flatten: time
    flatten_escalate: time
    close: time

    @model_validator(mode="after")
    def _order(self) -> Self:
        order_times = {
            "entry_window_start": self.entry_window_start,
            "entry_window_end": self.entry_window_end,
            "flatten": self.flatten,
            "flatten_escalate": self.flatten_escalate,
        }
        for name, value in order_times.items():
            if not HARD_ORDER_WINDOW_START <= value <= HARD_ORDER_WINDOW_END:
                raise ValueError(
                    f"{name} {value} is outside the hard order window "
                    f"{HARD_ORDER_WINDOW_START}-{HARD_ORDER_WINDOW_END}"
                )
        sequence = [
            self.pre_open_prep,
            self.universe_build,
            self.entry_window_start,
            self.entry_window_end,
            self.flatten,
            self.flatten_escalate,
            self.close,
        ]
        if sequence != sorted(sequence) or len(set(sequence)) != len(sequence):
            raise ValueError("session times must be strictly increasing in phase order")
        return self


class ExitPricingConfig(_Section):
    """Exit price ladder (addendum P0-01, P0-10). Exits bypass the entry collar, never the band."""

    ladder_offsets_pct: tuple[Decimal, ...] = Field(min_length=1)
    step_seconds: int = Field(ge=1)
    escalate_seconds: int = Field(ge=1)
    depth_max_age_seconds: int = Field(ge=1)
    ltp_max_age_seconds: int = Field(ge=1)

    @model_validator(mode="after")
    def _ladder(self) -> Self:
        offsets = list(self.ladder_offsets_pct)
        if any(o <= 0 for o in offsets) or offsets != sorted(set(offsets)):
            raise ValueError("ladder_offsets_pct must be positive and strictly increasing")
        if self.escalate_seconds < self.step_seconds:
            raise ValueError("escalate_seconds must be at least step_seconds")
        return self


class EngineConfig(_Section):
    lock_check_interval_seconds: float = Field(gt=0, le=10)
    heartbeat_interval_seconds: float = Field(gt=0)
    event_queue_max: int = Field(ge=100)
    shutdown_timeout_seconds: float = Field(gt=0)
    command_poll_seconds: float = Field(default=1, gt=0, le=10)  # ADR-0005: poll every second
    reconcile_interval_seconds: float = Field(default=60, ge=5, le=300)  # FR-11: every minute


class RateLimitConfig(_Section):
    """Client-side token buckets in front of every broker call (NFR-06, NFR-11)."""

    orders_per_second: float = Field(default=8, gt=0)
    orders_per_minute: int = Field(default=180, ge=1, le=200)  # Kite: 200 a minute
    reads_per_second: float = Field(default=8, gt=0, le=10)  # order book, trades, positions

    @model_validator(mode="after")
    def _ceilings(self) -> Self:
        if self.orders_per_second > HARD_MAX_ORDER_RATE_PER_SECOND:
            raise ValueError(
                f"orders_per_second {self.orders_per_second} exceeds hard ceiling "
                f"{HARD_MAX_ORDER_RATE_PER_SECOND} (NFR-11: under 10 orders a second)"
            )
        return self


class AlertsConfig(_Section):
    """Alert outbox sender (FR-14). The engine trades whether or not alerts can be sent."""

    # Not a secret, but the repository is public: prefer ALGOT_TELEGRAM_CHAT_ID on the server,
    # which wins over this value. The bot token is ALGOT_TELEGRAM_BOT_TOKEN.
    telegram_chat_id: str | None = None
    # Accept /kill, /flatten, /pause and /status from that chat (engine.telegram_ops).
    telegram_commands: bool = True
    # Telegram /login (ADR-0026): the engine drops the address Zerodha redirected to here; a
    # host unit (algot-kite-login.path) exchanges it in the jobs container, which holds the API
    # secret. Relative to the working directory, like paper.kite_session_file.
    kite_login_inbox: str = "var/login-inbox/kite-request.txt"
    # Telegram /stopserver (ADR-0028): the engine drops the request here; a host unit
    # (algot-server-stop.path) checks the host is idle and stops the EC2 instance.
    server_stop_inbox: str = "var/login-inbox/server-stop.txt"
    poll_seconds: float = Field(default=2, gt=0)
    max_attempts: int = Field(default=10, ge=1)
    backoff_seconds: float = Field(default=5, gt=0)  # doubles per attempt
    max_backoff_seconds: float = Field(default=900, gt=0)


class OmsConfig(_Section):
    """Order management (M4). The broker modification cap is a hard ceiling (ADR-0022)."""

    modify_soft_cap: int = Field(default=20, ge=1)
    broker_call_timeout_seconds: float = Field(default=5, gt=0, le=30)
    unknown_lookup_attempts: int = Field(default=3, ge=1)

    @model_validator(mode="after")
    def _ceilings(self) -> Self:
        if self.modify_soft_cap >= HARD_MAX_MODIFICATIONS:
            raise ValueError(
                f"modify_soft_cap {self.modify_soft_cap} must be below the broker cap "
                f"{HARD_MAX_MODIFICATIONS}: one modification is kept for the final exit"
            )
        return self


class PaperBrokerConfig(_Section):
    """Paper fills (ADR-0021): pessimistic, from live ticks, never a Kite order endpoint."""

    slippage_ticks: int = Field(default=1, ge=0)
    volume_cap_pct: Decimal = Field(default=Decimal("10"), gt=0, le=100)
    record_ticks: bool = False  # raw ticks to <data_dir>/ticks/, gzipped after the session
    # Recording stops (with an alert) when free disk falls under this; trading never stops.
    record_min_free_gb: Decimal = Field(default=Decimal("2"), ge=0)
    # Env file written by `algot kite login --token-file` (ADR-0020), re-read before each
    # session because the day's access token changes. Relative to the repo root.
    kite_session_file: str = "var/kite/kite-token.env"


class MarketDataConfig(_Section):
    """Bar building, historical ingestion and comparison (M2)."""

    bar_close_delay_seconds: float = Field(default=2, gt=0, le=10)
    reset_alert_count: int = Field(default=3, ge=1)
    jump_exclude_pct: Decimal = Field(default=Decimal("10"), gt=0)
    volume_tolerance_pct: Decimal = Field(default=Decimal("5"), ge=0)
    no_history_flag_pct: Decimal = Field(default=Decimal("5"), ge=0, le=100)
    hist_start: str = "2023-01-01"  # earliest date the backfill asks Kite for
    data_dir: str = "var/data"  # tick recordings, bhavcopies, reports (relative to repo root)


class ResearchConfig(_Section):
    """M3 research runs. Strategy rules and pass marks live in the M0 spec and in code."""

    data_start: date | None = None  # first reliable date of the research data
    d_end: date | None = None  # data cutoff, fixed and recorded when M3 starts (spec 8.1)
    bootstrap_seed: int = 20261207
    bootstrap_resamples: int = Field(default=10_000, ge=1_000)
    vps_monthly_inr: Decimal | None = None  # actual VPS bill for gate A10
    output_dir: str = "var/research"  # trade lists and reports (relative to repo root)

    @model_validator(mode="after")
    def _dates(self) -> Self:
        if self.data_start and self.d_end and self.data_start >= self.d_end:
            raise ValueError("research.data_start must be before research.d_end")
        return self


class LoggingConfig(_Section):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    json_format: bool = True
    # Also write the log to a rotating file in this folder (empty: stdout/stderr only).
    dir: str = ""
    max_mb: int = Field(default=50, ge=1)
    backups: int = Field(default=40, ge=1)


class AppConfig(_Section):
    """Everything that is not a secret. Its canonical form is hashed into config_versions."""

    environment: Environment
    product: Literal["MIS"] = "MIS"
    capital: CapitalConfig
    risk: RiskConfig
    session: SessionConfig
    exit_pricing: ExitPricingConfig
    engine: EngineConfig
    market_data: MarketDataConfig = MarketDataConfig()
    oms: OmsConfig = OmsConfig()
    paper: PaperBrokerConfig = PaperBrokerConfig()
    rate_limits: RateLimitConfig = RateLimitConfig()
    alerts: AlertsConfig = AlertsConfig()
    research: ResearchConfig = ResearchConfig()
    logging: LoggingConfig = LoggingConfig()

    @model_validator(mode="after")
    def _cross(self) -> Self:
        if self.risk.daily_loss_cap_inr >= self.capital.venture_stop_inr:
            raise ValueError("risk.daily_loss_cap_inr must be below capital.venture_stop_inr")
        gross = self.capital.capital_inr * self.capital.leverage
        if self.risk.max_order_notional_inr > gross:
            raise ValueError("risk.max_order_notional_inr cannot exceed capital x leverage")
        return self


class Secrets(BaseSettings):
    """Secrets come only from the environment (a root-only env file on the VPS)."""

    model_config = SettingsConfigDict(env_prefix="ALGOT_", extra="ignore", frozen=True)

    database_url: SecretStr | None = None
    kite_api_key: SecretStr | None = None
    kite_api_secret: SecretStr | None = None
    kite_access_token: SecretStr | None = None  # today's session token (manual login, ADR-0012)
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: SecretStr | None = (
        None  # the operator's chat; wins over alerts.telegram_chat_id
    )
    operator_api_token: SecretStr | None = None

    def values(self) -> list[str]:
        """Plain secret values, for the log redaction filter."""
        out: list[str] = []
        for name in type(self).model_fields:
            value = getattr(self, name)
            if isinstance(value, SecretStr) and value.get_secret_value():
                out.append(value.get_secret_value())
        return out


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True)

    config: AppConfig
    secrets: Secrets
    live_confirmed: bool = False

    @property
    def config_text(self) -> str:
        """Canonical JSON of the non-secret config: stable across key order and YAML style."""
        return json.dumps(self.config.model_dump(mode="json"), sort_keys=True, indent=2)

    @property
    def config_hash(self) -> str:
        return hashlib.sha256(self.config_text.encode()).hexdigest()

    def require_database_url(self) -> str:
        if self.secrets.database_url is None:
            raise ConfigError("ALGOT_DATABASE_URL is not set")
        return self.secrets.database_url.get_secret_value()


# ---------------------------------------------------------------- loading


def _deep_merge(base: dict[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, Mapping) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _find_secret_keys(data: Any, path: str = "") -> list[str]:
    found: list[str] = []
    if isinstance(data, Mapping):
        for key, value in data.items():
            here = f"{path}.{key}" if path else str(key)
            if _SECRET_KEY.search(str(key)):
                found.append(here)
            found.extend(_find_secret_keys(value, here))
    elif isinstance(data, list):
        for i, item in enumerate(data):
            found.extend(_find_secret_keys(item, f"{path}[{i}]"))
    return found


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"config file not found: {path}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {path}: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a mapping at the top level")
    secret_keys = _find_secret_keys(data)
    if secret_keys:
        raise ConfigError(
            f"{path} contains secret-like keys {secret_keys}; secrets belong in ALGOT_* "
            "environment variables, never in config files"
        )
    return data


def load_settings(
    env: str,
    config_dir: Path,
    *,
    live_confirmed: bool = False,
    environ: Mapping[str, str] | None = None,
) -> Settings:
    """Load and validate settings. Raises ConfigError with a readable reason on any problem."""
    if env not in ENVIRONMENTS:
        raise ConfigError(f"unknown environment {env!r}; expected one of {ENVIRONMENTS}")
    merged = _deep_merge(
        _read_yaml(config_dir / "base.yaml"), _read_yaml(config_dir / f"{env}.yaml")
    )
    merged["environment"] = env
    try:
        config = AppConfig.model_validate(merged)
        if environ is None:
            secrets = Secrets()
        else:
            secrets = Secrets.model_validate(
                {
                    k.removeprefix("ALGOT_").lower(): v
                    for k, v in environ.items()
                    if k.startswith("ALGOT_")
                }
            )
    except ValidationError as exc:
        raise ConfigError(f"invalid configuration for {env!r}:\n{exc}") from exc

    if env == "live":
        if not live_confirmed:
            raise ConfigError("live mode needs the explicit --confirm-live flag")
        missing = [
            name
            for name in ("database_url", "kite_api_key", "kite_api_secret")
            if getattr(secrets, name) is None
        ]
        if missing:
            raise ConfigError(
                f"live mode needs secrets: {', '.join(f'ALGOT_{m.upper()}' for m in missing)}"
            )
    return Settings(config=config, secrets=secrets, live_confirmed=live_confirmed)
