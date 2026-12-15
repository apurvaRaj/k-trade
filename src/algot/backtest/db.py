"""Research dataset read from PostgreSQL (M2 tables), loaded lazily one session at a time.

- Sessions: NORMAL days of ``trading_calendar`` (special and Muhurat sessions are excluded).
- Bars: ``kite_hist`` 1-minute candles, adjusted on read for corporate actions after their
  download date (ADR-0016). Daily bars are aggregated from the same minute bars.
- Evidence: F&O membership by token (ADR-0017), Nifty 500 from ``index_membership``,
  circuit locks from ``market_halts``, and the F&O ban, ASM/GSM and
  price-band lists from the compliance tables (``algot data compliance-*``). A date without a
  complete list, or a covered band list without the instrument, gives None: the universe then
  excludes the instrument-day (fail closed, ADR-0019).
- F&O membership on day D: D's own list by default (kept for tests and the M2 reports).
  The trading engine, paper and live alike, and research backtests (spec v1.2 section 14)
  pass ``fo_membership_from_previous_session``:
  D's bhavcopy exists only after D's close, so D uses the previous session's list (docs/oms.md
  item 17, approved by Raj on 13 Dec 2026).
- The data hash covers the candles and the checksums of the compliance files in range.
"""

from __future__ import annotations

import hashlib
from collections import OrderedDict, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import Connection, Engine, func, select
from sqlalchemy.dialects.postgresql import aggregate_order_by

from algot.backtest.dataset import DayEvidence, InstrumentMeta
from algot.backtest.session import last_bar_start
from algot.clock import IST
from algot.domain.ticks import to_paise
from algot.domain.types import Bar, DailyBar
from algot.marketdata.compliance.store import ComplianceEvidence, load_evidence
from algot.marketdata.corporate_actions import adjusted_as_of, adjustment_factor
from algot.marketdata.historical import candle_data_hash
from algot.persistence.models import (
    Candle1m,
    CorporateAction,
    FoMembership,
    IndexMembership,
    Instrument,
    MarketHalt,
    TradingCalendar,
    table_of,
)

NIFTY_50_TOKEN = 256265
NIFTY_500 = "NIFTY 500"
SOURCE = "kite_hist"
LOOKBACK_SESSIONS = 60  # ATR, 20-day liquidity and 14-session RVOL need history before start
CACHE_DAYS = 20

Periods = list[tuple[date, date | None]]


def _covers(periods: Periods, d: date) -> bool:
    return any(f <= d and (t is None or d <= t) for f, t in periods)


class DbDataset:
    def __init__(
        self,
        engine: Engine,
        start: date,
        end: date,
        *,
        tokens: Iterable[int] | None = None,
        index_token: int = NIFTY_50_TOKEN,
        fo_membership_from_previous_session: bool = False,
    ) -> None:
        self.engine = engine
        self.fo_from_previous = fo_membership_from_previous_session
        self.index_token = index_token
        self.name = f"kite_hist {start}..{end}"
        self._hash: str | None = None
        self._cache: OrderedDict[date, dict[int, list[Bar]]] = OrderedDict()
        with engine.connect() as conn:
            cal = table_of(TradingCalendar)
            days = [
                r[0]
                for r in conn.execute(
                    select(cal.c.trade_date)
                    .where(cal.c.session_type == "NORMAL", cal.c.trade_date <= end)
                    .order_by(cal.c.trade_date)
                )
            ]
            first = next((i for i, d in enumerate(days) if d >= start), len(days))
            self._calendar = days[max(0, first - LOOKBACK_SESSIONS) :]
            self._sessions = [d for d in self._calendar if d >= start]
            lo = self._calendar[0] if self._calendar else start

            fo = table_of(FoMembership)
            self._fo: dict[int, Periods] = defaultdict(list)
            for tok, f, t in conn.execute(
                select(fo.c.instrument_token, fo.c.from_date, fo.c.to_date).where(
                    fo.c.instrument_token.is_not(None),
                    fo.c.from_date <= end,
                    (fo.c.to_date.is_(None)) | (fo.c.to_date >= lo),
                )
            ):
                self._fo[int(tok)].append((f, t))
            im = table_of(IndexMembership)
            self._n500: dict[int, Periods] = defaultdict(list)
            for tok, f, t in conn.execute(
                select(im.c.instrument_token, im.c.from_date, im.c.to_date).where(
                    im.c.index_name == NIFTY_500
                )
            ):
                self._n500[int(tok)].append((f, t))
            wanted = set(tokens) if tokens is not None else set(self._fo) | set(self._n500)
            wanted.add(index_token)
            ins = table_of(Instrument)
            self._meta: dict[int, InstrumentMeta] = {}
            for tok, sym, tick in conn.execute(
                select(ins.c.instrument_token, ins.c.tradingsymbol, ins.c.tick_size).where(
                    ins.c.instrument_token.in_(sorted(wanted))
                )
            ):
                self._meta[int(tok)] = InstrumentMeta(int(tok), sym, to_paise(float(tick)))
            ca = table_of(CorporateAction)
            self._actions: dict[int, list[tuple[date, Decimal, Decimal]]] = defaultdict(list)
            for tok, ex, frm, to in conn.execute(
                select(ca.c.instrument_token, ca.c.ex_date, ca.c.ratio_from, ca.c.ratio_to)
            ):
                self._actions[int(tok)].append((ex, frm, to))
            mh = table_of(MarketHalt)
            self._locks: dict[int, list[tuple[datetime, datetime]]] = defaultdict(list)
            for tok, s, e in conn.execute(
                select(mh.c.instrument_token, mh.c.start_ts, mh.c.end_ts).where(
                    mh.c.kind == "CIRCUIT_LOCK", mh.c.instrument_token.is_not(None)
                )
            ):
                self._locks[int(tok)].append((s, e))
            self._daily = self._load_daily(conn, lo, end)
            self._compliance: ComplianceEvidence = load_evidence(
                conn, lo, end, symbols=[m.symbol for m in self._meta.values()]
            )

    # ---------------------------------------------------------------- Dataset

    def sessions(self) -> Sequence[date]:
        return self._sessions

    def calendar(self) -> Sequence[date]:
        return self._calendar

    def instruments(self) -> Mapping[int, InstrumentMeta]:
        return self._meta

    def daily(self, token: int) -> Sequence[DailyBar]:
        return self._daily.get(token, [])

    def minute_bars(self, token: int, day: date) -> Sequence[Bar]:
        if day not in self._cache:
            self._cache[day] = self._load_day(day)
            while len(self._cache) > CACHE_DAYS:
                self._cache.popitem(last=False)
        else:
            self._cache.move_to_end(day)
        return self._cache[day].get(token, [])

    def evidence(self, token: int, day: date) -> DayEvidence:
        fo = self._fo.get(token)
        prev = self._prev_session(day)
        locked = None
        if prev is not None and token in self._locks:
            last = last_bar_start(prev, None if fo is None else _covers(fo, prev))
            close_at = datetime.combine(prev, last, tzinfo=IST)
            locked = any(s <= close_at < e for s, e in self._locks[token])
        meta = self._meta.get(token)
        comp = self._compliance
        band = comp.band(meta.symbol, day) if meta is not None else None
        return DayEvidence(
            fo_member=self._fo_member(fo, day, prev),
            nifty500=_covers(self._n500.get(token, []), day),
            locked_prev_close=locked,
            fo_ban=comp.banned(meta.symbol, day) if meta is not None else None,
            surveillance=comp.under_surveillance(meta.symbol, day) if meta is not None else None,
            band_kind=band[0] if band is not None else None,
            band_pct=band[1] if band is not None else None,
        )

    def compliance_gaps(self, start: date, end: date) -> dict[str, list[date]]:
        return self._compliance.gaps(d for d in self._calendar if start <= d <= end)

    def data_hash(self) -> str:
        if self._hash is None:
            start = datetime.combine(self._calendar[0], time(0), tzinfo=IST)
            end = datetime.combine(self._calendar[-1], time(23, 59), tzinfo=IST)
            with self.engine.connect() as conn:
                candles, _ = candle_data_hash(conn, sorted(self._meta), start, end, SOURCE)
            files = self._compliance.file_hashes
            if not files:
                self._hash = candles  # unchanged when no compliance file is loaded
            else:
                h = hashlib.sha256(candles.encode())
                for sha in files:
                    h.update(f"|compliance|{sha}".encode())
                self._hash = h.hexdigest()
        return self._hash

    # ---------------------------------------------------------------- loading

    def _fo_member(self, fo: Periods | None, day: date, prev: date | None) -> bool | None:
        if fo is None:
            return None
        if not self.fo_from_previous:
            return _covers(fo, day)
        # docs/oms.md item 17: the list known before 09:15 is the previous session's. No
        # previous session in range: no evidence (fail closed, ADR-0019).
        return None if prev is None else _covers(fo, prev)

    def _prev_session(self, day: date) -> date | None:
        i = self._calendar.index(day) if day in self._calendar else -1
        return self._calendar[i - 1] if i > 0 else None

    def _adjust(self, token: int, ts: datetime, ingested: datetime) -> tuple[float, float]:
        acts = self._actions.get(token)
        if not acts:
            return 1.0, 1.0
        f = adjustment_factor(acts, ts.astimezone(IST).date(), adjusted_as_of(SOURCE, ts, ingested))
        return float(f.price), float(f.volume)

    def _load_day(self, day: date) -> dict[int, list[Bar]]:
        c = table_of(Candle1m)
        start = datetime.combine(day, time(0), tzinfo=IST).astimezone(UTC)
        out: dict[int, list[Bar]] = defaultdict(list)
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(
                    c.c.instrument_token,
                    c.c.ts,
                    c.c.open,
                    c.c.high,
                    c.c.low,
                    c.c.close,
                    c.c.volume,
                    c.c.quality_flags,
                    c.c.ingested_at,
                )
                .where(
                    c.c.source == SOURCE,
                    c.c.ts >= start,
                    c.c.ts < start + timedelta(days=1),
                    c.c.instrument_token.in_(sorted(self._meta)),
                )
                .order_by(c.c.instrument_token, c.c.ts)
            )
            for tok, ts, o, h, lo, cl, v, flags, ing in rows:
                pf, vf = self._adjust(int(tok), ts, ing)
                out[int(tok)].append(
                    Bar(
                        ts.astimezone(IST),
                        float(o) * pf,
                        float(h) * pf,
                        float(lo) * pf,
                        float(cl) * pf,
                        round(int(v) * vf),
                        int(flags),
                    )
                )
        return dict(out)

    def _load_daily(self, conn: Connection, lo: date, hi: date) -> dict[int, list[DailyBar]]:
        c = table_of(Candle1m)
        ist_day = func.date(func.timezone("Asia/Kolkata", c.c.ts)).label("d")
        # First open and last close of each day come from the same grouped query (ordered
        # array aggregates). An earlier version fetched them with one IN list of every
        # instrument-day's first and last timestamp, which exceeds PostgreSQL's 65,535
        # bind-parameter limit on a full research period (about 280 stocks x 700 days).
        day_open = func.array_agg(aggregate_order_by(c.c.open, c.c.ts.asc()))[1]
        day_close = func.array_agg(aggregate_order_by(c.c.close, c.c.ts.desc()))[1]
        q = (
            select(
                c.c.instrument_token,
                ist_day,
                func.max(c.c.ts),
                day_open,
                func.max(c.c.high),
                func.min(c.c.low),
                day_close,
                func.sum(c.c.volume),
                func.max(c.c.ingested_at),
            )
            .where(
                c.c.source == SOURCE,
                c.c.ts >= datetime.combine(lo, time(0), tzinfo=IST),
                c.c.ts < datetime.combine(hi + timedelta(days=1), time(0), tzinfo=IST),
                c.c.instrument_token.in_(sorted(self._meta)),
            )
            .group_by(c.c.instrument_token, ist_day)
        )
        out: dict[int, list[DailyBar]] = defaultdict(list)
        for tok, d, t1, o, h, lo_, cl, v, ing in conn.execute(q):
            tok = int(tok)
            if o is None or cl is None:
                continue
            pf, vf = self._adjust(tok, t1, ing)
            out[tok].append(
                DailyBar(
                    d,
                    float(o) * pf,
                    float(h) * pf,
                    float(lo_) * pf,
                    float(cl) * pf,
                    round(int(v) * vf),
                )
            )
        return {k: sorted(v, key=lambda b: b.day) for k, v in out.items()}


__all__ = ["NIFTY_50_TOKEN", "DbDataset"]
