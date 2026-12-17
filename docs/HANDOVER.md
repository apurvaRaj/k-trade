# Handover

Status of AlgoT as of **14 Dec 2026** (`main` 3e6aabc; the server runs 34433d7 plus e96a953 cherry-picked), for a Claude session (or person) picking
up the work. Read [CLAUDE.md](../CLAUDE.md) first: hard rules, stack, commands, PR process, and
the status table with decisions and next steps. This file adds the milestone detail, open
questions and the ADR index. Where this file and the code differ, the code and ADRs win.

## In one paragraph

The approved architecture (v2.1 plus the v2.1.1 addendum) and the research spec (v1.0 frozen,
v1.1 and v1.2 approved 13 Dec 2026) define a long/short MIS intraday system on NSE F&O cash
stocks via Zerodha Kite. M1 to M4c, the D9 exit-safety work and the read-only dashboard (v1) are built and merged. About 65 million one-minute Kite bars
(280 symbols, 3 Jun 2024 to 11 Dec 2026) are loaded on a Mumbai VPS that runs the scheduled
**paper** engine; its first live day is Mon 14 Dec 2026. The server runs 34433d7 with the engine fix of PR 50 (e96a953) cherry-picked and restarted at 1:20 PM IST on 14 Dec (as reported, not verifiable from the repository). Exit safety (PR 44), the dashboard and migration 0006 are on `main` but **not installed**: they are reviewed after the 14 Dec close and Mona is asked before they are installed. **No strategy has been tested on real
data**, because the compliance evidence (ban, price bands, ASM/GSM) is loaded only for about
8 to 14 Dec 2026 and the gate fails closed. **No code can place a real order.** Server details:
[deploy.md](deploy.md).

## 14 Dec 2026 incident: 0 signals (fixed in PR 50)

- **What happened.** On the first live paper day the engine evaluated only the first few stocks
  each minute (about 11 of 180) and every stock was skipped as `or_incomplete`, so there were 0
  signals. The bar builder hands out an instrument's bar when that instrument's first tick of
  the next minute arrives, and `TradingSession` evaluated the minute on that first partial
  batch and dropped the later bars.
- **Fix.** PR 50 (commit e96a953): bars are buffered per minute and a minute is evaluated once,
  in order, only when `BarBuilder.closed_through` says it is closed. SESSION_END now records
  instruments evaluated per minute, per-strategy skip counts, index-missing minutes and late
  bars, and the first minute under 90% of the universe raises one `THIN_MINUTE` warning a day.
- **Lessons.** Synthetic replays that start ticks at :05 hid this. Tests must feed messy real
  minute boundaries. Check the instruments-per-minute record in the day-end event every day.
- **Server state.** The server has e96a953 cherry-picked onto 34433d7 and was restarted at
  1:20 PM IST on 14 Dec (as reported; check with `git log` and `docker compose ps` on the
  server). Full `main` is **not** installed (PR 44 exit pricing, dashboard, migration 0006). It
  is reviewed after the close and Mona is asked before installing.
- **Other facts from 14 Dec.** VWAP pullback signals were rejected by the cost rule (stops 0.3
  to 0.7% of price against about 1.0 to 1.5% needed). A paper fill and a real fill may differ
  slightly. 14 Dec was only a partial paper day; the first full day is Tue 15 Dec.
- **Still untested:** profit-target exits, the 14:50 and 15:10 timed exits, backup restore,
  Telegram alerts, the 08:30 auto start.

## Milestones

| Milestone | Status | Where |
|---|---|---|
| M0 Research spec v1.0 | Frozen, signed off 7 Dec 2026 | [research/m0-research-spec.md](research/m0-research-spec.md) |
| M0 v1.1 | Approved 13 Dec (closing-auction window kept, real 15:15 close); superseded by v1.2 | [research/m0-research-spec-v1.1.md](research/m0-research-spec-v1.1.md) |
| M0 v1.2 | Frozen, approved 13 Dec (previous session's F&O list); `SPEC_VERSION` follows it | [research/m0-research-spec-v1.2.md](research/m0-research-spec-v1.2.md) |
| M1 Foundation | Done (PR #2) | [architecture/README.md](architecture/README.md) |
| M2 Market data | Code merged; backfill done on the VPS. Gate still to do: five recorded live sessions plus `eod` (settles the pre-open volume convention), adjustment spot check, completeness report | [marketdata.md](marketdata.md) |
| M3 Research backtests | Engine and compliance loaders merged; ASM/GSM loads from NSE's archive (PR #31). No real-data run yet | [backtest.md](backtest.md), [compliance.md](compliance.md) |
| M4 Trading engine (paper) | M4a to M4c merged (PRs #22, #24, #26, #27, #29, #31, #32); tick recording, daily backup, price-band and margin checks and audit trail (PRs #35 to #39, deployed); D9 exit safety (PR #44, on `main`, not deployed). Some traceability rows still `planned` | [oms.md](oms.md), ADR-0021 to 0023 |
| Dashboard (ADR-0024) | v1 merged (PRs #42, #45, #46); not deployed. Needs the `dashboard` DB login role first | [dashboard.md](dashboard.md) |
| M5 Production readiness | Not started | |
| M6 Paper trading and broker execution acceptance | Not started; paper gate is 8 weeks and 60 trades per strategy | |
| M7 Small live | Not started; needs Raj's explicit yes | |
| M8 Ops console | Only if Raj approves | |

PRs: <https://github.com/apurvaRaj/k-trade/pulls?q=is%3Apr>.

## Unfinished work

| Task | What remains | Files | Depends on | Next step |
|---|---|---|---|---|
| M2 gate | Five recorded live sessions plus `eod`, adjustment spot check, completeness report | `marketdata/live.py`, `marketdata/completeness.py`, [marketdata.md](marketdata.md) | Recording is on from PR 35 (decided 13 Dec) | Run the first-real-data steps |
| Historical compliance load | Ban, price bands, ASM/GSM before 8 Dec 2026; `compliance-coverage` | `marketdata/compliance/`, [compliance.md](compliance.md) | NSE pacing (about 490 fast downloads, then 403) | Load month by month with pauses; spot check dates |
| Research period | Set 15 Dec 2026: `data_start` 2024-02-12, `d_end` 2026-12-11 (holdout 12 Jun to 11 Dec 2026), `vps_monthly_inr` 3020 (an estimate) | `config/backtest.yaml` | Compliance load | `algot backtest research` ORB |
| Planned M4 rows | FR-02, FR-06, FR-07, FR-08, NFR-03, NFR-09, A-ONE-EXIT-ORDER (A-EXIT-PRICING, A-DUAL-EXIT, A-INCIDENT are done) | `oms/`, `engine/`, `docs/architecture/traceability.md` | | Write the missing tests and code per oms.md point 16, then raise `Current milestone` |
| D3 and D4 | Done (PR #37): paper fills refuse beyond price bands, paper 1x margin check | `broker/` paper broker | | Closed |
| D8 | Move `paper.kite_session_file` to a `kite:` section | `settings.py`, `config/*.yaml`, `engine/daily.py` | Raj's yes (P5) | Small follow-up PR |
| Pre-open-done marker (18b) | Built 16 Dec 2026: the engine waits for the `backfill` `PREOPEN_STEP` event, so a login after 09:00 does not start on incomplete data | `engine/daily.py` | | Install after a close |
| Failed-step alert (18a) | Built (ADR-0025): every pre-open, backup and off-server unit has `OnFailure=algot-notify@%n.service` (Telegram from the host). Not on the server yet | `deploy/systemd/`, `deploy/notify.sh` | `telegram.env` | Install with the next deploy ([alerts.md](alerts.md)) |
| Deploy PR 44 and the dashboard | On `main`, not on the server (which has only e96a953 on top of 34433d7). Dashboard also needs the `dashboard` DB login and migration 0006 | `deploy/`, [dashboard.md](dashboard.md) | Review after the 14 Dec close; ask Mona first | Follow deploy.md; never during market hours; reconcile the cherry-pick first |
| Tick recording on | Engine `data/` mount added, recorder gzips and stops on low disk (docs/deploy.md); `paper.record_ticks: true` in `config/base.yaml` (decided 13 Dec) | `deploy/docker-compose.yml`, `marketdata/live.py`, `config/base.yaml` | Deploy after a market close | Deployed (34433d7); check file size and disk after day 1 and update docs/deploy.md |
| Backups and WAL | Daily dump timer active on the server (PR #36; 878 MB dump). Off-server copy to S3 Mumbai and a restore drill script are built (ADR-0025, [backups.md](backups.md)) but need Raj's one-time AWS setup and a deploy; restore never run yet; no WAL archiving (NFR-08) | `deploy/backup-offsite.sh`, `deploy/restore-test.sh`, `deploy/aws/` | Raj: bucket and instance role | AWS setup, then `restore-test.sh --from-s3` once after a close; WAL in M5 |
| Telegram | Built (ADR-0025): engine alerts, host watchdog (engine down/hung, Kite login by 08:50, disk, backup), failure hooks, phone commands `/kill /flatten /pause /status`. Bot not created; nothing on the server yet | `engine/telegram_ops.py`, `deploy/notify.sh`, `deploy/watchdog.sh`, [alerts.md](alerts.md) | Raj creates the bot | Follow the setup in [alerts.md](alerts.md) after a close |
| M5 | Tailscale and no public ports, DB login users for the roles, API (FastAPI not yet a dependency), Zerodha live confirmations, signed compliance checklist | `deploy/`, new `api/` | Raj | See ADR-0010, ADR-0011, ADR-0012 |
| M6, M7, M8 | Paper gate, Kite order adapter, small live, ops console | | M5; Raj's explicit yes for live | Not started |

## Decisions still open (need Raj)

1. **Compliance history for research.** ASM/GSM can now be filled from NSE's archive
   (`REG_IND<ddmmyy>.csv`, 200 for 3 Jun 2024, 2 Jan 2025 and 10 Feb 2026; `REG1_IND` is 404 for
   2024). Ban lists and price bands also need loading back to the research start. Check a few dates
   before trusting the whole span. NSE refuses after about 490 fast downloads: go month by month.
2. **The other points in [compliance.md](compliance.md)** (which frameworks and stages exclude,
   band-list timing, "No Band" stocks, EQ series only, and so on). PR #31 settled one: any value
   other than 100 or blank counts as listed.
3. **The 15 interpretation choices in [backtest.md](backtest.md).** Treat as current behaviour
   until Raj confirms or corrects; a rule change may need spec v1.3.
4. **Research period**: set 15 Dec 2026 in `config/backtest.yaml`: `data_start` 2024-02-12 (the
   latest start that still gives 8 test windows), `d_end` 2026-12-11 (Raj), so the holdout is
   12 Jun to 11 Dec 2026. `vps_monthly_inr` 3020 is an estimate from AWS public prices; replace
   it with the Cost Explorer figure when one exists.
5. **Parity follow-ups** (oms.md P1 to P6): separate venture latch per mode, live refusing days
   until M6, moving `paper.kite_session_file` to a `kite:` section, closing D3 and D4.
6. **Closed 13 Dec:** engine times in the 3 Aug to 4 Dec window stay (flatten 15:10, alert 15:15,
   order window end 15:20). A docs-only note fixing Zerodha's square-off times (15:10 on 3 Aug,
   15:12 from about 10 Aug, 15:25 from 7 Dec) is in spec v1.2.

## Blockers

| Blocker | Why it matters | How |
|---|---|---|
| Raj's answer on Zerodha | Raj asked to remove "Zerodha's written answers" from the requirements. Recording is now decided (on, 13 Dec). Unclear whether it also drops the live-trading confirmations (static IP, algo eligibility, MIS on ban days); they stay in M5 | Raj says (oms.md point 6) |
| Nifty 500 point-in-time membership | Research benchmark (`index_membership`), spec 3.2 | Source to be found; not loaded |
| VPS monthly bill | Gate A10 (`research.vps_monthly_inr`, now an estimate of Rs 3,020) | Replace with the real Cost Explorer figure |
| M5 and M6 | Live orders | Raj's explicit yes after both pass |

NSE downloads: `www.nseindia.com` refuses cloud addresses (HTTP 403, do not work around it);
`nsearchives.nseindia.com` works from the VPS. Kite keys and the daily token are in place on
the server; they never go in chat or git.

## Kite login and the daily schedule

The instance starts 08:30 IST and stops 17:00 IST (Mon to Fri). Raj logs in once a day between 08:35 and 08:45, on the phone through the Telegram bot (`/login`, ADR-0026, once deployed; docs/alerts.md) or with `Kite-Login.cmd` on his PC (a local helper, not in the repository). Do not log in before about 08:35: the instrument list may be stale. The token counts only if written after 06:00 IST that day. The login triggers instruments-sync and the previous session's candle backfill; the engine builds its universe at 09:00.

## Next steps, in order

See "Immediate next steps" in [CLAUDE.md](../CLAUDE.md). Longer view:

1. Run the paper engine daily (first full day Tue 15 Dec) and read each day's reconciliation, events and instruments-per-minute record. Review `main` (PR 44, dashboard, migration 0006) after the 14 Dec close and install it only after asking Mona.
2. Load compliance history; run `algot data compliance-coverage`; finish the M2 gate.
3. Fix the research period; run `algot backtest research` for ORB, then the one-shot holdout only
   if the walk-forward gate passes. If ORB fails, VWAP pullback inside the 12-week research budget,
   or the venture stops (spec section 10). Full grid runtime about 2 h ORB, 6 h VWAP: run on the
   VPS or a local machine, not CI.
4. Build the remaining M4 rows (the planned FR/NFR rows; A-EXIT-PRICING, A-DUAL-EXIT and A-INCIDENT are done, D9).
5. M5: VPS hardening (Tailscale, no public ports), backups and WAL with a tested restore, database
   login users for the roles, Telegram, API.
6. M6: paper gate and broker execution acceptance (`broker_test` mode, T-prefixed tags) per spec
   section 11; the Kite order adapter is built only here.
7. M7 small live only after M5 and M6 and Raj's explicit yes.

## Frozen parameters worth knowing

Risk per trade Rs 500 (0.5%), max Rs 33,000 notional per position, max 3 positions, daily
loss cap Rs 1,500, 3-loss breaker, 40 orders/day, flatten from 15:10, shorts' time exit
14:50, MIS auto square-off 15:25. Acceptance A1-A10 (spec section 10): >= 300 OOS trades,
PF >= 1.2 base and > 1.0 stress, two-way bootstrap lower bound > 0, >= 8 windows with 2/3
positive, one holdout, +-20% robustness, <= 15% profit from one instrument, max DD
< Rs 10,000, monthly net > running costs. PR #7 adds A0 (compliance coverage).

## ADR index

| ADR | Decision |
|---|---|
| 0001 | Modular monolith: engine and API as two processes |
| 0002 | Python 3.12, asyncio, FastAPI, Pydantic v2, SQLAlchemy 2 |
| 0003 | PostgreSQL only, append-only event log beside current state |
| 0004 | Plain PostgreSQL, monthly candle partitions |
| 0005 | In-process bounded queue + transactional outbox; NOTIFY plus polling for commands |
| 0006 | Deterministic client order ids; UNKNOWN is a live order; entries never re-submitted |
| 0007 | Limit orders only; SL with limit price |
| 0008 | One strategy/risk/OMS code path for backtest, paper, live |
| 0009 | No LLM in the runtime |
| 0010 | Single Mumbai VPS, Docker Compose, systemd, Tailscale, no public ports |
| 0011 | Telegram plus CLI operator interface |
| 0012 | Manual daily Kite login via the operator API callback |
| 0013 | Order state as four fields |
| 0014 | One exit-side order per position; exit by modifying the stop |
| 0015 | Single engine via advisory lock; PENDING_SUBMIT row is the risk reservation |
| 0016 | Kite history stored as delivered; download date per instrument; re-pull after split/bonus (M2) |
| 0017 | F&O membership keyed by the company's latest NSE symbol; delisted members kept (M2) |
| 0018 | Research results as files referenced from `runs`; floats in decisions, tick-exact prices (M3) |
| 0019 | Compliance evidence with provenance; missing evidence fails closed (M3, PR #7) |
| 0020 | Command-line daily Kite login for market-data jobs until the M4 callback |
| 0021 | Paper trading through a PaperBroker; no Kite order adapter in M4 (M4) |
| 0022 | Kite's 25-modification cap: soft cap 20, replace the stop (M4) |
| 0023 | Scheduled daily paper session, operator commands via `commands`, breakers, reconciliation, restart from the database (M4c) |
| 0024 | Read-only dashboard as its own process, SELECT-only `algot_dashboard` role, loopback only |
| 0025 | Off-server backups in S3 Mumbai (instance role, no deletes); host watchdog and failure alerts; Telegram commands only kill, flatten, pause, status |

Next new ADR: 0026.

## Other references

- Architecture v2.1: <https://claude.ai/artifact/5zG22LL5HJtiYeuFeE39Gz>
- Approval addendum v2.1.1: <https://claude.ai/artifact/L5azDigSwwUhsy67QofVhf>
- M0 spec readable copy: <https://claude.ai/artifact/8QnspG39vSNyeKcSW6jGcJ>
- Intraday Knowledge Base: <https://claude.ai/artifact/P6kscuxgxakSB3EVURjMMb>

These artifacts are private to Raj; a new session may not be able to open them, so the repo
docs above are written to stand alone.
