# Market data (M2)

What M2 built, the rules it follows, how to run it, and what is still open. Sources:
architecture v2.1 ("Bar building and repair", data-source contract), addendum v2.1.1 (P0-08,
P1-02, P1-03, P1-07, "Prices"), M0 research spec sections 2, 3 and 8.1, ADR-0016 and ADR-0017.

## Components

| Module | Does |
|---|---|
| `broker/marketdata.py` | Broker-neutral types and the `MarketDataSource` / `TickFeed` interfaces |
| `broker/kite.py` | Kite v3: instrument dump, historical minute candles (60-day windows, 3 req/s), binary tick parser, WebSocket feed with reconnect and resubscribe in full mode |
| `broker/fixtures.py` | The same interfaces from recorded files; tick-recording replay |
| `marketdata/calendar.py` + `nse_calendar.yaml` | NSE sessions 2023 to 2026: holidays, special and Muhurat sessions, breaks |
| `marketdata/instruments.py` | Instrument master (NSE EQ and indices) with renames and retirements logged |
| `marketdata/symbol_changes.py` | NSE symbol-change list and point-in-time resolution to a company's latest symbol |
| `marketdata/fo_membership.py` | Point-in-time F&O membership from NSE F&O bhavcopies (legacy and UDiFF formats), renames merged |
| `marketdata/corporate_actions.py` | Splits and bonuses from NSE's corporate-actions CSV; the adjustment factor used on read |
| `marketdata/historical.py` | Backfill with validation, provenance and correction log; download dates and re-pulls; dataset hash |
| `marketdata/bars.py` | Pure tick-to-1-minute bar builder |
| `marketdata/live.py` | Live bar service and tick recorder |
| `marketdata/repair.py` | End-of-day fetch and live-vs-broker comparison; pre-open volume verdict |
| `marketdata/completeness.py` | Completeness report by category, with survivorship |
| `marketdata/cli.py` | `algot data ...` commands |

Schema changes are in migration `0002`: `candles_1m.ingest_event_id`, symbol-keyed
`fo_membership`, and `market_halts`. Migration `0003` adds `hist_downloads` and
`symbol_changes` (review answers, 10 Dec).

## Bar rules (FR-03)

- Bars cover [t, t+60 s) of exchange time, 09:15 to 15:29 bar starts on a normal day.
- Volume = cumulative day volume at the bar's last tick minus the last cumulative volume seen
  before the bar started. The 09:15 baseline is the pre-open matched volume when a pre-open
  tick was seen; otherwise the first bar is flagged `PREOPEN_UNKNOWN`.
- Volume that cannot be placed in a minute (feed gap, first observation after 09:15, minutes
  without ticks while volume moved, a tick arriving after its bar closed) is stored as
  `unattributed_volume` on the next bar, which is flagged. For each instrument-day,
  sum(volume + unattributed) + unplaced = last cumulative - first baseline (property-tested).
- A fall in cumulative volume flags the bar `VOLUME_RESET`; 3 resets in a day raise a
  `bar_volume_resets` event for alerting (M4 sends it).
- Bars close 2 s after their end and never change afterwards; live bars are insert-only.
- Minutes with no ticks while the feed stayed connected and volume did not move are stored as
  synthetic zero-volume bars flagged `NO_TRADE | SYNTHETIC`: the direct evidence the
  completeness report needs.
- Flags (`quality_flags`, never renumbered): INCOMPLETE 1, UNATTRIBUTED 2, VOLUME_RESET 4,
  PREOPEN_UNKNOWN 8, LATE_TICK 16, NO_TRADE 32, SYNTHETIC 64, EXCLUDED 128. Strategies skip
  any bar with 1, 2, 4, 8, 16 or 128 (`bars.UNUSABLE`).

## Historical data and provenance (FR-04)

- `kite_hist` is the canonical research dataset; `live` rows are never touched by ingestion.
- Each request writes one `hist_ingest` event (window, SHA-256 of the response body, counts);
  each bar it writes carries that event id.
- Re-downloads are idempotent. A changed bar's old and new values go into a
  `candle_correction` event before the update. A bar missing from a re-download is logged and
  kept.
- Validation: impossible bars (high below low, non-positive price, not on a minute, outside the
  session or on a closed day, duplicate) are not stored and are logged as `candle_rejected`. A
  bar that moves more than 10% from the last good close is stored flagged `EXCLUDED`.
- Kite history arrives split- and bonus-adjusted as of the download date (ADR-0016).
  `hist_downloads` records each instrument's covered range and oldest and latest download
  day. When a split or bonus goes ex after the oldest download day, `repull-adjusted`
  re-downloads that instrument's whole range so all its bars share one basis; until then,
  research reads apply only the later actions. `candle_data_hash` gives the hash for `runs.data_hash`.

## Completeness report (P1-03, P1-07)

Every expected minute of every instrument-day in scope lands in exactly one category:
complete, halt (including special-session breaks), excluded, no_trade (live evidence only),
missing (live saw trades, broker has no candle), unresolved (no evidence). The target is
missing + unresolved under 0.1% of expected minutes, on point-in-time F&O members on days with
membership evidence. Members with no history at all are reported in the survivorship table
(full / partial / none) instead of the minute counts. The report states the no-history count
and its share of members, and flags it above `market_data.no_history_flag_pct` (5%); the flag
is a warning and does not change PASS/FAIL; a member with history but a missing
day counts that whole day as unresolved.

## End-of-day repair

`algot data eod` fetches the day's broker candles, stores them, and puts every minute in one
category: match, volume_diff, price_diff, live_unusable, both_no_trade,
live_traded_hist_missing, hist_only. Volume tolerance is 5% per bar (config). It also votes,
per instrument with a pre-open tick, whether Kite's 09:15 candle includes pre-open volume; the
verdict needs at least 3 agreeing instruments and twice as many agreeing as inconclusive.

## Commands

All take `--env paper`. Broker access needs `ALGOT_KITE_API_KEY` and `ALGOT_KITE_ACCESS_TOKEN`
(from the day's manual login) in the environment, never in files; `--fixtures DIR` uses
recorded fixtures instead.

Daily login (ADR-0020), with `ALGOT_KITE_API_KEY` and `ALGOT_KITE_API_SECRET` in the environment:

```
algot kite login --env paper --token-file /path/to/kite-token.env
```

Load that file into the environment of the jobs below. The token expires at 6 AM the next day.
Kite calls are retried after network errors, HTTP 429 and HTTP 5xx (5 retries, 31 s of waiting
in all). A rejected token is not retried: the job stops and asks for a new login, and `record`
first saves the bars it already has.

```
algot data calendar-sync --env paper
algot data instruments-sync --env paper
algot data symbol-changes --env paper --download                  # or --csv symbolchange.csv
algot data fo-membership --env paper --download-from 2023-01-01   # NSE archives -> var/data/bhavcopy_fo
algot data corporate-actions --env paper --csv CF-CA-equities.csv  # NSE corporate actions export
algot data halts --env paper --csv halts.csv                       # symbol,kind,start,end,source,note
algot data backfill --env paper --from 2023-01-02 --to 2026-12-04  # default: all F&O members
algot data repull-adjusted --env paper                             # after corporate-actions reports stale histories
algot data record --env paper --symbols RELIANCE,INFY,...          # in market hours, until the close
algot data eod --env paper --date 2026-12-08 --symbols RELIANCE,INFY,...
algot data completeness --env paper --from 2023-01-02 --to 2026-12-04
algot data compliance-ban --env paper --download-from 2023-01-02    # F&O ban lists (docs/compliance.md)
algot data compliance-bands --env paper --download-from 2023-01-02  # price-band lists
algot data compliance-surveillance --env paper --download           # today's ASM/GSM lists
algot data compliance-coverage --env paper --from 2023-01-02 --to 2026-12-04
```

Order for a fresh database: calendar-sync, instruments-sync, symbol-changes, fo-membership,
corporate-actions, backfill, completeness, then the compliance loaders (symbol-changes must
come before them so renamed symbols resolve). After each new corporate-actions load, run
repull-adjusted if it reports stale histories.

NSE's archive refuses quick downloads (HTTP 403 after about 490 unpaced requests in the first
real run), so `fo-membership --download-from` waits 1.5 s between requests
(`--download-delay` changes it). On a 403 or any other HTTP or network error it stops, keeps
the files already saved, prints the day it stopped on and builds membership from the files on
disk; run it again later to resume, since files on disk are skipped.

## Running the jobs in Docker

`deploy/docker-compose.yml` has a one-off `jobs` service (profile `jobs`, so `up` never starts
it). It runs the same `algot` commands as above inside the image, as user `algot` (uid 10001).
It reads these host paths under `ALGOT_HOST_DIR` (default: the repo's git-ignored `var/`; on
the server, a folder outside the checkout such as `/srv/algot`):

| Host path | In the container | Content |
|---|---|---|
| `kite.env` | not mounted; compose reads it | `ALGOT_KITE_API_KEY=` and `ALGOT_KITE_API_SECRET=`. Owner-only (0600). Never in git or chat. |
| `kite-api-key.env` | not mounted; compose reads it for the `engine` service only | `ALGOT_KITE_API_KEY=` only (the tick feed needs it; the engine never gets the API secret). Owner-only (0600). |
| `kite/kite-token.env` | `/app/var/kite/kite-token.env` (read-only in `engine`) | the day's `ALGOT_KITE_ACCESS_TOKEN`, written by `kite login`; the engine re-reads it each morning (`paper.kite_session_file`) |
| `data/` | `/app/var/data` | tick recordings, NSE downloads, reports (`market_data.data_dir`) |

One-time setup on the host (the folders must belong to uid 10001, or the jobs cannot write):

```bash
export ALGOT_HOST_DIR=/srv/algot        # leave unset to use the repo's var/
sudo install -d -m 0755 "$ALGOT_HOST_DIR"
sudo install -d -o 10001 -g 10001 -m 0750 "$ALGOT_HOST_DIR/data"
sudo install -d -o 10001 -g 10001 -m 0700 "$ALGOT_HOST_DIR/kite"
sudo install -m 0600 /dev/null "$ALGOT_HOST_DIR/kite.env"
sudoedit "$ALGOT_HOST_DIR/kite.env"     # type the two ALGOT_KITE_* lines yourself
sudo sh -c 'umask 077; grep "^ALGOT_KITE_API_KEY=" "$0/kite.env" > "$0/kite-api-key.env"' "$ALGOT_HOST_DIR"
```

The engine service refuses to start without `kite-api-key.env`. Running `deploy/test-engine-kite.sh`
(also in CI) checks with dummy values that the engine container sees the key and the token
file, not the API secret, and cannot write `kite/`.

Every day, then the jobs (compose reads `kite-token.env` at the start of each `run`, so a new
login takes effect on the next command):

```bash
alias algot-jobs='docker compose -f deploy/docker-compose.yml run --rm jobs'
docker compose -f deploy/docker-compose.yml up -d postgres
docker compose -f deploy/docker-compose.yml run --rm engine-migrate
algot-jobs kite login --env paper --token-file /app/var/kite/kite-token.env
algot-jobs data backfill --env paper --from 2026-11-01 --to 2026-12-04 --symbols RELIANCE,INFY
algot-jobs data record --env paper --symbols RELIANCE,INFY,...      # in market hours, until the close
algot-jobs data eod --env paper --date 2026-12-08 --symbols RELIANCE,INFY,...
```

### Every trading morning (paper engine)

The server starts at 08:30 IST; the engine builds the day's universe at 09:00 and fails closed
on anything missing. The data is loaded by `deploy/preopen.sh`, run by systemd; the Kite login
stays manual:

| When | What | Unit |
|---|---|---|
| 08:35 IST (or at boot, if later) | `preopen.sh --nse`: calendar, ban list for D, price bands dated P (they apply to D), today's ASM/GSM, F&O membership from P's bhavcopy, coverage report | `algot-preopen-nse.timer` |
| after 08:30, by hand | `algot-jobs kite login --env paper --token-file /app/var/kite/kite-token.env` | |
| as soon as the token file changes | `preopen.sh --kite`: Kite instrument master, P's 1-minute candles for all F&O members, coverage report | `algot-preopen-kite.path` |
| 09:00 IST | the engine reads the token file itself (no restart) and builds the universe | engine |

D is today and P the previous session from the image's NSE calendar; on a closed day the
script does nothing. Every step is safe to re-run. The Kite part takes a few minutes (mostly
the backfill of P for ~200 stocks), so log in by about 08:50.

Install once on the server (root), after the host folders above exist:

```bash
sudo deploy/systemd/install.sh /path/to/k-trade /srv/algot   # fills in paths, enables both
systemctl list-timers algot-preopen-nse.timer
journalctl -u algot-preopen-nse -u algot-preopen-kite --since today   # what ran, what failed
```

A failed step marks its unit failed (exit 1) and the other steps still run. By hand, the same
script runs everything at once: `deploy/preopen.sh [--all|--nse|--kite] [YYYY-MM-DD]`; without a
login from today the Kite part stops with exit 2.

Input files (`--csv`, `--bhav-dir`, `--replay`) must be inside the data folder: copy them to
`$ALGOT_HOST_DIR/data/inbox/` and pass `/app/var/data/inbox/<file>`. Output paths printed by
the jobs (`/app/var/data/...`) are under `$ALGOT_HOST_DIR/data/` on the host. The service uses
the development database password unless `ALGOT_DEV_DB_PASSWORD` is set (M5 replaces this).

## First real-data run (once Kite credentials exist)

1. Run the commands above for a short window (one month, five instruments) and read the
   completeness report.
2. Record 5 sessions for 20 to 50 liquid F&O names, run `eod` after each, and check the
   per-bar match rate and the pre-open verdict. This is the M2 gate item "live bar volume
   within tolerance of broker candles for 5 sessions" and settles the pre-open convention.
3. Copy one recorded session into `tests/fixtures/kite/` to replace the synthetic tick
   frames with a real recording.
4. Spot-check Kite's adjustment for one split and one bonus against NSE records (ADR-0016).
   Check that `symbol-changes --download` parses NSE's live file and that a known rename
   (ZOMATO to ETERNAL, April 2025) comes out as one member (ADR-0017).
5. Run the full backfill (at least 2 years) and the completeness report on the acceptance
   universe; Raj decides on vendor data from the survivorship table.

## Closing auction session (CAS): dated close per stock group

NSE moved the end of continuous trading for cash stocks with derivatives (F&O stocks, the
closing-auction group) twice in 2026. The first real Kite download shows it: F&O stocks' last
1-minute bar is 15:14 (360 bars) from 3 Aug to 4 Dec 2026, and 15:29 (375 bars) before that and
from 7 Dec 2026.

| Period | F&O stocks: continuous trading | Closing auction (CAS) | Other stocks |
|---|---|---|---|
| to 31 Jul 2026 | 09:15-15:30 | none | 09:15-15:30 |
| 3 Aug to 4 Dec 2026 | 09:15-15:15 | 15:15-15:35 | 09:15-15:30 |
| from 7 Dec 2026 | 09:15-15:30 | 15:30-15:40 | 09:15-15:30 |

Sources: SEBI circular of 16 Jan 2026 (CAS framework); NSE circular NSE/CMTR/73362 of 18 Mar
2026 (CAS guidelines, as cited by brokers); SEBI circular
HO/47/11/11(3)2025-MRD-POD2/I/23843/2026 of 15 Oct 2026 and NSE's cash-segment circular of 3 Dec
2026 (revised timings from 7 Dec). Stock F&O contracts trade to 15:40, then 15:45 from 7 Dec.

`nse_calendar.yaml` lists these as `close_rules` (group `FO`, dated, with the auction window).
`NseCalendar.day(d, "FO")` and `SessionDay.for_group()` give a NORMAL session's hours for the
group. The completeness report expects F&O members' minutes only to their group close, so the
auction minutes no longer count as missing; explicit tokens use the FO close on the days
`fo_membership` lists them. `trading_calendar` in the database still holds the market-wide
session (unchanged schema); the rules come from the reviewed file. Special and Muhurat sessions
keep their listed hours: NSE sets their auction offsets separately, and they are not modelled.

### Please confirm (Raj)

1. **Decided 13 Dec 2026: option A** (keep the window, use the real 15:15 close). Spec v1.1
   drafted in `docs/research/m0-research-spec-v1.1.md` section 13 (v1.0 unchanged). Original question:
   **M0 spec v1.0 section 2 says "a session is a normal NSE equity session, 09:15 to 15:30".**
   For the whole research universe (F&O stocks) that was false from 3 Aug to 4 Dec 2026:
   continuous trading ended 15:15 and the official close came from the auction. Pick one,
   which makes spec v1.1: (a) define the session per stock from the calendar's close rules,
   or (b) exclude 3 Aug to 4 Dec 2026 from research and the holdout. Either way the affected
   backtests re-run. The window would sit inside a six-month holdout ending in late 2026, so
   this needs deciding before any holdout is spent.
2. **Daily close used by gap, ATR and the band check** is the CAS price in that window and
   after 7 Dec (before: VWAP of the last 30 minutes). Kite's daily candle carries the official
   close. Confirm this is acceptable in v1.1, or name another definition.
3. **Engine and backtest times inside the window**: time exits (15:00 long, 14:50 short) and
   the 15:10 flatten are before 15:15, but `flatten_escalate` (15:15) and the hard order window
   end (15:20) fall in the auction transition, where continuous orders are not accepted. Zerodha's
   MIS square-off time during that window also needs checking (the spec cites 15:25). From 7 Dec
   nothing changes, as long as the CAS rules stay as they are now.
4. **Backtest code still assumes 375 bars and a 15:29 last bar** (`strategy/base.py`
   `SESSION_BARS`, the prior-close lock check in `backtest/db.py`). For F&O stocks in the window
   the last bar is 15:14, and RVOL's 95% session-completeness rule passes at 360/375 only by a
   small margin. Not changed here; it follows the decision in item 1.
5. **Code follow-ups for spec v1.1: done** (v1.1 approved 13 Dec 2026). `backtest/session.py`
   gives each instrument-day's session length from the calendar; RVOL completeness uses it,
   the prior-close lock check uses the session's last bar, a session closing before 15:25 is
   squared off at its last bar, and `SPEC_VERSION` is "1.1". Golden hashes unchanged.
6. **Record the NSE circular number** for the 7 Dec change (3 Dec 2026, cash segment) in
   `nse_calendar.yaml`; it came from news reports, not the NSE page itself.

## Open items

- The pre-open volume convention is unknown until step 2 above; the first bar stays flagged
  where pre-open volume could not be separated.
- 2023 holidays in `nse_calendar.yaml` are from memory of the NSE circular and need checking
  before 2023 data is used; 2027 needs adding when NSE publishes it (mid-December 2026).
- F&O ban list, ASM/GSM and price-band evidence (M0 spec section 3.1): loaders built in M3
  ([compliance.md](compliance.md)). ASM/GSM history can be loaded from NSE's archive
  (`REG_IND<ddmmyy>.csv`, PR #31); on 13 Dec 2026 only about 8 to 14 Dec was loaded.
- Nifty 500 `index_membership` is not loaded yet (benchmark universe, M3).
- The fixtures are synthetic but follow Kite's documented formats; the contract tests run
  the Kite client against them, and `ALGOT_KITE_CONTRACT_LIVE=1` runs them against Kite.
