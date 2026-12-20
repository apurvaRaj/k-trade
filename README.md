# AlgoT

Rule-based intraday trading for NSE cash equities through Zerodha Kite Connect: long and
short MIS, unattended in market hours, with deterministic risk controls. Rs 1 lakh capital,
1x leverage, and a Rs 25,000 venture stop that includes running costs. No LLM in the signal,
risk or order path.

Status (14 Dec 2026): M1 to M3, M4a to M4c, the D9 exit-safety work and the read-only dashboard (v1) are built and merged. Real Kite data is loaded
on the server (about 65 million one-minute bars, 280 symbols, 3 Jun 2024 to 11 Dec 2026). The
scheduled paper engine runs on a Mumbai VPS (starts 08:30 IST, stops 17:00 IST, Monday to Friday); its first live trading day is Monday 14 Dec 2026. The server runs `main` 34433d7 (tick recording on, daily database backup, paper price-band and margin checks, full audit trail) **plus the engine fix of PR 50 (commit e96a953) cherry-picked on top, restarted at 1:20 PM IST on 14 Dec** (as reported; not re-checked on the server). The rest of `main` (exit safety, PR 44; the dashboard, PRs 42, 45, 46; migration 0006) is **not installed**; it waits for review after the 14 Dec close, and Mona is asked before it is installed.

**14 Dec incident:** the engine evaluated only the first few stocks each minute and gave 0 signals; fixed in PR 50 (see docs/HANDOVER.md, "14 Dec 2026 incident"). 14 Dec was only a partial paper day; the first full day is Tue 15 Dec.
No strategy has been tested on real data yet. **Paper trading is live trading with only the
order placement simulated** (CLAUDE.md hard rule 11). There is still no code that can place a
real order: no Kite order adapter exists before M6. There is no HTTP API yet; the operator interface is the CLI (`algot ops`) and, from M5, Telegram. A read-only dashboard exists (built, not deployed): [docs/dashboard.md](docs/dashboard.md).

**Branch:** work from `main`. GitHub's default branch may still point at an older
`claude/...` branch that is far behind `main`; check out `main` explicitly.

**Research status (20 Dec 2026):** ORB and VWAP pullback failed the walk-forward, and all four
strategies (ORB, VWAP pullback, gap-and-go, previous-day breakout) failed the Gate 1 baseline
runs. The holdout is unspent. Details in [CLAUDE.md](CLAUDE.md) and [docs/HANDOVER.md](docs/HANDOVER.md).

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

## Environment variables

Secrets are read only from the environment; `.env.example` lists them.

| Variable | Used by |
|---|---|
| `ALGOT_DATABASE_URL` | engine, data jobs, migrations |
| `ALGOT_TEST_DATABASE_URL` | tests (database is wiped); `ALGOT_REQUIRE_DB=1` turns skips into failures |
| `ALGOT_KITE_API_KEY` | engine (tick feed), `algot kite login`, data jobs |
| `ALGOT_KITE_API_SECRET` | `algot kite login` and data jobs only; the engine never gets it |
| `ALGOT_KITE_ACCESS_TOKEN` | the day's token, normally written to a token file by `algot kite login --token-file` |
| `ALGOT_TELEGRAM_BOT_TOKEN` | Telegram alert sender (`alerts/sender.py`, exists; with `alerts.telegram_chat_id` set, else alerts go to the log; nothing configured yet) |
| `ALGOT_OPERATOR_API_TOKEN` | operator API (M5, not built) |
| `ALGOT_HOST_DIR` | deploy: host folder with `kite.env`, `kite-api-key.env`, `kite/`, `data/` (default `var/`) |
| `ALGOT_PREOPEN_ENV`, `ALGOT_PREOPEN_LOOKBACK` | `deploy/preopen.sh` (default `paper`, 5 sessions) |

## Database

PostgreSQL 16 only. `uv run alembic upgrade head` applies migrations 0001 to 0006 (31 tables in
`src/algot/persistence/models.py`). Migrations are forward-only in production; each new table
adds its own grants. The engine refuses to start if the schema is not at head (exit code 6).

## Running, deploying

- Local: Quick start above. `uv run algot data ...` (market data, see docs/marketdata.md),
  `uv run algot backtest ...` (docs/backtest.md), `uv run algot paper replay`, `uv run algot ops ...`.
- Server: one Ubuntu VPS in AWS Mumbai running Docker Compose (`postgres`, `engine`; one-off
  `jobs` service) and systemd units from `deploy/systemd/`. The runbook is in
  [docs/deploy.md](docs/deploy.md). Build: `docker compose -f deploy/docker-compose.yml build`.
- Daily rhythm: instance starts 08:30 IST, NSE files load at 08:35, Raj logs in to Kite 08:35 to 08:45, universe 09:00, feed 09:15, instance stops 17:00. **Kite login** (manual, once a day): on Raj's Windows PC, double-click `Kite-Login.cmd` (a local helper, not in the repository) between 08:35 and 08:45 IST. Do not log in before about 08:35: the instrument list may still be stale. The engine accepts a token only if the token file was written after 06:00 IST that day, so a login the evening before does not count.
- Dashboard: read-only page, `algot dashboard serve`; see [docs/dashboard.md](docs/dashboard.md). There is no HTTP API yet (API and Caddy come in M5).

## Layout

```
src/algot/        clock, settings, observability, persistence, engine (daily scheduler,
                  session, ops commands), cli, marketdata (M2), domain, strategy, risk,
                  backtest (M3), oms (M4), alerts, broker (market data, paper broker),
                  dashboard (read-only page)
migrations/       Alembic, forward-only in production
config/           YAML config, no secrets
tests/            unit/ and integration/ (real PostgreSQL)
docs/architecture architecture index, traceability matrix, checklist
docs/adr/         decision records 0001-0024
docs/research/    research spec (M0): v1.0 frozen, v1.1, v1.2 and v1.3 approved
deploy/           Dockerfile, docker-compose.yml, preopen.sh, systemd/ (pre-open timer and watcher)
scripts/          dev and CI helpers
```
