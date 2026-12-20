# Handover

Status of AlgoT as of **20 Dec 2026** (`main` 3ad25eb; server checkout on `main`, PR 64 files present but not switched on), for a Claude session (or person) picking
up the work. Read [CLAUDE.md](../CLAUDE.md) first: hard rules, stack, commands, PR process, and
the status table with decisions and next steps. This file adds the milestone detail, open
questions and the ADR index. Where this file and the code differ, the code and ADRs win.

## In one paragraph

The approved architecture (v2.1 plus the v2.1.1 addendum) and the research spec (v1.0 frozen,
v1.1 and v1.2 approved 13 Dec 2026; v1.3 approved 18 Dec 2026) define a long/short MIS intraday system on NSE F&O cash
stocks via Zerodha Kite. M1 to M4c, exit safety, the read-only dashboard, Telegram alerts and
phone commands, S3 backups, the Telegram Kite login and the internet-facing dashboard are built, merged and
(except PR 64) deployed on an AWS EC2 Mumbai server that runs the scheduled **paper** engine
(live since Mon 14 Dec). About 65 million one-minute Kite bars (280 symbols) are loaded.
**The first real-data research result is in: ORB failed the walk-forward gate** (both sides
negative out of sample; holdout unspent). VWAP pullback also failed the walk-forward on 18 Dec (run 7056f24e, holdout unspent); gap-and-go and
previous-day breakout are specified in spec v1.3 (approved and frozen 18 Dec 2026, PR 66); G1 and G2 as v1.3 defines them are coded in PR 75 (20 Dec, not merged yet). The older multi-strategy v0.1 `gap_go` and `pdb` (PRs 71, 72) are a different definition. **All four strategies failed the Gate 1 baselines** (see below). The binding obstacle is cost
economics, not signals. (Rs 3,520 a month of AWS and Kite bills was counted against research gate A10; Raj decided on 18 Dec that those bills are tracked separately and are outside the Rs 25,000 loss budget. Spec v1.3 section 10 removes A10 and the running-cost part of the limit; code not yet changed, needs a code PR.) **No code
can place a real order.** Current status, "Pending for Raj" list and server state are in
[CLAUDE.md](../CLAUDE.md); server details in [deploy.md](deploy.md).

## 15 to 17 Dec 2026 log

- **15 Dec:** research period set (PR 53); surveillance parser fixed (PR 54); day-end movers
  report (PR 56); full deploy of `main` 8147b66 (PR 44, dashboard, Telegram); S3 backups live and
  a restore test passed (723 s from S3). A review of the 14 to 15 Dec movers found no rule change
  justified; gap-and-go and a liquid non-F&O universe are candidates for pre-registered research
  only.
- **16 Dec:** dashboard v2 redesign (PR 55); research crash and memory fixes (PRs 57, 58); ORB
  walk-forward run (15:57 to 16:44 IST) finished: FAIL. An earlier run was cut off by the 17:00
  stop. Late-Kite-login wait merged (PR 59).
- **17 Dec:** Telegram `/login` (PR 60, ADR-0026) and nginx plus Let's Encrypt dashboard at
  https://ktrade.duckdns.org (PR 61, ADR-0027) deployed 07:38 IST; stock charts (PR 62); server
  restarted by Raj about 17:12 and healthy; open-position P&L fix (PR 63) deployed to the
  dashboard container at 22:03 IST; `/stopserver` and `/startserver` merged (PR 64, ADR-0028), not
  switched on. 17 Dec paper day: 22 signals, 1 trade, target exit.

## Gate 1 baselines: FAIL (recorded 20 Dec 2026)

- Gate 1 baselines (multi-strategy spec v0.1): single runs, default settings, both sides, base costs, 12 Feb 2024 to 11 Jun 2026, holdout unspent. **All four failed:** ORB 847 trades, net -Rs 64,907; VWAP pullback 536, -Rs 39,896; gap-and-go 309, -Rs 18,374; previous-day breakout 1,979, -Rs 181,467. Results: server `/srv/algot/data/research/gate1-20261218/`, Raj's PC `E:\ClaudeFolder_MAccount\gate1\`.
- Server (as reported): checkout now `main`; research jobs image rebuilt, old image tagged `algot-jobs:pre-gate1`; server left on after the runs.

## 18 Dec 2026: ORB forensics (Phase 1) result

- Re-run e7a9b45a (same frozen spec, config and seed; server `/srv/algot/data/research/orb-20261218/`)
  now writes `trades_oos_all.csv`: 236 OOS trades, same totals as run 2bbde754 (net -Rs 3,488.92).
- **Main finding:** costs turn a small gross profit into a loss: gross +Rs 3,271, charges Rs 6,760
  (Rs 28.6 a trade), net -Rs 3,489. Win rate 44.5%, net PF 0.92 (gross 1.09), max drawdown Rs 9,311.
- **Regime:** trades with a same-day NIFTY trend of >= 0.3% in their direction made +Rs 13,153
  (PF 1.83); flat days -Rs 5,369; against-trend days -Rs 11,273 (hindsight measure, descriptive only).
  Stop exits: 76 trades, -1.23R avg, MFE only 0.45R (false breakouts); time exits +0.47R.
- No stock concentration (129 symbols), but a few days drive results; day-bootstrap 95% CI of net
  expectancy per trade is [-Rs 78, +Rs 53].
- Full report, tables and the data: project files `k-trade/orb-forensics/` (not in the repo).
- **Phase 2 (analysis only on the same 236 trades, no new backtest, 18 Dec; PR 73). Result: no tradable fix.**
  - NIFTY-trend filter: the engine already requires NIFTY beyond its day open in the trade's direction
    (231 of 236 trades pass). More NIFTY strength at signal time was worse (top third of NIFTY move since
    open: -Rs 7,892, PF 0.52; bottom third +Rs 4,956, PF 1.45). NIFTY vs its running average: no clean rule.
    The hindsight "with trend" result does not become a filter.
  - Cost-aware selection: no value (cost is about 0.08R a trade, fixed by sizing; gross edge about 0.04R).
    Widest-stop quartile (1.75 to 5.12% of price) loses even gross (-Rs 2,272); tightest quartile (0.65 to
    1.10%) +Rs 1,407 net (PF 1.13).
  - Later entry: entries at or after 10:00 +Rs 2,653 (74 trades, PF 1.3) vs before 10:00 -Rs 6,142
    (162 trades, PF 0.8), but it does not hold across halves (+2,818 first half, -166 second half).
  - All confidence intervals include zero; several cuts were tried on one sample.
- **Leads, not pre-registered and not run** (spec v1.2 and v1.3 are frozen; testing either must first be pre-registered as
  spec v1.4, Raj's yes, and fresh data, never the unspent holdout): (1) no entries before 10:00;
  (2) a cap on stop distance of about 1.1% of price or tighter. Candidate use: test them on the new
  gap-and-go and previous-day-breakout strategies once their cost pre-check (F0) passes, not as an ORB v2.
- Suggested view (Claude, 18 Dec): stop tuning ORB. Costs are about twice the gross edge at Rs 1L and 1x
  sizing; whether any intraday strategy can clear them is for Raj to decide.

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
- **Server state (historical; superseded on 15 Dec by a full deploy of `main`, see the log above).** The server had e96a953 cherry-picked onto 34433d7 and was restarted at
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
| M0 v1.2 | Frozen, approved 13 Dec (previous session's F&O list); `SPEC_VERSION` is still "1.2" | [research/m0-research-spec-v1.2.md](research/m0-research-spec-v1.2.md) |
| M0 v1.3 | Frozen, approved 18 Dec (adds gap-and-go G1 and previous-day range breakout G2; gap fade left out; counts-only cost-rule pre-check F0 included). Rules only: strategy code, `SPEC_VERSION` "1.3" bump, pre-check and runs still to do. ORB holdout untouched | [research/m0-research-spec-v1.3.md](research/m0-research-spec-v1.3.md) |
| M1 Foundation | Done (PR #2) | [architecture/README.md](architecture/README.md) |
| M2 Market data | Code merged; backfill done on the VPS. Gate still to do: five recorded live sessions plus `eod` (settles the pre-open volume convention), adjustment spot check, completeness report | [marketdata.md](marketdata.md) |
| M3 Research backtests | Engine and loaders merged. **ORB real-data run 16 Dec: FAIL** (run 2bbde754, report under `/srv/algot/data/research/orb-20261216/` on the server and `algot-exports\\orb-2bbde754` on Raj's PC). **VWAP real-data run 18 Dec: FAIL** (run 7056f24e, report under `/srv/algot/data/research/vwap-20261218/` on the server; both sides disabled, 239 OOS trades before disabling, net about -Rs 17,848, cost floor rejected 1,905 signals; holdout not run). **Gate 1 baselines: all four strategies FAIL** (`/srv/algot/data/research/gate1-20261218/`) | [backtest.md](backtest.md), [compliance.md](compliance.md) |
| M4 Trading engine (paper) | M4a to M4c merged (PRs #22, #24, #26, #27, #29, #31, #32); tick recording, daily backup, price-band and margin checks and audit trail (PRs #35 to #39, deployed); D9 exit safety (PR #44, on `main`, not deployed). Some traceability rows still `planned` | [oms.md](oms.md), ADR-0021 to 0023 |
| Dashboard (ADR-0024, 0027) | v1, v2 redesign, charts, open-position fix merged (PRs #42 to #46, #55, #62, #63) and deployed; public at https://ktrade.duckdns.org behind nginx, basic auth, fail2ban | [dashboard.md](dashboard.md) |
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
| Deploy PR 64 (ADR-0028) | Files on the server, engine not restarted | `deploy/`, `engine/telegram_ops.py`, [alerts.md](alerts.md) | Raj's AWS steps: `algot-self-stop` policy, second bot, Lambda `algot-power-bot` | After a close and Raj's go: rebuild, `up -d engine`, `install.sh` |
| VWAP pullback research | Done 18 Dec: FAIL (run 7056f24e, 7.5 h) | `backtest/`, [backtest.md](backtest.md) | None | Decide next research stage with Raj (spec v1.3 strategies) |
| Spec v1.3 strategies | Spec merged (PR 66); G1 and G2 coded in PR 75 (`strategy/v13.py`, F0 command), not merged. PRs 71, 72 are the different multi-strategy v0.1 `gap_go` and `pdb`, whose Gate 1 single runs FAILED (20 Dec). No v1.3 run yet | `strategy/v13.py`, `strategy/multi_v01.py`, `docs/research/` | Raj's decision on further research | Any follow-up pre-registered as spec v1.4 first |
| Tick recording on | Engine `data/` mount added, recorder gzips and stops on low disk (docs/deploy.md); `paper.record_ticks: true` in `config/base.yaml` (decided 13 Dec) | `deploy/docker-compose.yml`, `marketdata/live.py`, `config/base.yaml` | Deploy after a market close | Deployed (34433d7); check file size and disk after day 1 and update docs/deploy.md |
| Backups and WAL | Daily dump timer active on the server (PR #36). Off-server copy to S3 Mumbai is live and the restore drill passed on 15 Dec; no WAL archiving (NFR-08) | `deploy/backup-offsite.sh`, `deploy/restore-test.sh`, `deploy/aws/` | Raj: bucket and instance role | AWS setup, then `restore-test.sh --from-s3` once after a close; WAL in M5 |
| Telegram | Built (ADR-0025): engine alerts, host watchdog (engine down/hung, Kite login by 08:50, disk, backup), failure hooks, phone commands `/kill /flatten /pause /status`. Live on the server since 15 Dec | `engine/telegram_ops.py`, `deploy/notify.sh`, `deploy/watchdog.sh`, [alerts.md](alerts.md) | Done 15 Dec | `/status` test still unconfirmed |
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
| The 17:00 stop and Raj's PC | Long backtests are killed at 17:00; sessions reach the server only through Remote Control on Raj's PC (off while he travels 17 to 24 Dec) | Raj moves the stop (suggested 23:30) and leaves the PC on |
| Nifty 500 point-in-time membership | Research benchmark (`index_membership`), spec 3.2 | Source to be found; not loaded |
| VPS monthly bill | Gate A10 (`research.vps_monthly_inr`, now an estimate of Rs 3,020) | **Scope decision 18 Dec 2026 (Raj): AWS and Kite bills are separate from the Rs 25,000 loss budget; the system tracks only trades and trade costs.** Spec v1.3 section 10 (pre-registered, PR 66) removes A10 and running costs from the limit. Code (`running_costs`, venture stop, `vps_monthly_inr`) not yet changed; needs a code PR and an ADR with Raj's go. Until then keep the estimate |
| M5 and M6 | Live orders | Raj's explicit yes after both pass |

NSE downloads: `www.nseindia.com` refuses cloud addresses (HTTP 403, do not work around it);
`nsearchives.nseindia.com` works from the VPS. Kite keys and the daily token are in place on
the server; they never go in chat or git.

## Kite login and the daily schedule

The instance starts 08:30 IST and stops 17:00 IST (Mon to Fri), both from EventBridge; the host has no shutdown timer, so a server started by hand after 17:00 runs until the next 17:00 stop. Raj logs in once a day between 08:35 and 08:45, on the phone through Telegram `/login` (ADR-0026, deployed 17 Dec; the redirect address is pasted back to the bot) or with `Kite-Login.cmd` on his PC (a local helper, not in the repository). Do not log in before about 08:35: the instrument list may be stale. The token counts only if written after 06:00 IST that day. The login triggers instruments-sync and the previous session's candle backfill; the engine waits for that backfill (PR 59) and builds its universe at 09:00.

## Next steps, in order

See "Pending for Raj" and "Immediate next steps" in [CLAUDE.md](../CLAUDE.md). Longer view:

1. Run the paper engine daily and read each day's reconciliation, events and instruments-per-minute record.
2. Research: ORB and VWAP failed the walk-forward and all four strategies failed Gate 1 (20 Dec). The venture's 12-week research budget (spec section 10) and Raj decide whether to continue; any follow-up is pre-registered as spec v1.4 before running. The holdout is spent once per family.
3. Deploy PR 64 after Raj's AWS steps; load compliance history; finish the M2 gate.
4. Build the remaining M4 rows (planned FR/NFR rows, oms.md point 16).
5. M5: WAL with a tested restore, DB login users, API, review the public dashboard port, Zerodha live confirmations unless Raj drops them.
6. M6: paper gate and broker execution acceptance (`broker_test` mode, T-prefixed tags) per spec section 11; the Kite order adapter is built only here.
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
| 0026 | Daily Kite login from the phone through Telegram (amends 0020, 0025; keeps 0012) |
| 0027 | Dashboard over the internet: DuckDNS, nginx, Let's Encrypt, basic auth, GET only, fail2ban (amends 0024, 0010) |
| 0028 | Telegram `/stopserver` (instance role) and `/startserver` (second bot plus Lambda that can only start this instance) (amends 0025) |

Next new ADR: 0029.

## Other references

- Architecture v2.1: <https://claude.ai/artifact/5zG22LL5HJtiYeuFeE39Gz>
- Approval addendum v2.1.1: <https://claude.ai/artifact/L5azDigSwwUhsy67QofVhf>
- M0 spec readable copy: <https://claude.ai/artifact/8QnspG39vSNyeKcSW6jGcJ>
- Intraday Knowledge Base: <https://claude.ai/artifact/P6kscuxgxakSB3EVURjMMb>

These artifacts are private to Raj; a new session may not be able to open them, so the repo
docs above are written to stand alone.
