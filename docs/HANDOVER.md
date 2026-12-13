# Handover

Status of AlgoT as of **11 Dec 2026**, for a Claude session (or person) picking up the work.
Read [CLAUDE.md](../CLAUDE.md) first for the hard rules, stack, commands and PR process.
Facts here come from the repository docs; where they and this file differ, the docs win.

## In one paragraph

The approved architecture (v2.1 plus the v2.1.1 addendum, 7 Dec 2026) and the frozen M0
research spec define a long/short MIS intraday system on NSE F&O cash stocks via Zerodha
Kite. M1 (foundation), M2 (market data) and M3 (research backtester) are built and merged;
the M3 compliance loaders are in PR #7. **No real data has been loaded yet** (no Kite keys),
**no strategy has been tested on real data**, and **there is no code path that can place an
order**. The next real step is the research gate on real data; the next build step is M4
(paper trading engine).

## Milestones

| Milestone | Status | Where |
|---|---|---|
| M0 Research spec v1.0 | Frozen, signed off by Raj 7 Dec 2026 (PRs #1, #3) | [research/m0-research-spec.md](research/m0-research-spec.md) |
| M0 Research spec v1.1 | Approved by Raj 13 Dec 2026 (closing-auction session, option A); superseded by v1.2 | [research/m0-research-spec-v1.1.md](research/m0-research-spec-v1.1.md) |
| M0 Research spec v1.2 | Frozen, approved by Raj 13 Dec 2026 (previous session's F&O list); code follows it | [research/m0-research-spec-v1.2.md](research/m0-research-spec-v1.2.md) |
| M1 Foundation | Merged 7 Dec (PR #2); CI green | [architecture/README.md](architecture/README.md) |
| M2 Market data | Merged 7 Dec (PR #4) + review answers 10 Dec (PR #5). Real-data gate waits for Kite keys | [marketdata.md](marketdata.md) |
| M3 Research backtests | Engine merged 11 Dec (PR #6), tested on synthetic data only | [backtest.md](backtest.md) |
| M3 Compliance loaders | **PR #7 open for Raj's review** (F&O ban, ASM/GSM, price bands; fail closed; ADR-0019, migration 0004) | `docs/compliance.md` on PR #7 |
| M3 research gate (real data) | Blocked, see "Blockers" | |
| M4 Trading engine (paper) | M4a (PR #22) and M4b (paper session, replay) in review; M4c next | [oms.md](oms.md) |
| M5 Production readiness | Not started | |
| M6 Paper trading + broker execution acceptance | Not started | |
| M7 Small live | Not started; needs Raj's explicit yes | |
| M8 Ops console | Only if Raj approves | |

PRs: <https://github.com/apurvaRaj/k-trade/pulls?q=is%3Apr>. PR #7 branch:
`claude/project-thread-cnvoj7`. It also fixes a leftover merge-conflict marker in
`docs/adr/README.md` on `main`.

## Decisions still open (need Raj)

1. **ASM/GSM history source** (`docs/compliance.md` point 2, PR #7). NSE publishes only
   current lists and circulars, so until a history is loaded no past session is covered and
   the gate stays PENDING. Options: (a) rebuild from NSE circulars into the interval CSV,
   (b) buy from a data vendor, (c) start daily snapshots now and gate only on periods they
   cover. F&O stocks are not exempt from ASM, so the filter cannot be dropped.
2. **The other 9 points in `docs/compliance.md`** (PR #7): fail-closed replacing
   "estimated" in spec 3.1; which surveillance frameworks/stages exclude; band-list timing
   (list dated D applies to D+1); "No Band" stocks; fixed-band lock test; EQ series only;
   A0 covering the whole pre-holdout span; snapshot timing; ban header date wins.
3. **The 15 interpretation choices in [backtest.md](backtest.md)** ("Choices where the spec
   leaves room"). PR #6 merged without explicit answers; treat them as current behaviour
   until Raj confirms or corrects. A correction that changes a rule may need spec v1.1.
4. **Research period**: `research.data_start` and `research.d_end` in
   `config/backtest.yaml` (null until real data). The holdout is the six months to `d_end`.
5. **Vendor data** if the survivorship table from the completeness report shows too many
   F&O members with no Kite history (M2 first-run step 5).
6. **NSE closing auction and spec v1.1** ([marketdata.md](marketdata.md), "Closing auction
   session"): F&O stocks traded continuously only to 15:15 from 3 Aug to 4 Dec 2026, against
   the frozen "09:15 to 15:30" session. That window lies inside a six-month holdout ending in
   late 2026. **Raj chose option A on 13 Dec 2026** (keep the window, real 15:15 close);
   **v1.1 approved 13 Dec 2026** ("approve v1.1"; `research/m0-research-spec-v1.1.md`,
   v1.0 kept as the record) and implemented in the backtest (`SPEC_VERSION` "1.1").
   Still open: engine times in the window (`flatten_escalate` 15:15, order window end 15:20)
   and Zerodha's MIS square-off time from 3 Aug to 4 Dec 2026 (spec v1.1 section 13).

## Blockers (all on Raj)

| Blocker | Why it matters | How |
|---|---|---|
| Kite Connect keys | M2 real-data gate, backfill (>= 28 months pre-holdout, ~2.5 years), M3 gate | `ALGOT_KITE_API_KEY`, `ALGOT_KITE_ACCESS_TOKEN` via the environment's secrets mechanism or Raj's machine/VPS. **Never in chat or git.** Access token comes from the daily manual login (ADR-0012). |
| Nifty 500 point-in-time membership | Research benchmark (`index_membership`), spec 3.2 | Source to be found; not loaded |
| VPS monthly bill | Gate A10 (`research.vps_monthly_inr`) | Raj records the actual cost |
| NSE downloads | Ban/band/F&O bhavcopy/symbol-change archives refuse cloud addresses | Run `algot data ...` on Raj's machine or the VPS. On 11 Dec `www.nseindia.com` redirected to `www.nseindia.in` from Raj's machine; URLs/layouts unverified until the first real download |

## Next steps, in order

1. Raj reviews and merges PR #7; answer the ASM/GSM source question.
2. With keys: M2 first real-data run ([marketdata.md](marketdata.md) "First real-data run"):
   short window, 5 recorded sessions + `eod` (settles the pre-open volume convention),
   adjustment spot check, full backfill, completeness report.
3. Load compliance evidence and run `algot data compliance-coverage`.
4. Fix the research period, run `algot backtest research` for ORB, then the one-shot
   holdout only if the walk-forward gate passes. ORB first; if it fails, VWAP pullback
   inside the 12-week research budget, or the venture stops (spec section 10). Full grid
   runtime ~2 h ORB, ~6 h VWAP: run on the VPS or a local machine, not CI.
5. **M4 trading engine (paper)**: M4a and M4b merged; M4c (scheduled paper engine on the
   live feed, kill switch via `algot ops`, breakers, alerts, reconciliation, rate limiter,
   ADR-0023) in review; some M4 traceability rows remain (docs/oms.md point 16). Scope: OMS with the order
   state machine (four fields, UNKNOWN as live, ADR-0006/0013), one protective stop per
   position and exits by modifying it (ADR-0014), partial fills, pre-trade risk with
   exposure including working and UNKNOWN orders, breakers, kill switch (Telegram, CLI, API),
   alerts outbox, reconciliation (start-up, every minute, end of day), venture-stop latch,
   flatten from 15:10, rate limiting, write path for the Kite login callback (ADR-0012).
   Traceability rows gated M4 must move from `planned` to `tested`.
6. **M5 production readiness**: VPS, login users for the DB roles, WAL archiving and restore
   test, signed compliance checklist, Zerodha's written confirmations (static IP and algo
   eligibility under NSE Circular 58/2026; MIS on ban days).
7. **M6**: paper trading and broker execution acceptance (`broker_test` mode, T-prefixed
   tags) per spec section 11: 8 weeks and 60 trades per strategy, whichever is longer; path
   coverage; replay equals live signals; zero unresolved mismatches; one mid-session restart;
   every breaker exercised; cost-model calibration.
8. **M7 small live** only after M5 + M6 and Raj's explicit yes.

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

Next new ADR: 0023.

## Other references

- Architecture v2.1: <https://claude.ai/artifact/5zG22LL5HJtiYeuFeE39Gz>
- Approval addendum v2.1.1: <https://claude.ai/artifact/L5azDigSwwUhsy67QofVhf>
- M0 spec readable copy: <https://claude.ai/artifact/8QnspG39vSNyeKcSW6jGcJ>
- Intraday Knowledge Base: <https://claude.ai/artifact/P6kscuxgxakSB3EVURjMMb>

These artifacts are private to Raj; a new session may not be able to open them, so the repo
docs above are written to stand alone.
