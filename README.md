# AlgoT

Rule-based intraday trading for NSE cash equities through Zerodha Kite Connect: long and
short MIS, unattended in market hours, with deterministic risk controls. Rs 1 lakh capital,
1x leverage, and a Rs 25,000 venture stop that includes running costs. No LLM in the signal,
risk or order path.

Current milestone: **M1 Foundation** passed; **M2 Market data** is built and waits for its
real-data gate (Kite credentials). **M3 Research backtests** (ORB and VWAP pullback under the
frozen M0 spec, pessimistic SimBroker, walk-forward, bootstrap, acceptance gate, one-shot
holdout) is built and tested on synthetic data; see [docs/backtest.md](docs/backtest.md).
There is still no path that can place an order: the broker code reads market data only. See
[docs/marketdata.md](docs/marketdata.md) for the market-data jobs.

New contributors and Claude sessions: start with [CLAUDE.md](CLAUDE.md) and
[docs/HANDOVER.md](docs/HANDOVER.md).

## Quick start

Needs Python 3.12, [uv](https://docs.astral.sh/uv/) and PostgreSQL 16 (local or Docker).

```bash
uv sync                                   # create .venv from uv.lock
docker compose -f deploy/docker-compose.yml up -d postgres
export ALGOT_DATABASE_URL=postgresql://algot:algot@localhost:5432/algot
uv run alembic upgrade head               # apply migrations
uv run algot config validate --env paper  # validate config, print its hash
uv run algot engine --env paper           # boot, take the lock, run until Ctrl-C
```

## Checks

```bash
uv run ruff format --check . && uv run ruff check .
uv run mypy src scripts/check_traceability.py
uv run lint-imports
uv run python scripts/check_traceability.py
ALGOT_TEST_DATABASE_URL=postgresql://algot:algot@localhost:5432/algot_test \
  uv run pytest --cov
```

Tests that need PostgreSQL are skipped without `ALGOT_TEST_DATABASE_URL`; CI sets
`ALGOT_REQUIRE_DB=1` so they can never be skipped there. The test database is wiped.

## Configuration and secrets

`config/base.yaml`, then `config/<env>.yaml` (`backtest`, `paper`, `live`). Secrets come
only from `ALGOT_*` environment variables (see `.env.example`); the loader refuses
secret-like keys in YAML and the log filter redacts secrets. Live mode also needs
`--confirm-live`. Some limits are hard ceilings in code and cannot be raised by config.

## Layout

```
src/algot/        clock, settings, observability, persistence, engine, cli, marketdata (M2),
                  domain, strategy, risk, backtest (M3); oms is a placeholder for M4
migrations/       Alembic, forward-only in production
config/           YAML config, no secrets
tests/            unit/ and integration/ (real PostgreSQL)
docs/architecture architecture index, traceability matrix, checklist
docs/adr/         decision records 0001-0018
docs/research/    research spec (M0)
deploy/           Dockerfile, docker-compose.yml
scripts/          dev and CI helpers
```
