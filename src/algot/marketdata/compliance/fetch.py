"""Download NSE compliance files and turn local files into ``SourceFile`` records.

NSE often refuses cloud addresses, so downloads are meant to run on Raj's machine or the VPS;
the loaders also accept files fetched any other way. Each download writes a sidecar
``<name>.provenance.json`` with the URL, fetch time and HTTP Last-Modified, so a later load of
the same file records where and when it came from. A file without a sidecar is recorded with
its modification time (basis ``file_mtime``) unless the caller declares the fetch time.
No credentials are involved: these are public NSE files.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx

from algot.marketdata.compliance.parsers import file_date_from_name, reg_ind_file
from algot.marketdata.compliance.store import Dataset, SourceFile

ARCHIVE_ROOT = "https://nsearchives.nseindia.com"
NSE_ROOT = "https://www.nseindia.com"
ASM_API = f"{NSE_ROOT}/api/reportASM"
GSM_API = f"{NSE_ROOT}/api/reportGSM"
SIDECAR = ".provenance.json"
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"}

Now = Callable[[], datetime]


def ban_url(d: date) -> str:
    return f"{ARCHIVE_ROOT}/archives/fo/sec_ban/fo_secban_{d:%d%m%Y}.csv"


def band_url(d: date) -> str:
    return f"{ARCHIVE_ROOT}/content/equities/sec_list_{d:%d%m%Y}.csv"


def reg_ind_urls(d: date) -> tuple[str, str]:
    """NSE archive surveillance list for file date ``d``: REG1_IND first, then REG_IND.

    REG1_IND is what NSE publishes now (about 20:05 IST); older dates only have REG_IND.
    """
    base = f"{ARCHIVE_ROOT}/content/cm"
    return f"{base}/REG1_IND{d:%d%m%y}.csv", f"{base}/REG_IND{d:%d%m%y}.csv"


def _client() -> httpx.Client:
    return httpx.Client(timeout=30, headers=HEADERS, follow_redirects=True)


def _save(target: Path, resp: httpx.Response, url: str, fetched_at: datetime) -> None:
    target.write_bytes(resp.content)
    meta = {
        "url": url,
        "fetched_at": fetched_at.isoformat(),
        "status": resp.status_code,
        "last_modified": resp.headers.get("last-modified"),
    }
    sidecar(target).write_text(json.dumps(meta, indent=1), encoding="utf-8")


def sidecar(path: Path) -> Path:
    return path.with_name(path.name + SIDECAR)


@dataclass
class DownloadResult:
    saved: list[Path] = field(default_factory=list)
    present: list[Path] = field(default_factory=list)
    missing: list[date] = field(default_factory=list)  # NSE had no file (404)


def download_daily(
    url_for: Callable[[date], str],
    days: Iterable[date],
    dest: Path,
    now: Now,
    *,
    client: httpx.Client | None = None,
) -> DownloadResult:
    """Fetch one archive file per day into ``dest``, skipping files already there."""
    dest.mkdir(parents=True, exist_ok=True)
    out = DownloadResult()
    http = client or _client()
    try:
        for d in days:
            url = url_for(d)
            target = dest / url.rsplit("/", 1)[-1]
            if target.exists():
                out.present.append(target)
                continue
            resp = http.get(url)
            if resp.status_code == 404:
                out.missing.append(d)
                continue
            resp.raise_for_status()
            _save(target, resp, url, now())
            out.saved.append(target)
    finally:
        if client is None:
            http.close()
    return out


def download_reg_ind(
    days: Iterable[date],
    dest: Path,
    now: Now,
    *,
    client: httpx.Client | None = None,
) -> DownloadResult:
    """Fetch one archive surveillance list per day, trying REG1_IND and then REG_IND."""
    dest.mkdir(parents=True, exist_ok=True)
    out = DownloadResult()
    http = client or _client()
    try:
        for d in days:
            urls = reg_ind_urls(d)
            targets = [dest / u.rsplit("/", 1)[-1] for u in urls]
            have = [t for t in targets if t.exists()]
            if have:
                out.present.append(have[0])
                continue
            for url, target in zip(urls, targets, strict=True):
                resp = http.get(url)
                if resp.status_code == 404:
                    continue
                resp.raise_for_status()
                _save(target, resp, url, now())
                out.saved.append(target)
                break
            else:
                out.missing.append(d)
    finally:
        if client is None:
            http.close()
    return out


def reg_ind_files(directory: Path) -> list[Path]:
    """Archive surveillance lists in ``directory``, one per file date (REG1_IND preferred)."""
    best: dict[date, tuple[bool, Path]] = {}
    for p in data_files(directory, (".csv",)):
        info = reg_ind_file(p.name)
        if info is None:
            continue
        d, is_reg1 = info
        if d not in best or (is_reg1 and not best[d][0]):
            best[d] = (is_reg1, p)
    return [best[d][1] for d in sorted(best)]


def fetch_surveillance(
    dest: Path, now: Now, *, client: httpx.Client | None = None
) -> tuple[Path, Path]:
    """Fetch the current ASM and GSM lists (NSE's API needs its cookies from the home page)."""
    dest.mkdir(parents=True, exist_ok=True)
    http = client or _client()
    paths: list[Path] = []
    try:
        http.get(NSE_ROOT).raise_for_status()
        stamp = now()
        for name, url, page in (
            ("asm", ASM_API, f"{NSE_ROOT}/reports/asm"),
            ("gsm", GSM_API, f"{NSE_ROOT}/reports/gsm"),
        ):
            resp = http.get(url, headers={"Referer": page})
            resp.raise_for_status()
            target = dest / f"{name}_{stamp.astimezone(UTC):%Y%m%dT%H%M%SZ}.json"
            _save(target, resp, url, now())
            paths.append(target)
    finally:
        if client is None:
            http.close()
    return paths[0], paths[1]


def source_from_path(
    path: Path,
    dataset: Dataset,
    source: str,
    *,
    fetched_at: datetime | None = None,
    notes: dict[str, Any] | None = None,
) -> SourceFile:
    """A local file as a ``SourceFile``: declared time, else its sidecar, else its mtime."""
    content = path.read_bytes()
    meta: dict[str, Any] = {}
    side = sidecar(path)
    if side.exists():
        meta = json.loads(side.read_text(encoding="utf-8"))
    if fetched_at is not None:
        at, basis = fetched_at, "declared"
    elif meta.get("fetched_at"):
        at, basis = datetime.fromisoformat(meta["fetched_at"]), "download"
    else:
        at, basis = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC), "file_mtime"
    extra = {"file_name": path.name, **(notes or {})}
    if meta.get("last_modified"):
        extra["last_modified"] = meta["last_modified"]
    return SourceFile(
        dataset=dataset,
        source=source,
        uri=str(meta.get("url") or path.name),
        content=content,
        fetched_at=at,
        basis=basis,
        file_date=file_date_from_name(path.name),
        notes=extra,
    )


def data_files(directory: Path, suffixes: tuple[str, ...]) -> list[Path]:
    """Data files in ``directory`` (sidecars excluded), sorted by name."""
    if not directory.is_dir():
        return []
    return sorted(
        p
        for p in directory.iterdir()
        if p.is_file() and p.suffix.lower() in suffixes and not p.name.endswith(SIDECAR)
    )


__all__ = [
    "ASM_API",
    "GSM_API",
    "SIDECAR",
    "DownloadResult",
    "ban_url",
    "band_url",
    "data_files",
    "download_daily",
    "download_reg_ind",
    "fetch_surveillance",
    "reg_ind_files",
    "reg_ind_urls",
    "sidecar",
    "source_from_path",
]
