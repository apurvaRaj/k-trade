"""Seed complete compliance evidence (ban, ASM/GSM, bands) for database tests."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime

from sqlalchemy import Connection, text


def seed_compliance(
    conn: Connection,
    days: Iterable[date],
    symbols: Iterable[str],
    *,
    banned: Mapping[date, set[str]] | None = None,
    surveillance: Mapping[date, set[str]] | None = None,
    bands: Mapping[str, float | None] | None = None,
    tag: str = "seed",
) -> None:
    """One provenance row per dataset; every day covered; bands DYNAMIC unless given."""
    days, symbols = sorted(days), sorted(symbols)
    ids = {}
    for ds in ("FO_BAN", "SURVEILLANCE", "PRICE_BAND"):
        sha = hashlib.sha256(f"{tag}|{ds}".encode()).hexdigest()
        ids[ds] = conn.execute(
            text(
                "INSERT INTO compliance_files (dataset, source, uri, fetched_at,"
                " fetched_at_basis, sha256, size_bytes, rows, loader_version)"
                " VALUES (:ds, 'test', 'test', :at, 'declared', :sha, 1, 0, 'test') RETURNING id"
            ),
            {"ds": ds, "sha": sha, "at": datetime(2026, 1, 1, tzinfo=UTC)},
        ).scalar_one()
    for d in days:
        for ds, part in (
            ("FO_BAN", "ALL"),
            ("PRICE_BAND", "ALL"),
            ("SURVEILLANCE", "ASM"),
            ("SURVEILLANCE", "GSM"),
        ):
            conn.execute(
                text(
                    "INSERT INTO compliance_coverage (dataset, part, trade_date, file_id)"
                    " VALUES (:ds, :p, :d, :f)"
                ),
                {"ds": ds, "p": part, "d": d, "f": ids[ds]},
            )
        for sym in (banned or {}).get(d, set()):
            conn.execute(
                text(
                    "INSERT INTO fo_ban_entries (trade_date, symbol, raw_symbol, file_id)"
                    " VALUES (:d, :s, :s, :f)"
                ),
                {"d": d, "s": sym, "f": ids["FO_BAN"]},
            )
        for sym in (surveillance or {}).get(d, set()):
            conn.execute(
                text(
                    "INSERT INTO surveillance_entries (trade_date, symbol, framework, raw_symbol,"
                    " file_id) VALUES (:d, :s, 'ASM_ST', :s, :f)"
                ),
                {"d": d, "s": sym, "f": ids["SURVEILLANCE"]},
            )
        for sym in symbols:
            pct = (bands or {}).get(sym)
            conn.execute(
                text(
                    "INSERT INTO price_bands (trade_date, symbol, series, band_kind, band_pct,"
                    " raw_symbol, file_id) VALUES (:d, :s, 'EQ', :k, :p, :s, :f)"
                ),
                {
                    "d": d,
                    "s": sym,
                    "k": "DYNAMIC" if pct is None else "FIXED",
                    "p": pct,
                    "f": ids["PRICE_BAND"],
                },
            )


COMPLIANCE_TABLES = (
    "compliance_coverage",
    "fo_ban_entries",
    "surveillance_entries",
    "price_bands",
    "compliance_files",
)
