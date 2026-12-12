"""Data completeness report (addendum P1-03 as corrected by P1-07; M0 spec sections 3.3, 8.1).

Every expected session minute of every instrument-day in scope lands in exactly one category:

- complete: a usable broker candle (kite_hist) exists;
- halt: the minute is inside an exchange halt, circuit lock or session break (market_halts);
- excluded: the candle failed validation (stored flagged EXCLUDED, or rejected and logged);
- no_trade: no candle, and direct evidence that nothing traded: the live feed was connected
  and cumulative volume did not change across the minute (a live NO_TRADE bar);
- missing: no candle, although the live feed saw trades in that minute;
- unresolved: no candle and no evidence either way. A historical gap is never assumed to be
  a no-trade minute.

Expected minutes follow the stock's session: F&O stocks (the closing-auction group) stop
continuous trading at their dated close rule (15:15 from 3 Aug to 4 Dec 2026), and the closing
auction after it has no 1-minute bars, so those minutes are not expected.

The 0.1% target applies to missing + unresolved over all expected minutes (unresolved stays in
the denominator), measured on the acceptance universe: point-in-time F&O members on days with
membership evidence.

Survivorship (architecture R-03) is reported separately: members with full, partial or no
history in the window. Instrument-days of members with no history at all (delisted names
Kite does not serve) are counted there, not in the minute categories, so they cannot hide
gaps in the names that do have data. Members with some history but a missing day count that
whole day as unresolved minutes. The report shows the no-history count and its share of all
members, and flags it when the share is above ``no_history_flag_pct`` (default 5%); the flag
warns, it does not change the minute verdict.
"""

from __future__ import annotations

import csv
import io
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, and_, or_, select

from algot.marketdata.bars import BarFlag
from algot.marketdata.calendar import CloseRule, NseCalendar, SessionDay
from algot.persistence.models import Candle1m, Event, FoMembership, MarketHalt, table_of

CATEGORIES = ("complete", "halt", "excluded", "no_trade", "missing", "unresolved")
TARGET_PCT = Decimal("0.1")
NO_HISTORY_FLAG_PCT = Decimal("5")


def classify_minute(
    m: datetime,
    hist_flags: int | None,
    live: tuple[int, int] | None,  # (flags, volume + unattributed)
    rejected: bool,
    in_halt: bool,
) -> str:
    if in_halt:
        return "halt"
    if hist_flags is not None:
        return "excluded" if hist_flags & BarFlag.EXCLUDED else "complete"
    if rejected:
        return "excluded"
    if live is not None:
        flags, volume = live
        if flags & BarFlag.NO_TRADE and volume == 0 and not flags & BarFlag.INCOMPLETE:
            return "no_trade"
        if volume > 0:
            return "missing"
    return "unresolved"


@dataclass(slots=True)
class DayCounts:
    instrument_token: int
    trade_date: date
    expected: int = 0
    counts: Counter[str] = field(default_factory=Counter)

    @property
    def gap_minutes(self) -> int:
        return self.counts["missing"] + self.counts["unresolved"]


@dataclass(slots=True)
class CompletenessReport:
    start: date
    end: date
    scope: str
    days: list[DayCounts]
    history: dict[str, list[str]]  # full / partial / none -> symbols
    no_evidence_days: list[date]
    no_history_flag_pct: Decimal = NO_HISTORY_FLAG_PCT

    def totals(self) -> dict[str, int]:
        total: Counter[str] = Counter()
        for d in self.days:
            total.update(d.counts)
        return {"expected": sum(d.expected for d in self.days), **{k: total[k] for k in CATEGORIES}}

    def gap_pct(self) -> Decimal:
        t = self.totals()
        if not t["expected"]:
            return Decimal(0)
        return (Decimal(t["missing"] + t["unresolved"]) * 100 / t["expected"]).quantize(
            Decimal("0.0001")
        )

    @property
    def passes(self) -> bool:
        return bool(self.days) and self.gap_pct() < TARGET_PCT

    @property
    def members(self) -> int:
        return sum(len(v) for v in self.history.values())

    @property
    def no_history(self) -> int:
        return len(self.history.get("none", []))

    def no_history_pct(self) -> Decimal:
        if not self.members:
            return Decimal(0)
        return (Decimal(self.no_history) * 100 / self.members).quantize(Decimal("0.01"))

    @property
    def no_history_flagged(self) -> bool:
        return self.no_history_pct() > self.no_history_flag_pct

    def summary(self) -> dict[str, Any]:
        return {
            "from": self.start.isoformat(),
            "to": self.end.isoformat(),
            "scope": self.scope,
            "instrument_days": len(self.days),
            "totals": self.totals(),
            "missing_plus_unresolved_pct": str(self.gap_pct()),
            "target_pct": str(TARGET_PCT),
            "passes": self.passes,
            "history": {k: len(v) for k, v in self.history.items()},
            "no_history_members": self.no_history,
            "no_history_pct": str(self.no_history_pct()),
            "no_history_flag_pct": str(self.no_history_flag_pct),
            "no_history_flagged": self.no_history_flagged,
            "days_without_membership_evidence": len(self.no_evidence_days),
        }

    def to_csv(self) -> str:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["instrument_token", "trade_date", "expected", *CATEGORIES])
        for d in sorted(self.days, key=lambda d: (d.instrument_token, d.trade_date)):
            w.writerow(
                [d.instrument_token, d.trade_date, d.expected, *(d.counts[k] for k in CATEGORIES)]
            )
        return buf.getvalue()

    def to_markdown(self) -> str:
        s, t = self.summary(), self.totals()
        lines = [
            f"# Data completeness report {s['from']} to {s['to']}",
            "",
            f"Scope: {self.scope}. Instrument-days: {s['instrument_days']}.",
            "",
            "| Category | Minutes | % of expected |",
            "|---|---|---|",
        ]
        for k in CATEGORIES:
            pct = Decimal(t[k]) * 100 / t["expected"] if t["expected"] else Decimal(0)
            lines.append(f"| {k} | {t[k]} | {pct:.4f} |")
        lines += [
            f"| **expected** | {t['expected']} | 100 |",
            "",
            f"Missing + unresolved: **{s['missing_plus_unresolved_pct']}%** "
            f"(target under {TARGET_PCT}%): **{'PASS' if self.passes else 'FAIL'}**.",
            "",
            f"Members with no history (not in the minute counts): **{self.no_history}** of "
            f"{self.members} ({self.no_history_pct()}%, flag above {self.no_history_flag_pct}%)"
            + (": **FLAGGED**." if self.no_history_flagged else "."),
            "",
            "## Survivorship (history of point-in-time members in the window)",
            "",
            "| History | Members |",
            "|---|---|",
            *[f"| {k} | {len(v)} |" for k, v in self.history.items()],
            "",
        ]
        if self.history.get("none"):
            lines.append("No history: " + ", ".join(self.history["none"][:50]))
            lines.append("")
        if self.no_evidence_days:
            lines.append(
                "Trading days without F&O membership evidence (excluded): "
                f"{len(self.no_evidence_days)}"
            )
            lines.append("")
        return "\n".join(lines)


def _scope_members(
    conn: Connection, start: date, end: date, trading_days: Sequence[date]
) -> tuple[dict[tuple[str, int | None], list[date]], list[date]]:
    """Member-days per (symbol, token) from fo_membership, and days with no evidence at all."""
    t = table_of(FoMembership)
    rows = conn.execute(
        select(t.c.tradingsymbol, t.c.instrument_token, t.c.from_date, t.c.to_date).where(
            t.c.from_date <= end, or_(t.c.to_date.is_(None), t.c.to_date >= start)
        )
    ).all()
    out: dict[tuple[str, int | None], list[date]] = defaultdict(list)
    covered: set[date] = set()
    for sym, token, f, to in rows:
        for d in trading_days:
            if f <= d and (to is None or d <= to):
                out[(sym, token)].append(d)
                covered.add(d)
    return out, [d for d in trading_days if d not in covered]


def _fo_days(
    conn: Connection, tokens: Sequence[int | None], trading_days: Sequence[date]
) -> dict[int, set[date]]:
    """Days on which each token was a point-in-time F&O member."""
    t = table_of(FoMembership)
    out: dict[int, set[date]] = defaultdict(set)
    rows = conn.execute(
        select(t.c.instrument_token, t.c.from_date, t.c.to_date).where(
            t.c.instrument_token.in_([tok for tok in tokens if tok is not None])
        )
    ).all()
    for token, f, to in rows:
        out[token].update(d for d in trading_days if f <= d and (to is None or d <= to))
    return out


def build_report(
    conn: Connection,
    sessions: Mapping[date, SessionDay],
    start: date,
    end: date,
    *,
    tokens: Iterable[int] | None = None,
    no_history_flag_pct: Decimal = NO_HISTORY_FLAG_PCT,
    close_rules: Sequence[CloseRule] | None = None,
) -> CompletenessReport:
    """Completeness for explicit tokens, or for point-in-time F&O members when tokens is None.

    ``close_rules`` defaults to the reviewed calendar file's rules. Point-in-time F&O members
    are in the FO group by definition; explicit tokens are FO on the days fo_membership lists
    them, otherwise ALL.
    """
    rules = NseCalendar.load().close_rules if close_rules is None else close_rules
    trading_days = sorted(
        d
        for d, s in sessions.items()
        if start <= d <= end and s.is_trading and s.session_type != "MUHURAT"
    )
    if tokens is None:
        members, no_evidence = _scope_members(conn, start, end, trading_days)
        scope = "point-in-time F&O members (acceptance universe)"
    else:
        members = {(str(tok), tok): list(trading_days) for tok in tokens}
        no_evidence = []
        scope = "explicit instruments"
    fo_days = {} if tokens is None else _fo_days(conn, [tok for _, tok in members], trading_days)

    report = CompletenessReport(
        start,
        end,
        scope,
        [],
        {"full": [], "partial": [], "none": []},
        no_evidence,
        no_history_flag_pct,
    )
    for (symbol, token), days in sorted(members.items(), key=lambda kv: kv[0][0]):
        if token is None or not days:
            report.history["none"].append(symbol)
            continue
        fo = set(days) if tokens is None else fo_days.get(token, set())
        day_counts = _token_days(
            conn,
            token,
            [sessions[d].for_group("FO" if d in fo else "ALL", rules) for d in days],
        )
        with_data = [dc for dc, has in day_counts if has]
        if not with_data:
            report.history["none"].append(symbol)
            continue
        report.history["full" if len(with_data) == len(day_counts) else "partial"].append(symbol)
        report.days.extend(dc for dc, _ in day_counts)
    return report


def _token_days(
    conn: Connection, token: int, days: Sequence[SessionDay]
) -> list[tuple[DayCounts, bool]]:
    if not days:
        return []
    lo, hi = days[0].open_at(), days[-1].close_at()
    c = table_of(Candle1m)
    hist: dict[datetime, int] = {}
    live: dict[datetime, tuple[int, int]] = {}
    for r in conn.execute(
        select(c.c.source, c.c.ts, c.c.quality_flags, c.c.volume, c.c.unattributed_volume).where(
            c.c.instrument_token == token, c.c.ts >= lo, c.c.ts < hi
        )
    ):
        ts = r.ts.astimezone(UTC)
        if r.source == "kite_hist":
            hist[ts] = r.quality_flags
        else:
            live[ts] = (r.quality_flags, r.volume + r.unattributed_volume)
    e = table_of(Event)
    rejected = {
        datetime.fromisoformat(p["ts"]).astimezone(UTC)
        for (p,) in conn.execute(
            select(e.c.payload).where(
                e.c.type == "candle_rejected", e.c.payload["token"].as_integer() == token
            )
        )
    }
    h = table_of(MarketHalt)
    halts = [
        (a.astimezone(UTC), b.astimezone(UTC))
        for a, b in conn.execute(
            select(h.c.start_ts, h.c.end_ts).where(
                or_(h.c.instrument_token.is_(None), h.c.instrument_token == token),
                and_(h.c.start_ts < hi, h.c.end_ts > lo),
            )
        )
    ]
    out = []
    for day in days:
        dc = DayCounts(token, day.trade_date)
        has_data = False
        for m in day.minutes():
            dc.expected += 1
            hf = hist.get(m)
            has_data |= hf is not None
            in_halt = any(a <= m < b for a, b in halts)
            dc.counts[classify_minute(m, hf, live.get(m), m in rejected, in_halt)] += 1
        out.append((dc, has_data))
    return out


def report_event_payload(report: CompletenessReport) -> dict[str, Any]:
    return {**report.summary(), "history_symbols": {k: v[:500] for k, v in report.history.items()}}


__all__ = ["CompletenessReport", "DayCounts", "build_report", "classify_minute"]
