"""F&O membership from bhavcopies, and corporate-action parsing and adjustment."""

from __future__ import annotations

import io
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from algot.marketdata import fo_membership as fo
from algot.marketdata.corporate_actions import (
    adjusted_as_of,
    adjustment_factor,
    parse_nse_corporate_actions_csv,
    parse_purpose,
)

LEGACY = (
    "INSTRUMENT,SYMBOL,EXPIRY_DT,STRIKE_PR,OPTION_TYP,OPEN,HIGH,LOW,CLOSE,SETTLE_PR,CONTRACTS,"
    "VAL_INLAKH,OPEN_INT,CHG_IN_OI,TIMESTAMP,\n"
    "FUTIDX,NIFTY,25-Jan-2024,0,XX,1,1,1,1,1,1,1,1,1,03-JAN-2024,\n"
    "FUTSTK,RELIANCE,25-Jan-2024,0,XX,1,1,1,1,1,1,1,1,1,03-JAN-2024,\n"
    "OPTSTK,INFY,25-Jan-2024,1500,CE,1,1,1,1,1,1,1,1,1,03-JAN-2024,\n"
    "FUTSTK,INFY,25-Jan-2024,0,XX,1,1,1,1,1,1,1,1,1,03-JAN-2024,\n"
)
UDIFF = (
    "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt\n"
    "2024-07-08,2024-07-08,FO,NSE,IDF,1,,NIFTY,,2024-07-25\n"
    "2024-07-08,2024-07-08,FO,NSE,STF,2,,RELIANCE,,2024-07-25\n"
    "2024-07-08,2024-07-08,FO,NSE,STO,3,,TCS,,2024-07-25\n"
)


def _zip(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("fo.csv", text)
    return buf.getvalue()


@pytest.mark.req("FR-02")
def test_both_bhavcopy_formats_parse_stock_futures_only() -> None:
    assert fo.parse_fo_bhavcopy(LEGACY.encode()) == (date(2024, 1, 3), {"RELIANCE", "INFY"})
    assert fo.parse_fo_bhavcopy(_zip(UDIFF)) == (date(2024, 7, 8), {"RELIANCE"})


def test_bad_bhavcopies_are_refused() -> None:
    with pytest.raises(fo.BhavcopyError, match="columns"):
        fo.parse_fo_bhavcopy(b"a,b\n1,2\n")
    two_days = UDIFF + "2024-07-09,2024-07-09,FO,NSE,STF,2,,INFY,,2024-07-25\n"
    with pytest.raises(fo.BhavcopyError, match="exactly one"):
        fo.parse_fo_bhavcopy(two_days.encode())
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.csv", "x")
        zf.writestr("b.csv", "y")
    with pytest.raises(fo.BhavcopyError, match="one CSV"):
        fo.parse_fo_bhavcopy(buf.getvalue())


@pytest.mark.req("FR-02")
def test_periods_split_on_exit_and_on_days_without_evidence() -> None:
    d = [date(2024, 1, i) for i in (1, 2, 3, 4, 5, 8)]
    daily = {
        d[0]: {"A", "B"},
        d[1]: {"A", "B"},
        d[2]: {"A"},  # B leaves
        # d[3]: no file
        d[4]: {"A", "B"},  # B back
        d[5]: {"A", "B"},
    }
    periods = [(p.symbol, p.from_date, p.to_date) for p in fo.build_periods(daily, d)]
    assert periods == [
        ("A", d[0], d[2]),
        ("A", d[4], d[5]),
        ("B", d[0], d[1]),
        ("B", d[4], d[5]),
    ]


def test_bhavcopy_urls_switch_format_on_8_july_2024() -> None:
    assert fo.bhavcopy_url(date(2024, 7, 5)).endswith("/2024/JUL/fo05JUL2024bhav.csv.zip")
    assert fo.bhavcopy_url(date(2024, 7, 8)).endswith(
        "BhavCopy_NSE_FO_0_0_0_20240708_F_0000.csv.zip"
    )


def test_download_keeps_files_and_reports_missing_days(tmp_path: Path) -> None:
    def handle(req: httpx.Request) -> httpx.Response:
        if "20240709" in str(req.url):
            return httpx.Response(404)
        return httpx.Response(200, content=_zip(UDIFF))

    client = httpx.Client(transport=httpx.MockTransport(handle))
    days = [date(2024, 7, 8), date(2024, 7, 9)]
    first = fo.download_bhavcopies(days, tmp_path, client=client, delay=0)
    assert first == fo.DownloadResult(1, [date(2024, 7, 9)])
    again = fo.download_bhavcopies(days, tmp_path, client=client, delay=0)
    assert again == fo.DownloadResult(0, [date(2024, 7, 9)])
    assert fo.load_bhavcopy_dir(tmp_path) == {date(2024, 7, 8): {"RELIANCE"}}


def test_download_is_paced_and_stops_on_refusal_keeping_progress(tmp_path: Path) -> None:
    days = [date(2024, 7, 8), date(2024, 7, 10), date(2024, 7, 11), date(2024, 7, 12)]
    (tmp_path / "fo_20240708.zip").write_bytes(_zip(UDIFF))  # already on disk: no request

    def handle(req: httpx.Request) -> httpx.Response:
        if "20240711" in str(req.url):
            return httpx.Response(403)
        return httpx.Response(200, content=_zip(UDIFF))

    sleeps: list[float] = []
    client = httpx.Client(transport=httpx.MockTransport(handle))
    res = fo.download_bhavcopies(days, tmp_path, client=client, delay=2.0, sleep=sleeps.append)
    assert res == fo.DownloadResult(1, [], "HTTP 403", date(2024, 7, 11))
    assert sleeps == [2.0]  # one pause, between the two requests made
    assert (tmp_path / "fo_20240710.zip").exists()
    assert not (tmp_path / "fo_20240712.zip").exists()


def test_download_stops_on_network_error(tmp_path: Path) -> None:
    def handle(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("reset", request=req)

    client = httpx.Client(transport=httpx.MockTransport(handle))
    res = fo.download_bhavcopies([date(2024, 7, 8)], tmp_path, client=client, delay=0)
    assert res.downloaded == 0
    assert res.stopped == "ConnectError: reset"
    assert res.stopped_on == date(2024, 7, 8)


# ---------------------------------------------------------------- corporate actions


@pytest.mark.parametrize(
    ("purpose", "expected"),
    [
        ("Bonus 1:1", [("BONUS", 1, 2)]),
        ("Bonus 3:2", [("BONUS", 2, 5)]),
        (
            "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share",
            [("SPLIT", 2, 10)],
        ),
        ("Stock Split From Rs.10/- to Rs.5/-", [("SPLIT", 5, 10)]),
        ("Interim Dividend - Rs 5 Per Share", []),
        ("Bonus 1:1 And Face Value Split From Rs 10 To Rs 5", [("BONUS", 1, 2), ("SPLIT", 5, 10)]),
    ],
)
def test_purpose_parsing(purpose: str, expected: list[tuple[str, int, int]]) -> None:
    assert parse_purpose(purpose) == [(k, Decimal(a), Decimal(b)) for k, a, b in expected]


def test_nse_csv_parsing_skips_non_equity_and_dividends() -> None:
    text = (
        '﻿"SYMBOL","COMPANY NAME","SERIES","PURPOSE","FACE VALUE","EX-DATE","RECORD DATE"\n'
        '"RELIANCE","Reliance","EQ","Bonus 1:1","10","28-Oct-2024","28-Oct-2024"\n'
        '"INFY","Infosys","EQ","Dividend - Rs 20","5","30-May-2024","31-May-2024"\n'
        '"XYZ","X","N1","Bonus 1:1","10","01-Jan-2024","-"\n'
        '"ABC","A","EQ","Bonus 1:1","10","-","-"\n'
    )
    actions = parse_nse_corporate_actions_csv(text)
    assert [(a.symbol, a.ex_date, a.action_type) for a in actions] == [
        ("RELIANCE", date(2024, 10, 28), "BONUS")
    ]


def test_adjustment_applies_only_actions_after_the_bar_and_after_kite_adjusted_it() -> None:
    bonus = (date(2024, 10, 28), Decimal(1), Decimal(2))
    split = (date(2025, 6, 2), Decimal(2), Decimal(10))
    acts = [bonus, split]
    # Live bar from 2024-10-01 (raw): both actions apply.
    f = adjustment_factor(acts, date(2024, 10, 1), date(2024, 10, 1))
    assert (f.price, f.volume) == (Decimal("0.1"), Decimal(10))
    # Kite bar for 2024-10-01 downloaded 2025-01-10: Kite already applied the bonus.
    f = adjustment_factor(acts, date(2024, 10, 1), date(2025, 1, 10))
    assert (f.price, f.volume) == (Decimal("0.2"), Decimal(5))
    # Downloaded after both: nothing left to do.
    f = adjustment_factor(acts, date(2024, 10, 1), date(2025, 7, 1))
    assert (f.price, f.volume) == (Decimal(1), Decimal(1))


def test_adjusted_as_of_uses_ist_dates() -> None:
    from datetime import UTC, datetime

    ts = datetime(2026, 12, 4, 3, 45, tzinfo=UTC)
    late = datetime(2026, 12, 4, 19, 0, tzinfo=UTC)  # 00:30 IST on 5 Dec
    assert adjusted_as_of("live", ts, late) == date(2026, 12, 4)
    assert adjusted_as_of("kite_hist", ts, late) == date(2026, 12, 5)
