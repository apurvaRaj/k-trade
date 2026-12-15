# Compliance evidence for the backtest gate (M3)

Three loaders put NSE's F&O ban lists, ASM/GSM surveillance lists and price bands into
PostgreSQL with full provenance, and the backtester reads them. Missing evidence fails
closed: an instrument-day without it is not eligible, and the gate stays PENDING while any
session lacks it. Decision record: [ADR-0019](adr/0019-compliance-evidence-fails-closed.md).
No Kite keys are involved; these are public NSE files.

## What is stored

| Table | Holds |
|---|---|
| `compliance_files` | One row per ingested file: dataset, source, URL or file name, file date, fetch time and its basis (`download`, `declared`, `file_mtime`), SHA-256, size, rows, loader version. Immutable (trigger). Unique per dataset and checksum, so reloading is a no-op. |
| `compliance_coverage` | (dataset, part, trade date) -> file. A complete list exists for that date. Surveillance needs parts ASM and GSM; the others have one part, ALL. |
| `fo_ban_entries` | Banned symbols per trade date |
| `surveillance_entries` | Symbol, framework (ASM_LT, ASM_ST, ASM_IBC, GSM, ESM, OTHER) and stage per trade date |
| `price_bands` | Symbol, series, FIXED percent or DYNAMIC ("No Band") per trade date |

Symbols are stored as the company's latest NSE symbol (through `symbol_changes`, as F&O
membership does, ADR-0017); the printed symbol is kept in `raw_symbol`. Every load also
writes a `compliance_loaded` event.

## How the backtest uses it

| Filter (spec 3.1) | Evidence | No evidence (default) |
|---|---|---|
| F&O ban | Covered ban list: listed = excluded, not listed = eligible | excluded, `compliance_missing_ban` |
| Surveillance | Covered ASM and GSM lists: listed in any framework = excluded | excluded, `compliance_missing_surveillance` |
| Price band | Today's band row (EQ series) for the symbol | excluded, `compliance_missing_band` |
| Circuit (previous close locked) | Recorded lock in `market_halts`, else the previous session's band: DYNAMIC cannot lock at a fixed band; FIXED locks if the previous close is within half a tick of the limit | excluded, `compliance_missing_prev_band` |

- Gate criterion **A0** is PASS only when every session from the first walk-forward window
  to the end of the pre-holdout period has all three datasets; otherwise PENDING with the
  count and first missing date per dataset.
- `algot backtest holdout` refuses to start (and does not spend the holdout) if any holdout
  session lacks evidence.
- `algot backtest run --exploratory` keeps uncovered instrument-days with estimated labels,
  for diagnostics only. `research` and `holdout` have no such option; `run` output always
  says `gate_eligible: false`.
- The dataset hash includes the checksums of the compliance files covering the run.

## Sources and effective dates

| Dataset | Source | Applies to |
|---|---|---|
| F&O ban | `https://nsearchives.nseindia.com/archives/fo/sec_ban/fo_secban_DDMMYYYY.csv`; header `Securities in Ban For Trade Date DD-MON-YYYY:` then `n,SYMBOL` rows | the trade date in the header |
| Price bands | `https://nsearchives.nseindia.com/content/equities/sec_list_DDMMYYYY.csv` (NSE "CM - Price Band complete list"); `Symbol,Series,Security Name,Band,Remarks`, Band a percent or `No Band` | the session after the file date |
| ASM / GSM (archive, used by `deploy/preopen.sh`) | `https://nsearchives.nseindia.com/content/cm/REG1_IND<DDMMYY>.csv`, or `REG_IND<DDMMYY>.csv` for older dates (REG1_IND is 404 for 2024; REG_IND answered for 03-Jun-2024, 02-Jan-2025 and 10-Feb-2026). One row per symbol: `Symbol, GSM, Long Term ASM, Short Term ASM, IRP, ESM` and a column for derivative contracts leaving F&O. `100` or blank = not in that framework; any other value is the stage and lists the symbol. Only GSM, both ASM columns and ESM are read. Published about 20:05 IST; REG1_IND wins when both names exist for a date | the session after the file date |
| ASM / GSM (current, API) | `https://www.nseindia.com/api/reportASM` and `/api/reportGSM` (need the site's cookies; the downloader visits the home page first) | the first session that opens after the fetch |
| ASM / GSM (history) | Our CSV: `symbol,framework,stage,from_date,to_date,source_ref` (dates `YYYY-MM-DD`, empty `to_date` = still in force), rebuilt from NSE circulars or a vendor | every session in the window given with `--covers-from` / `--covers-to` |

Layouts were taken from public descriptions and third-party code on 11 Dec 2026. The cloud
sessions cannot reach NSE; from Raj's machine on 11 Dec, `www.nseindia.com` redirected to
`www.nseindia.in` and the archive host did not open in the browser pane. Confirm the URLs and
layouts on the first real run (checklist below). The parsers reject any layout they do not
recognise rather than read it as an empty list.

## Commands

Run on Raj's machine or the VPS (NSE usually refuses cloud addresses). Files land in
`<market_data.data_dir>/compliance/<kind>/` with a `.provenance.json` sidecar (URL, fetch time,
Last-Modified).

```
algot data compliance-ban          --env paper --download-from 2024-01-01 --download-to 2026-12-10
algot data compliance-bands        --env paper --download-from 2024-01-01 --download-to 2026-12-10
algot data compliance-surveillance --env paper --archive --download-from 2024-01-01 --download-to 2026-12-10
algot data compliance-surveillance --env paper --download                  # today's lists (API; 403 on the VPS)
algot data compliance-surveillance --env paper --snapshot asm.json gsm.json --fetched-at 2026-12-11T08:30:00+05:30
algot data compliance-surveillance --env paper --intervals asm_gsm_history.csv --covers-from 2024-01-01 --covers-to 2026-12-10
algot data compliance-coverage     --env paper --from 2024-01-01 --to 2026-12-10
```

`--dir` loads files fetched another way (with `--archive`, default
`<data_dir>/compliance/reg_ind/`); `--fetched-at` declares the fetch time when there is
no sidecar (otherwise the file's modification time is recorded, basis `file_mtime`).
`--replace` supersedes a different file already covering a date. Each command prints a
summary and the per-file errors, and exits 1 if any file failed. `compliance-coverage`
writes a Markdown report and exits 1 while any session is missing.

Suggested routine once live data collection starts: fetch ASM/GSM every trading morning
between 08:00 and 09:00 IST, and the ban list and band list every evening after 18:30 IST.

## First real-data checklist

1. Download one ban file and one band file for a known date; check the header and columns
   match the table above, and that the ban header's trade date is the expected session.
2. Check one band change against NSE's band-change notice for the next session (confirms
   "list dated D applies to D+1").
3. Fetch ASM and GSM once; check the JSON keys (`longterm`, `shortterm`, `symbol`,
   `asmSurvIndicator`, `gsmStage`).
4. Run `compliance-coverage` over the research period and attach the report to the
   research run.

## Points for Raj to confirm (spec ambiguities)

1. **Fail closed replaces "estimated" in spec 3.1** for ban, circuit and surveillance, as you
   instructed on 11 Dec. The spec text still says "else estimated"; ADR-0019 records the
   change. Spread and MIS stay always-estimated.
2. **ASM/GSM history.** *Update 13 Dec 2026:* NSE's archive host serves daily lists
   (`REG1_IND` / `REG_IND`, see the sources table), apparently back to at least June 2024, so
   `--archive --download-from ...` can fill the history. Check a few dates before trusting the
   whole span (point 11). The original note follows. NSE publishes the current lists and
   circulars only. Until a history is loaded, no historical session is covered, so the gate stays
   PENDING for any backtest period. Options: (a) rebuild from NSE surveillance circulars into
   the interval CSV (laborious; whoever declares the window vouches it is complete),
   (b) buy the history from a data vendor, (c) start daily snapshots now and gate only on
   periods they cover (months of waiting). F&O stocks are not exempt from ASM (NSE ASM FAQ,
   August 2026), so the filter cannot be dropped for the F&O universe. Your call.
3. **Which lists count as "under surveillance".** Any row in any framework excludes: long-
   and short-term ASM (all stages), ASM IBC, GSM (including stage 0) and ESM. Confirm, or
   name the stages to ignore.
4. **Band list timing.** A list dated D is applied to the next session, based on a
   third-party cross-check against NSE's band-change notice. To be confirmed (checklist 2).
5. **"No Band" stocks** (almost every F&O stock) have a dynamic range that flexes. They are
   treated as unable to lock at a fixed band (circuit verified "not locked"), and the
   SimBroker's band-lock test uses the initial +-10% of the previous close. Flexing is not
   modelled.
6. **Fixed-band lock test** compares the previous close with the limit implied by the close
   before it (adjusted prices). NSE computes bands from its base price, which can differ
   around corporate actions. A recorded `market_halts` lock always wins.
7. **Only EQ-series bands count.** A stock trading only in another series that day (e.g. BE,
   trade-for-trade) has no EQ row and is excluded.
8. **A0 covers the whole pre-holdout span** (training windows too), not only out-of-sample
   sessions, because parameter selection also reads those days. Stricter than needed if you
   only care about counted trades.
9. **Snapshot timing.** An ASM/GSM list fetched after the close applies from the next open,
   so a stock removed with effect from that open may still be excluded that day. This errs
   towards excluding; a morning fetch avoids it.
10. **Ban header vs file name.** The header's trade date decides; the file-name date is kept
    for reference only.
11. **Archive surveillance list (REG1_IND / REG_IND), added 13 Dec 2026** for Monday's paper
    run because `www.nseindia.com` answers the VPS with HTTP 403. Please confirm:
    a. `100` means "not in this framework". GSM `0` appears for 67 rows on 11 Dec and is
       treated as listed (GSM stage 0, fail closed). With this reading a server dry run
       gave 179 eligible members for 14 Dec (excluded: price 33, F&O ban 5, surveillance 1).
    b. IRP (insolvency resolution) and the "to be moved out of F&O" column are not read.
       IRP would map to ASM_IBC under point 3; it was left out because its coding is not yet
       checked. The F&O-exit column is not a surveillance framework.
    c. REG_IND and REG1_IND have the same layout and meaning; the parser fails closed on
       any other header, so a mismatch shows up as a load error, not as an empty list.
       Added 15 Dec 2026 from real 2024 files: the short headers `LTASM` and `STASM`
       (REG1_IND171224.csv, 18 Dec 2024 session) are read as Long and Short Term ASM; filler
       rows after the real ones (REG_IND080224/090224.csv end with fully blank rows and rows
       whose only value is `#N/A`) are skipped. A row is skipped only when its Symbol is blank
       or `#N/A` and every cell is blank or a spreadsheet error; any other data without a
       symbol still fails the file. A real symbol with `#N/A` in a framework column counts as
       listed (fail closed).
    d. A list dated D applies to the next session, like the band list.
