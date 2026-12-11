"""Research dataset interface and an in-memory implementation.

The backtester reads only through ``Dataset``. ``MemoryDataset`` holds everything in dicts
(fixtures, synthetic data, and data loaded from PostgreSQL by ``backtest.db``).
Prices are split- and bonus-adjusted as the research read path delivers them (ADR-0016).
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Protocol

from algot.domain.types import Bar, DailyBar


@dataclass(frozen=True, slots=True)
class InstrumentMeta:
    token: int
    symbol: str
    tick_paise: int = 5
    tick_label: str = "estimated"  # point-in-time NSE tick where known, else instrument master


@dataclass(frozen=True, slots=True)
class DayEvidence:
    """Historical filter evidence for one instrument-day (spec 3.1). None = no evidence."""

    fo_member: bool | None = None
    fo_ban: bool | None = None
    surveillance: bool | None = None  # ASM or GSM
    band_low: float | None = None  # absolute band levels, when known as prices
    band_high: float | None = None
    locked_prev_close: bool | None = None
    nifty500: bool | None = None
    band_kind: str | None = None  # FIXED or DYNAMIC (NSE "No Band"), from the band list
    band_pct: float | None = None  # FIXED band, percent of the previous close

    @property
    def has_band(self) -> bool:
        return self.band_kind is not None or (
            self.band_low is not None and self.band_high is not None
        )


COMPLIANCE_DATASETS = ("FO_BAN", "SURVEILLANCE", "PRICE_BAND")


def _covers(ev: DayEvidence, dataset: str) -> bool:
    if dataset == "FO_BAN":
        return ev.fo_ban is not None
    if dataset == "SURVEILLANCE":
        return ev.surveillance is not None
    return ev.has_band


class Dataset(Protocol):
    name: str
    index_token: int

    def sessions(self) -> Sequence[date]: ...

    def calendar(self) -> Sequence[date]: ...

    def instruments(self) -> Mapping[int, InstrumentMeta]: ...

    def daily(self, token: int) -> Sequence[DailyBar]: ...

    def minute_bars(self, token: int, day: date) -> Sequence[Bar]: ...

    def evidence(self, token: int, day: date) -> DayEvidence: ...

    def compliance_gaps(self, start: date, end: date) -> dict[str, list[date]]:
        """Sessions in [start, end] without a complete list, per compliance dataset."""
        ...

    def data_hash(self) -> str: ...


@dataclass
class MemoryDataset:
    name: str
    index_token: int
    session_days: list[date]
    meta: dict[int, InstrumentMeta]
    daily_bars: dict[int, list[DailyBar]] = field(default_factory=dict)
    minutes: dict[tuple[int, date], list[Bar]] = field(default_factory=dict)
    evidence_map: dict[tuple[int, date], DayEvidence] = field(default_factory=dict)
    calendar_days: list[date] | None = None  # every trading day with data, incl. lookback
    # Dates with a complete list per compliance dataset; None derives it from evidence_map
    # (a date is covered when any instrument has evidence of that kind on it).
    compliance_days: dict[str, set[date]] | None = None
    _hash: str | None = None

    def sessions(self) -> Sequence[date]:
        return self.session_days

    def calendar(self) -> Sequence[date]:
        return self.calendar_days if self.calendar_days is not None else self.session_days

    def instruments(self) -> Mapping[int, InstrumentMeta]:
        return self.meta

    def daily(self, token: int) -> Sequence[DailyBar]:
        return self.daily_bars.get(token, [])

    def minute_bars(self, token: int, day: date) -> Sequence[Bar]:
        return self.minutes.get((token, day), [])

    def evidence(self, token: int, day: date) -> DayEvidence:
        return self.evidence_map.get((token, day), DayEvidence())

    def compliance_gaps(self, start: date, end: date) -> dict[str, list[date]]:
        if self.compliance_days is None:
            days: dict[str, set[date]] = {k: set() for k in COMPLIANCE_DATASETS}
            for (_, d), ev in self.evidence_map.items():
                for k in COMPLIANCE_DATASETS:
                    if _covers(ev, k):
                        days[k].add(d)
            self.compliance_days = days
        sessions = [d for d in self.session_days if start <= d <= end]
        return {
            k: [d for d in sessions if d not in self.compliance_days.get(k, set())]
            for k in COMPLIANCE_DATASETS
        }

    def data_hash(self) -> str:
        """SHA-256 over every bar and evidence row, in a fixed order."""
        if self._hash is None:
            h = hashlib.sha256()
            for token in sorted(self.meta):
                m = self.meta[token]
                h.update(f"I|{token}|{m.symbol}|{m.tick_paise}\n".encode())
                for d in self.daily_bars.get(token, []):
                    h.update(
                        f"D|{token}|{d.day}|{d.open}|{d.high}|{d.low}|{d.close}|"
                        f"{d.volume}\n".encode()
                    )
            for token, day in sorted(self.minutes):
                for b in self.minutes[(token, day)]:
                    h.update(
                        f"M|{token}|{b.ts.isoformat()}|{b.open}|{b.high}|{b.low}|"
                        f"{b.close}|{b.volume}|{b.flags}\n".encode()
                    )
            for token, day in sorted(self.evidence_map):
                h.update(f"E|{token}|{day}|{self.evidence_map[(token, day)]}\n".encode())
            self._hash = h.hexdigest()
        return self._hash

    def restricted(self, start: date, end: date) -> MemoryDataset:
        """Same data, sessions limited to [start, end] (lookbacks still see earlier data)."""
        return MemoryDataset(
            name=self.name,
            index_token=self.index_token,
            session_days=[d for d in self.session_days if start <= d <= end],
            meta=self.meta,
            daily_bars=self.daily_bars,
            minutes=self.minutes,
            evidence_map=self.evidence_map,
            calendar_days=list(self.calendar()),
            compliance_days=self.compliance_days,
            _hash=self._hash,
        )


def sessions_between(days: Iterable[date], start: date, end: date) -> list[date]:
    return [d for d in days if start <= d <= end]


__all__ = [
    "COMPLIANCE_DATASETS",
    "Dataset",
    "DayEvidence",
    "InstrumentMeta",
    "MemoryDataset",
    "sessions_between",
]
