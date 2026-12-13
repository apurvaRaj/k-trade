"""``algot data ...`` commands (M2). Each prints a one-line summary and returns an exit code.

Broker access needs ALGOT_KITE_API_KEY and ALGOT_KITE_ACCESS_TOKEN in the environment;
``--fixtures DIR`` runs the same command against recorded fixtures instead.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import Engine, select

from algot.broker.fixtures import FixtureMarketData, RecordedTickFeed
from algot.broker.kite import KiteDataClient, KiteTickFeed
from algot.broker.marketdata import AuthError, MarketDataSource, TickFeed
from algot.clock import IST, WallClock
from algot.marketdata import corporate_actions as ca
from algot.marketdata import fo_membership as fo
from algot.marketdata import symbol_changes as sc
from algot.marketdata.bars import BarBuilder
from algot.marketdata.calendar import NseCalendar, SessionDay, load_session_days, sync_calendar
from algot.marketdata.completeness import build_report, report_event_payload
from algot.marketdata.compliance import fetch as cf
from algot.marketdata.compliance import loaders as cl
from algot.marketdata.historical import backfill, repull_stale, stale_histories
from algot.marketdata.instruments import symbol_map, sync_instruments
from algot.marketdata.live import LiveBarService, TickRecorder, session_until
from algot.marketdata.repair import eod_repair
from algot.persistence.db import REPO_ROOT, assert_schema_current, create_db_engine
from algot.persistence.events import record_event
from algot.persistence.models import FoMembership, MarketHalt, table_of
from algot.settings import ConfigError, Settings


def add_parser(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
    common: Callable[[argparse.ArgumentParser], None],
) -> None:
    data = sub.add_parser("data", help="market data jobs (M2)")
    ds = data.add_subparsers(dest="data_command", required=True)

    def cmd(name: str, help_: str) -> argparse.ArgumentParser:
        p = ds.add_parser(name, help=help_)
        common(p)
        p.add_argument("--fixtures", type=Path, help="use recorded fixtures instead of Kite")
        return p

    cmd("calendar-sync", "write the NSE calendar file into trading_calendar")
    p = cmd("audit-step", "record one pre-open step (start, end, result, source checksums)")
    p.add_argument("--step", required=True)
    p.add_argument("--day", type=date.fromisoformat, required=True)
    p.add_argument("--started", type=_aware, required=True)
    p.add_argument("--ended", type=_aware, required=True)
    p.add_argument("--exit-code", type=int, required=True)
    p.add_argument(
        "--source",
        action="append",
        default=[],
        type=Path,
        help="a file or folder (relative to data_dir) whose recent files are checksummed",
    )
    p = cmd("instruments-sync", "refresh the instrument master from Kite")
    p.add_argument("--date", type=date.fromisoformat)
    p = cmd("backfill", "download historical 1-minute candles")
    p.add_argument("--from", dest="start", type=date.fromisoformat, required=True)
    p.add_argument("--to", dest="end", type=date.fromisoformat, required=True)
    p.add_argument("--symbols", help="comma-separated; default: all F&O members with a token")
    p = cmd("fo-membership", "rebuild point-in-time F&O membership from NSE bhavcopies")
    p.add_argument("--bhav-dir", type=Path)
    p.add_argument("--download-from", type=date.fromisoformat)
    p.add_argument("--download-to", type=date.fromisoformat)
    p.add_argument(
        "--download-delay",
        type=float,
        default=fo.DOWNLOAD_DELAY_S,
        help="seconds between NSE archive requests",
    )
    p = cmd("symbol-changes", "load NSE's symbol-change list (run before fo-membership)")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--csv", type=Path)
    src.add_argument("--download", action="store_true", help="fetch it from NSE archives")
    p = cmd("corporate-actions", "load splits and bonuses from an NSE corporate-actions CSV")
    p.add_argument("--csv", type=Path, required=True)
    cmd("repull-adjusted", "re-download histories that a later split or bonus made stale")
    p = cmd("halts", "load halt and circuit-lock intervals from a CSV")
    p.add_argument("--csv", type=Path, required=True, help="symbol,kind,start,end,source,note")
    p = cmd("record", "record today's ticks and build live bars until the close")
    p.add_argument("--symbols", required=True)
    p.add_argument("--replay", type=Path, help="replay a tick recording instead of Kite")
    p = cmd("eod", "end-of-day repair: fetch the day's candles and compare with live bars")
    p.add_argument("--date", type=date.fromisoformat, required=True)
    p.add_argument("--symbols", required=True)
    p = cmd("completeness", "write the data completeness report")
    p.add_argument("--from", dest="start", type=date.fromisoformat, required=True)
    p.add_argument("--to", dest="end", type=date.fromisoformat, required=True)
    p.add_argument("--symbols", help="default: point-in-time F&O members")
    p.add_argument("--out", type=Path)

    # Compliance evidence for the backtest gate (ADR-0019, docs/compliance.md). Public NSE
    # files only; no Kite keys. Missing dates are never filled from other dates.
    def compliance(name: str, help_: str) -> argparse.ArgumentParser:
        p = cmd(name, help_)
        p.add_argument("--fetched-at", type=_aware, help="declare the fetch time (ISO, with zone)")
        p.add_argument(
            "--replace", action="store_true", help="supersede a different file for a covered date"
        )
        return p

    for name, what in (("compliance-ban", "F&O ban lists"), ("compliance-bands", "price bands")):
        p = compliance(name, f"load NSE {what} from a folder, optionally downloading them first")
        p.add_argument("--dir", type=Path, help="default: <data_dir>/compliance/<kind>")
        p.add_argument("--download-from", type=date.fromisoformat)
        p.add_argument("--download-to", type=date.fromisoformat)
    p = compliance("compliance-surveillance", "load ASM/GSM lists (snapshot or history CSV)")
    sv = p.add_mutually_exclusive_group(required=True)
    sv.add_argument("--snapshot", nargs=2, type=Path, metavar=("ASM_JSON", "GSM_JSON"))
    sv.add_argument(
        "--download", action="store_true", help="fetch today's ASM and GSM lists (NSE API)"
    )
    sv.add_argument(
        "--archive",
        action="store_true",
        help="load NSE archive lists REG1_IND/REG_IND<DDMMYY>.csv from --dir (with "
        "--download-from/--download-to: fetch them first); a list dated D applies to the "
        "next session",
    )
    sv.add_argument("--intervals", type=Path, help="history CSV (docs/compliance.md)")
    p.add_argument("--covers-from", type=date.fromisoformat, help="with --intervals")
    p.add_argument("--covers-to", type=date.fromisoformat, help="with --intervals")
    p.add_argument("--dir", type=Path, help="with --archive; default <data_dir>/compliance/reg_ind")
    p.add_argument("--download-from", type=date.fromisoformat, help="with --archive: file date")
    p.add_argument("--download-to", type=date.fromisoformat, help="with --archive: file date")
    p = cmd("compliance-coverage", "report sessions without compliance evidence")
    p.add_argument("--from", dest="start", type=date.fromisoformat, required=True)
    p.add_argument("--to", dest="end", type=date.fromisoformat, required=True)
    p.add_argument("--out", type=Path)


STEP_FILE_DAYS = 7  # source files changed within this many days of the step are listed
STEP_FILE_CAP = 60


def step_audit_payload(
    step: str, day: date, started: datetime, ended: datetime, exit_code: int, sources: list[Path]
) -> dict[str, Any]:
    """Event payload for one pre-open step: times, result and the checksum of each source
    file written or changed shortly before the step ended (never file contents)."""
    horizon = (ended - timedelta(days=STEP_FILE_DAYS)).timestamp()
    found: list[Path] = []
    for src in sources:
        if src.is_file():
            found.append(src)
        elif src.is_dir():
            found.extend(f for f in src.rglob("*") if f.is_file() and f.stat().st_mtime >= horizon)
    found = sorted(set(found), key=lambda f: (f.stat().st_mtime, str(f)))[-STEP_FILE_CAP:]
    files = [
        {
            "path": str(f),
            "sha256": hashlib.sha256(f.read_bytes()).hexdigest(),
            "bytes": f.stat().st_size,
            "mtime": datetime.fromtimestamp(f.stat().st_mtime, tz=IST).isoformat(),
        }
        for f in found
    ]
    return {
        "step": step,
        "day": day.isoformat(),
        "started_at": started.isoformat(),
        "ended_at": ended.isoformat(),
        "exit_code": exit_code,
        "result": "OK" if exit_code == 0 else "FAILED",
        "files": files,
    }


def _aware(text: str) -> datetime:
    at = datetime.fromisoformat(text)
    if at.tzinfo is None:
        raise argparse.ArgumentTypeError("--fetched-at needs a time zone, e.g. +05:30")
    return at


def _source(settings: Settings, fixtures: Path | None) -> MarketDataSource:
    if fixtures is not None:
        return FixtureMarketData(fixtures)
    s = settings.secrets
    if s.kite_api_key is None or s.kite_access_token is None:
        raise ConfigError("ALGOT_KITE_API_KEY and ALGOT_KITE_ACCESS_TOKEN must be set")
    return KiteDataClient(s.kite_api_key.get_secret_value(), s.kite_access_token.get_secret_value())


def _tokens(engine: Engine, symbols: str | None) -> list[int]:
    with engine.connect() as conn:
        if symbols:
            m = symbol_map(conn)
            missing = [s for s in symbols.split(",") if s not in m]
            if missing:
                raise ConfigError(f"unknown symbols: {missing}")
            return [m[s] for s in symbols.split(",")]
        t = table_of(FoMembership)
        return sorted(
            {
                tok
                for (tok,) in conn.execute(select(t.c.instrument_token).distinct())
                if tok is not None
            }
        )


def _data_dir(settings: Settings) -> Path:
    p = Path(settings.config.market_data.data_dir)
    return p if p.is_absolute() else REPO_ROOT / p


def run(args: argparse.Namespace, settings: Settings) -> int:
    clock = WallClock()
    now = clock.now
    md = settings.config.market_data
    engine = create_db_engine(settings.require_database_url())
    assert_schema_current(engine)
    cal = NseCalendar.load()
    cmd = args.data_command
    today = now().astimezone(IST).date()

    if cmd == "calendar-sync":
        with engine.begin() as conn:
            n = sync_calendar(conn, cal)
        print(f"calendar: {n} days written for {cal.years}")
        return 0

    if cmd == "audit-step":
        payload = step_audit_payload(
            args.step,
            args.day,
            args.started,
            args.ended,
            args.exit_code,
            [p if p.is_absolute() else _data_dir(settings) / p for p in args.source],
        )
        with engine.begin() as conn:
            record_event(conn, "PREOPEN_STEP", payload, now())
        print(f"audit: {args.step} {payload['result']}, {len(payload['files'])} source files")
        return 0

    if cmd == "instruments-sync":
        recs = _source(settings, args.fixtures).fetch_instruments("NSE")
        with engine.begin() as conn:
            r = sync_instruments(conn, recs, args.date or today, now())
        print(
            f"instruments: added {r.added}, updated {r.updated}, "
            f"renamed {r.renamed}, retired {r.retired}"
        )
        return 0

    if cmd == "symbol-changes":
        if args.csv is not None:
            text, source = args.csv.read_text(encoding="utf-8"), f"nse_csv:{args.csv.name}"
        else:
            resp = httpx.get(
                sc.SYMBOL_CHANGE_URL,
                headers={"User-Agent": "Mozilla/5.0", "Accept": "*/*"},
                timeout=30,
                follow_redirects=True,
            )
            resp.raise_for_status()
            text, source = resp.text, "nse_symbolchange"
            target = _data_dir(settings) / "reference" / f"symbolchange_{today:%Y%m%d}.csv"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        changes = sc.parse_symbol_change_csv(text)
        with engine.begin() as conn:
            n = sc.store_symbol_changes(conn, changes, source)
            record_event(conn, "symbol_changes_loaded", {"rows": n, "source": source}, now())
        print(f"symbol changes: {n} loaded; run fo-membership again to apply them")
        return 0

    if cmd == "fo-membership":
        bhav_dir = args.bhav_dir or _data_dir(settings) / "bhavcopy_fo"
        start = args.download_from
        if start is not None:
            end = args.download_to or today
            dl = fo.download_bhavcopies(
                cal.trading_days(start, end), bhav_dir, delay=args.download_delay
            )
            print(
                f"bhavcopy: {dl.downloaded} downloaded, "
                f"NSE had no file for {len(dl.missing)} trading days"
            )
            if dl.stopped is not None:
                print(
                    f"bhavcopy: download stopped at {dl.stopped_on} ({dl.stopped}); files so far "
                    "are kept. Rerun later to resume; membership below uses the files on disk."
                )
        daily = fo.load_bhavcopy_dir(bhav_dir)
        if not daily:
            print(f"no bhavcopies in {bhav_dir}")
            return 1
        days = cal.trading_days(min(daily), max(daily))
        with engine.begin() as conn:
            resolver = sc.load_resolver(conn)
            res = fo.store_membership(conn, daily, days, symbol_map(conn), resolver)
            record_event(
                conn,
                "fo_membership_rebuilt",
                {
                    "periods": res.periods,
                    "symbols": res.symbols,
                    "unmapped": res.unmapped_symbols,
                    "renamed": res.renamed,
                    "symbol_changes_known": len(resolver),
                    "days_without_evidence": [d.isoformat() for d in res.days_without_evidence],
                },
                now(),
            )
        print(
            f"fo_membership: {res.periods} periods, {res.symbols} symbols, "
            f"{len(res.unmapped_symbols)} without a Kite instrument, "
            f"{len(res.renamed)} old symbols merged into their company's current symbol, "
            f"{len(res.days_without_evidence)} trading days without a bhavcopy"
        )
        return 0

    if cmd == "corporate-actions":
        actions = ca.parse_nse_corporate_actions_csv(args.csv.read_text(encoding="utf-8"))
        with engine.begin() as conn:
            unmapped = ca.store_actions(
                conn, actions, symbol_map(conn), f"nse_csv:{args.csv.name}", sc.load_resolver(conn)
            )
            stale = stale_histories(conn, today)
        print(
            f"corporate actions: {len(actions)} parsed, "
            f"{len(unmapped)} symbols without an instrument, "
            f"{len(stale)} histories need a re-pull (algot data repull-adjusted)"
        )
        return 0

    if cmd == "halts":
        with engine.begin() as conn, args.csv.open(encoding="utf-8") as fh:
            m, n = symbol_map(conn), 0
            for row in csv.DictReader(fh):
                sym = row["symbol"].strip()
                conn.execute(
                    table_of(MarketHalt)
                    .insert()
                    .values(
                        instrument_token=None if sym in ("", "*") else m[sym],
                        kind=row["kind"].strip(),
                        start_ts=datetime.fromisoformat(row["start"]).replace(tzinfo=IST),
                        end_ts=datetime.fromisoformat(row["end"]).replace(tzinfo=IST),
                        source=row.get("source") or args.csv.name,
                        note=row.get("note") or None,
                    )
                )
                n += 1
        print(f"halts: {n} intervals loaded")
        return 0

    with engine.connect() as conn:
        lo = date.fromisoformat(md.hist_start)
        sessions = load_session_days(conn, lo, today + timedelta(days=7))
    if not sessions:
        raise ConfigError("trading_calendar is empty: run `algot data calendar-sync` first")

    if cmd.startswith("compliance-"):
        return _compliance(args, settings, engine, sessions, now)

    if cmd == "backfill":
        tokens = _tokens(engine, args.symbols)
        results = backfill(
            engine,
            _source(settings, args.fixtures),
            tokens,
            args.start,
            args.end,
            sessions,
            now,
            jump_pct=md.jump_exclude_pct,
        )
        tot = {
            k: sum(getattr(r, k) for r in results)
            for k in (
                "received",
                "inserted",
                "unchanged",
                "corrected",
                "rejected",
                "excluded",
                "vanished",
            )
        }
        print(f"backfill: {len(tokens)} instruments, {len(results)} requests, {json.dumps(tot)}")
        return 0

    if cmd == "repull-adjusted":
        stale, results = repull_stale(
            engine, _source(settings, args.fixtures), sessions, now, jump_pct=md.jump_exclude_pct
        )
        corrected = sum(r.corrected for r in results)
        print(
            f"repull: {len(stale)} histories re-downloaded, {len(results)} requests, "
            f"{corrected} bars corrected"
        )
        return 0

    if cmd == "record":
        day = sessions.get(today)
        if day is None or not day.is_trading:
            print(f"{today} is not a trading day")
            return 0
        tokens = _tokens(engine, args.symbols)
        feed: TickFeed
        if args.replay:
            feed = RecordedTickFeed(args.replay)
        else:
            s = settings.secrets
            if s.kite_api_key is None or s.kite_access_token is None:
                raise ConfigError("ALGOT_KITE_API_KEY and ALGOT_KITE_ACCESS_TOKEN must be set")
            feed = KiteTickFeed(
                s.kite_api_key.get_secret_value(), s.kite_access_token.get_secret_value(), now=now
            )
        delay = timedelta(seconds=md.bar_close_delay_seconds)
        builder = BarBuilder(day.open_at(), day.close_at(), close_delay=delay)
        recorder = TickRecorder(_data_dir(settings) / "ticks" / f"{today:%Y%m%d}.ndjson")
        svc = LiveBarService(
            builder, engine, now, recorder=recorder, reset_alert_count=md.reset_alert_count
        )
        rejected: AuthError | None = None
        try:
            asyncio.run(svc.run(feed, tokens, until=session_until(day.close_at(), delay)))
        except AuthError as exc:  # keep what was recorded, then report the login
            rejected = exc
        summary = svc.finish()
        print(f"record: {summary['bars']} bars, {len(summary['gaps'])} feed gaps")
        if rejected is not None:
            raise rejected
        return 0

    if cmd == "eod":
        day = sessions.get(args.date)
        if day is None or not day.is_trading:
            print(f"{args.date} is not a trading day")
            return 1
        report = eod_repair(
            engine,
            _source(settings, args.fixtures),
            day,
            _tokens(engine, args.symbols),
            sessions,
            now,
            volume_tolerance_pct=md.volume_tolerance_pct,
            jump_pct=md.jump_exclude_pct,
        )
        print(
            f"eod {args.date}: {json.dumps(report.totals())}; pre-open: {report.preopen['verdict']}"
        )
        return 0

    if cmd == "completeness":
        scope = _tokens(engine, args.symbols) if args.symbols else None
        with engine.begin() as conn:
            comp = build_report(
                conn,
                sessions,
                args.start,
                args.end,
                tokens=scope,
                no_history_flag_pct=md.no_history_flag_pct,
            )
            record_event(conn, "completeness_report", report_event_payload(comp), now())
        out = args.out or _data_dir(settings) / "reports"
        out.mkdir(parents=True, exist_ok=True)
        stem = f"completeness_{args.start:%Y%m%d}_{args.end:%Y%m%d}"
        (out / f"{stem}.md").write_text(comp.to_markdown(), encoding="utf-8")
        (out / f"{stem}.csv").write_text(comp.to_csv(), encoding="utf-8")
        print(
            f"completeness: missing+unresolved {comp.gap_pct()}% "
            f"({'PASS' if comp.passes else 'FAIL'}); "
            f"no history: {comp.no_history} of {comp.members} members "
            f"({comp.no_history_pct()}%{', FLAGGED' if comp.no_history_flagged else ''}); "
            f"report in {out / stem}.md"
        )
        return 0 if comp.passes else 1

    raise ConfigError(f"unknown data command {cmd}")  # pragma: no cover


def _compliance(
    args: argparse.Namespace,
    settings: Settings,
    engine: Engine,
    sessions: Mapping[date, SessionDay],
    now: Callable[[], datetime],
) -> int:
    cmd = args.data_command
    trading = sorted(d for d, s in sessions.items() if s.is_trading)
    root = _data_dir(settings) / "compliance"
    if cmd == "compliance-coverage":
        days = [d for d in trading if args.start <= d <= args.end]
        cov = cl.coverage_report(engine, days)
        out = args.out or _data_dir(settings) / "reports"
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"compliance_coverage_{args.start:%Y%m%d}_{args.end:%Y%m%d}.md"
        path.write_text(cov.to_markdown(), encoding="utf-8")
        missing = {k: len(v) for k, v in cov.gaps.items()}
        print(f"compliance coverage: {cov.sessions} sessions, missing {missing}; report in {path}")
        return 0 if cov.complete else 1

    opts: dict[str, Any] = {"fetched_at": args.fetched_at, "replace": args.replace}
    rep: cl.LoadReport
    if cmd == "compliance-surveillance":
        dest = root / "surveillance"
        if args.intervals is not None:
            if args.covers_from is None or args.covers_to is None:
                raise ConfigError("--intervals needs --covers-from and --covers-to")
            rep = cl.load_surveillance_intervals(
                engine, args.intervals, args.covers_from, args.covers_to, trading, **opts
            )
        elif args.archive:
            dest = args.dir or root / "reg_ind"
            if args.download_from is not None:
                end = args.download_to or args.download_from
                days = [d for d in trading if args.download_from <= d <= end]
                got = cf.download_reg_ind(days, dest, now)
                print(
                    f"download: {len(got.saved)} saved, {len(got.present)} already present, "
                    f"NSE had no file for {len(got.missing)} sessions"
                )
            files = cf.reg_ind_files(dest)
            if not files:
                print(f"no REG1_IND/REG_IND files in {dest}")
                return 1
            rep = cl.load_reg_ind_files(engine, files, trading, **opts)
        else:
            if args.download:
                asm, gsm = cf.fetch_surveillance(dest, now)
            else:
                asm, gsm = args.snapshot
            opens = {d: s.open_at() for d, s in sessions.items() if s.is_trading}
            rep = cl.load_surveillance_snapshot(engine, asm, gsm, opens, **opts)
    else:
        ban = cmd == "compliance-ban"
        dest = args.dir or root / ("fo_ban" if ban else "price_bands")
        if args.download_from is not None:
            end = args.download_to or args.download_from
            days = [d for d in trading if args.download_from <= d <= end]
            got = cf.download_daily(cf.ban_url if ban else cf.band_url, days, dest, now)
            print(
                f"download: {len(got.saved)} saved, {len(got.present)} already present, "
                f"NSE had no file for {len(got.missing)} sessions"
            )
        files = cf.data_files(dest, (".csv",))
        if not files:
            print(f"no files in {dest}")
            return 1
        rep = (
            cl.load_ban_files(engine, files, **opts)
            if ban
            else cl.load_band_files(engine, files, trading, **opts)
        )
    with engine.begin() as conn:
        record_event(conn, "compliance_loaded", rep.as_dict(), now())
    print(rep.summary())
    for err in rep.errors:
        print(f"  error: {err}")
    return 0 if rep.ok else 1
