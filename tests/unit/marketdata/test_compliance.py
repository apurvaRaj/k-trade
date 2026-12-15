"""Compliance parsers, effective dates, downloads and provenance (no database)."""

from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from algot.marketdata.compliance import fetch as cf
from algot.marketdata.compliance.parsers import (
    ComplianceParseError,
    file_date_from_name,
    parse_asm_json,
    parse_ban_list,
    parse_gsm_json,
    parse_price_bands,
    parse_reg_ind,
    parse_surveillance_intervals,
    reg_ind_file,
)
from algot.marketdata.compliance.store import (
    ComplianceEvidence,
    Dataset,
    EffectiveDateError,
    IngestResult,
    next_session,
    session_after,
)

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "compliance"
IST_OFFSET = timedelta(hours=5, minutes=30)


# ---------------------------------------------------------------- ban list


@pytest.mark.req("A-COMPLIANCE-EVIDENCE")
def test_ban_list_layouts() -> None:
    ban = parse_ban_list((FIX / "fo_ban" / "fo_secban_03032026.csv").read_bytes())
    assert ban.trade_date == date(2026, 3, 3)
    assert ban.symbols == ("BBB", "OLDCO")
    nil = parse_ban_list((FIX / "fo_ban" / "fo_secban_04032026.csv").read_bytes())
    assert (nil.trade_date, nil.symbols) == (date(2026, 3, 4), ())
    bom = "﻿Securities in Ban For Trade Date 05-mar-2026:\r\n1,ABC\r\n1,ABC\r\n,,\r\n"
    assert parse_ban_list(bom.encode()).symbols == ("ABC",)
    header_only = parse_ban_list(b"Securities in Ban For Trade Date 06-MAR-2026:\nNIL\n")
    assert header_only.symbols == ()


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"Some other file\n1,ABC\n",
        b"Securities in Ban For Trade Date 03-MAR-2026:\nABC DEF GHI\n",
        b"Securities in Ban For Trade Date 03-MAR-2026: ABC\n",
        b"\xff\xfe\x00",
    ],
)
def test_ban_list_unknown_layout_fails_closed(content: bytes) -> None:
    with pytest.raises(ComplianceParseError):
        parse_ban_list(content)


# ---------------------------------------------------------------- price bands


def test_price_band_list() -> None:
    rows = parse_price_bands((FIX / "price_bands" / "sec_list_02032026.csv").read_bytes())
    got = {(r.symbol, r.series): (r.kind, r.pct) for r in rows}
    assert got == {
        ("AAA", "EQ"): ("DYNAMIC", None),
        ("BBB", "EQ"): ("FIXED", Decimal(20)),
        ("BBB", "BE"): ("FIXED", Decimal(5)),
        ("CCC", "EQ"): ("FIXED", Decimal(40)),  # NSE has 40% bands: keep them
    }
    lower = b"symbol,series,band\nXYZ,EQ,no band\nPQR,EQ,2%\n\n,,\n"
    assert [(r.kind, r.pct) for r in parse_price_bands(lower)] == [
        ("DYNAMIC", None),
        ("FIXED", Decimal(2)),
    ]


@pytest.mark.parametrize(
    ("content", "match"),
    [
        (b"Symbol,Series,Security Name\nAAA,EQ,x\n", "lacks columns"),
        (b"Symbol,Series,Band\nAAA,EQ,ten\n", "unrecognised band"),
        (b"Symbol,Series,Band\nAAA,EQ,0\n", "out of range"),
        (b"Symbol,Series,Band\nAAA,EQ,5\nAAA,EQ,10\n", "duplicate"),
        (b"Symbol,Series,Band\n,EQ,5\n", "without symbol"),
        (b"Symbol,Series,Band\n", "no rows"),
    ],
)
def test_price_band_list_errors(content: bytes, match: str) -> None:
    with pytest.raises(ComplianceParseError, match=match):
        parse_price_bands(content)


# ---------------------------------------------------------------- ASM / GSM


def test_asm_and_gsm_reports() -> None:
    asm = parse_asm_json((FIX / "surveillance" / "asm.json").read_bytes())
    assert [(r.symbol, r.framework, r.stage) for r in asm] == [
        ("CCC", "ASM_LT", "Stage I"),
        ("AAA", "ASM_ST", "Stage I"),
    ]
    gsm = parse_gsm_json((FIX / "surveillance" / "gsm.json").read_bytes())
    assert [(r.symbol, r.framework, r.stage) for r in gsm] == [("DDD", "GSM", "0")]
    wrapped = parse_gsm_json(json.dumps({"data": [{"symbol": "x", "survDesc": "d"}]}).encode())
    assert [(r.symbol, r.stage) for r in wrapped] == [("X", "d")]
    empty = parse_asm_json(b'{"longterm": [], "shortterm": {"data": []}}')
    assert empty == []


@pytest.mark.parametrize(
    "content",
    [
        b"not json",
        b'{"longterm": {"data": []}}',
        b'{"longterm": {"data": "x"}, "shortterm": []}',
        b'{"longterm": [{"companyName": "no symbol"}], "shortterm": []}',
    ],
)
def test_asm_report_errors(content: bytes) -> None:
    with pytest.raises(ComplianceParseError):
        parse_asm_json(content)


def test_gsm_report_errors() -> None:
    with pytest.raises(ComplianceParseError):
        parse_gsm_json(b'{"rows": []}')


def test_surveillance_intervals() -> None:
    rows = parse_surveillance_intervals((FIX / "surveillance" / "history.csv").read_bytes())
    assert rows[0].symbol == "AAA"
    assert (rows[0].from_date, rows[0].to_date) == (date(2026, 3, 3), date(2026, 3, 4))
    assert rows[1].to_date is None
    assert rows[1].framework == "GSM"
    head = "symbol,framework,stage,from_date,to_date,source_ref\n"
    assert parse_surveillance_intervals((head + ",,,,,\n").encode()) == []
    for body, match in (
        ("A,XYZ,,2026-01-01,,r\n", "framework"),
        ("A,GSM,,01-01-2026,,r\n", "YYYY-MM-DD"),
        ("A,GSM,,2026-02-01,2026-01-01,r\n", "before"),
        ("A,GSM,,2026-01-01,,\n", "required"),
    ):
        with pytest.raises(ComplianceParseError, match=match):
            parse_surveillance_intervals((head + body).encode())
    with pytest.raises(ComplianceParseError, match="columns"):
        parse_surveillance_intervals(b"symbol,from,to\n")


def test_file_date_from_name() -> None:
    assert file_date_from_name("sec_list_02032026.csv") == date(2026, 3, 2)
    assert file_date_from_name("fo_secban_31122025.csv") == date(2025, 12, 31)
    assert file_date_from_name("asm.json") is None
    assert file_date_from_name("x_99999999.csv") is None


# ---------------------------------------------------------------- effective dates and reads


def test_effective_dates() -> None:
    sessions = [date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 5)]
    assert next_session(date(2026, 3, 3), sessions) == date(2026, 3, 5)  # holiday skipped
    with pytest.raises(EffectiveDateError):
        next_session(date(2026, 3, 5), sessions)
    opens = {d: datetime(d.year, d.month, d.day, 3, 45, tzinfo=UTC) for d in sessions}
    evening = datetime(2026, 3, 2, 14, 0, tzinfo=UTC)  # 19:30 IST: applies to the next open
    morning = datetime(2026, 3, 3, 3, 0, tzinfo=UTC)  # 08:30 IST: applies the same day
    assert session_after(evening, opens) == date(2026, 3, 3)
    assert session_after(morning, opens) == date(2026, 3, 3)
    with pytest.raises(EffectiveDateError):
        session_after(datetime(2026, 3, 6, tzinfo=UTC), opens)


def test_evidence_reads_none_without_coverage() -> None:
    d1, d2 = date(2026, 3, 2), date(2026, 3, 3)
    ev = ComplianceEvidence(
        covered={Dataset.FO_BAN: {d1}, Dataset.SURVEILLANCE: {d1}, Dataset.PRICE_BAND: {d1}},
        bans={d1: {"BBB"}},
        surveillance={d1: {"AAA"}},
        bands={(d1, "AAA"): ("DYNAMIC", None)},
    )
    assert ev.banned("BBB", d1) is True
    assert ev.banned("AAA", d1) is False
    assert ev.banned("AAA", d2) is None
    assert ev.under_surveillance("AAA", d1) is True
    assert ev.under_surveillance("AAA", d2) is None
    assert ev.band("AAA", d1) == ("DYNAMIC", None)
    assert ev.band("CCC", d1) is None  # covered list without the symbol: no evidence
    assert ev.band("AAA", d2) is None
    assert ev.gaps([d1, d2]) == {"FO_BAN": [d2], "SURVEILLANCE": [d2], "PRICE_BAND": [d2]}
    a = IngestResult([1], 1, [d1], [], 3)
    a.merge(IngestResult([2], 0, [], [d2], 0))
    assert (a.file_ids, a.new_files, a.dates, a.already, a.rows) == ([1, 2], 1, [d1], [d2], 3)


# ---------------------------------------------------------------- NSE archive surveillance list


@pytest.mark.req("A-COMPLIANCE-EVIDENCE")
def test_reg_ind_list_reads_gsm_asm_and_esm_and_skips_100() -> None:
    rows = parse_reg_ind((FIX / "surveillance" / "REG1_IND030326.csv").read_bytes())
    assert sorted((r.symbol, r.framework, r.stage) for r in rows) == [
        ("AAA", "ASM_LT", "1"),
        ("CCC", "ASM_ST", "2"),  # IRP and the F&O-exit column are not read
        ("DDD", "ESM", "1"),
        ("OLDCO", "GSM", "0"),  # 0 is not 100: listed (fail closed)
    ]
    other = b"SYMBOL,Graded Surveillance Measure,Long_Term_ASM,Short_Term_ASM,ESM\nX,100.0,Y,,\n"
    assert [(r.framework, r.stage) for r in parse_reg_ind(other)] == [("ASM_LT", "Y")]


@pytest.mark.req("A-COMPLIANCE-EVIDENCE")
def test_reg_ind_skips_blank_and_na_padding_rows() -> None:
    # Shape of NSE's REG_IND080224/090224.csv (29 long-name columns): after the real rows
    # come fully blank rows and rows whose only value is '#N/A' in "NSE Exclusive".
    rows = parse_reg_ind((FIX / "reg_ind_2024" / "REG_IND090224.csv").read_bytes())
    assert sorted((r.symbol, r.framework, r.stage) for r in rows) == [
        ("AAA", "ASM_LT", "1"),
        ("AAA", "ESM", "2"),
        ("CCC", "ASM_ST", "2"),
    ]
    crlf = (FIX / "reg_ind_2024" / "REG_IND090224.csv").read_bytes().replace(b"\n", b"\r\n")
    assert parse_reg_ind(crlf) == rows


@pytest.mark.req("A-COMPLIANCE-EVIDENCE")
def test_reg_ind_reads_short_ltasm_stasm_headers() -> None:
    # Shape of NSE's REG1_IND171224.csv (18 Dec 2024 session): LTASM and STASM headers.
    rows = parse_reg_ind((FIX / "reg_ind_2024" / "REG1_IND171224.csv").read_bytes())
    assert sorted((r.symbol, r.framework, r.stage) for r in rows) == [
        ("20MICRONS", "ESM", "1"),
        ("AAA", "ASM_LT", "2"),
        ("CCC", "ASM_ST", "1"),
        ("DDD", "GSM", "II"),
    ]
    # NSE's REG_IND171224.csv for the same date uses the long names ("Nse Exclusive").
    rows = parse_reg_ind((FIX / "reg_ind_2024" / "REG_IND171224.csv").read_bytes())
    assert sorted((r.symbol, r.framework, r.stage) for r in rows) == [
        ("20MICRONS", "ESM", "1"),
        ("AAA", "ASM_LT", "2"),
    ]


@pytest.mark.req("A-COMPLIANCE-EVIDENCE")
def test_reg_ind_symbol_row_with_na_stage_stays_listed() -> None:
    # A real symbol with '#N/A' in a framework column is not read as "not listed".
    content = b"Symbol,GSM,Long Term ASM,Short Term ASM,ESM\nX,100,#N/A,100,100\n"
    assert [(r.symbol, r.framework, r.stage) for r in parse_reg_ind(content)] == [
        ("X", "ASM_LT", "#N/A")
    ]


@pytest.mark.parametrize(
    ("content", "match"),
    [
        (b"Name,GSM,Long Term ASM,Short Term ASM,ESM\nX,1,1,1,1\n", "Symbol"),
        (b"Symbol,GSM,Long Term ASM,Short Term ASM,ESM\n#N/A,100,1,100,100\n", "'#N/A'"),
        (b"Symbol,GSM,Long Term ASM,Short Term ASM,ESM\n,,,II,\n", "without a symbol"),
        (b"Symbol,GSM,Long Term ASM,Short Term ASM,ESM\n,100,100,100,100\n", "without a symbol"),
        (b"Series,Symbol,GSM,Long Term ASM,Short Term ASM,ESM\nEQ,,,,,\n", "without a symbol"),
        (b"Symbol,GSM,Long Term ASM,Short Term ASM,ESM\n#N/A,#N/A,,,\n,,,,\n", "no rows"),
        (b"Symbol,GSM,LTASM,Long Term ASM,STASM,ESM\nX,1,1,1,1,1\n", "ASM_LT"),
        (b"Symbol,GSM,Long Term ASM,ESM\nX,1,1,1\n", "ASM_ST"),
        (b"Symbol,GSM,GSM Stage,Long Term ASM,Short Term ASM,ESM\nX,1,1,1,1,1\n", "GSM"),
        (b"Symbol,GSM,Long Term ASM,Short Term ASM,ESM\n", "no rows"),
        (b"Symbol,GSM,Long Term ASM,Short Term ASM,ESM\n,1,1,1,1\n", "without a symbol"),
        (b"\xff\xfe", "UTF-8"),
    ],
)
def test_reg_ind_unknown_layout_fails_closed(content: bytes, match: str) -> None:
    with pytest.raises(ComplianceParseError, match=match):
        parse_reg_ind(content)


def test_reg_ind_file_names() -> None:
    assert reg_ind_file("REG1_IND111226.csv") == (date(2026, 12, 11), True)
    assert reg_ind_file("REG_IND030624.csv") == (date(2024, 6, 3), False)
    assert reg_ind_file("reg1_ind111226.CSV") == (date(2026, 12, 11), True)
    assert reg_ind_file("REG1_IND311326.csv") is None  # month 13
    assert reg_ind_file("sec_list_11122026.csv") is None
    assert cf.reg_ind_urls(date(2026, 12, 11)) == (
        "https://nsearchives.nseindia.com/content/cm/REG1_IND111226.csv",
        "https://nsearchives.nseindia.com/content/cm/REG_IND111226.csv",
    )


def test_download_reg_ind_falls_back_to_reg_ind_and_prefers_reg1(tmp_path: Path) -> None:
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        seen.append(url.rsplit("/", 1)[-1])
        if "REG1_IND030624" in url or "070624" in url:
            return httpx.Response(404)
        return httpx.Response(200, content=b"Symbol,GSM\n")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    days = [date(2024, 6, 3), date(2026, 12, 11), date(2024, 6, 7)]
    res = cf.download_reg_ind(days, tmp_path, _clock, client=client)
    assert [p.name for p in res.saved] == ["REG_IND030624.csv", "REG1_IND111226.csv"]
    assert res.missing == [date(2024, 6, 7)]
    assert seen == [
        "REG1_IND030624.csv",
        "REG_IND030624.csv",
        "REG1_IND111226.csv",
        "REG1_IND070624.csv",
        "REG_IND070624.csv",
    ]
    again = cf.download_reg_ind(days[:2], tmp_path, _clock, client=client)
    assert again.present == res.saved
    assert len(seen) == 5  # files on disk are not fetched again
    (tmp_path / "REG_IND111226.csv").write_bytes(b"older name")
    (tmp_path / "notes.csv").write_bytes(b"x")
    assert [p.name for p in cf.reg_ind_files(tmp_path)] == [
        "REG_IND030624.csv",
        "REG1_IND111226.csv",  # REG1_IND wins over REG_IND for the same date
    ]
    (tmp_path / "REG1_IND111226.csv").unlink()
    assert cf.reg_ind_files(tmp_path)[-1].name == "REG_IND111226.csv"
    bad = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(403)))
    with pytest.raises(httpx.HTTPStatusError):
        cf.download_reg_ind([date(2026, 12, 10)], tmp_path, _clock, client=bad)


# ---------------------------------------------------------------- downloads and provenance


def _clock() -> datetime:
    return datetime(2026, 3, 2, 13, 0, tzinfo=UTC)


def test_download_daily_saves_files_with_provenance(tmp_path: Path) -> None:
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        if "03032026" in str(req.url):
            return httpx.Response(404)
        return httpx.Response(
            200, content=b"Symbol,Series,Band\nAAA,EQ,5\n", headers={"Last-Modified": "x"}
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    days = [date(2026, 3, 2), date(2026, 3, 3)]
    res = cf.download_daily(cf.band_url, days, tmp_path, _clock, client=client)
    assert [p.name for p in res.saved] == ["sec_list_02032026.csv"]
    assert res.missing == [date(2026, 3, 3)]
    assert seen[0] == "https://nsearchives.nseindia.com/content/equities/sec_list_02032026.csv"
    again = cf.download_daily(cf.band_url, days[:1], tmp_path, _clock, client=client)
    assert again.present == res.saved
    assert len(seen) == 2  # an existing file is not fetched again
    src = cf.source_from_path(res.saved[0], Dataset.PRICE_BAND, "nse_sec_list")
    assert src.basis == "download"
    assert src.fetched_at == _clock()
    assert src.uri.endswith("sec_list_02032026.csv")
    assert src.file_date == date(2026, 3, 2)
    assert src.notes["last_modified"] == "x"
    assert len(src.sha256) == 64
    assert cf.data_files(tmp_path, (".csv",)) == res.saved
    assert cf.data_files(tmp_path / "missing", (".csv",)) == []
    assert cf.ban_url(date(2026, 3, 3)).endswith("/archives/fo/sec_ban/fo_secban_03032026.csv")


def test_download_daily_raises_on_server_error(tmp_path: Path) -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    with pytest.raises(httpx.HTTPStatusError):
        cf.download_daily(cf.ban_url, [date(2026, 3, 2)], tmp_path, _clock, client=client)


def test_fetch_surveillance(tmp_path: Path) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/reportASM":
            assert req.headers["Referer"].endswith("/reports/asm")
            return httpx.Response(200, content=(FIX / "surveillance" / "asm.json").read_bytes())
        if req.url.path == "/api/reportGSM":
            return httpx.Response(200, content=(FIX / "surveillance" / "gsm.json").read_bytes())
        return httpx.Response(200, content=b"<html></html>")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    asm, gsm = cf.fetch_surveillance(tmp_path, _clock, client=client)
    assert asm.name == "asm_20260302T130000Z.json"
    assert gsm.name.startswith("gsm_")
    assert parse_asm_json(asm.read_bytes())
    meta = json.loads(cf.sidecar(asm).read_text())
    assert meta["url"] == cf.ASM_API
    assert cf.data_files(tmp_path, (".json",)) == [asm, gsm]  # sidecars are not data files


def test_source_basis_declared_and_mtime(tmp_path: Path) -> None:
    path = tmp_path / "fo_secban_03032026.csv"
    path.write_bytes(b"Securities in Ban For Trade Date 03-MAR-2026:\n")
    stamp = datetime(2026, 3, 2, 18, 0, tzinfo=UTC)
    os.utime(path, (stamp.timestamp(), stamp.timestamp()))
    by_mtime = cf.source_from_path(path, Dataset.FO_BAN, "nse_fo_secban")
    assert (by_mtime.basis, by_mtime.fetched_at, by_mtime.uri) == ("file_mtime", stamp, path.name)
    declared = datetime(2026, 3, 2, 19, 0, tzinfo=UTC)
    by_hand = cf.source_from_path(path, Dataset.FO_BAN, "x", fetched_at=declared, notes={"a": 1})
    assert (by_hand.basis, by_hand.fetched_at) == ("declared", declared)
    assert by_hand.notes == {"file_name": path.name, "a": 1}
