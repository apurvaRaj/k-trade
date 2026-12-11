# ADR-019: Compliance evidence with provenance; missing evidence fails closed

- Status: Accepted for review (11 Dec 2026, M3)
- Source: Raj's instructions of 11 Dec 2026 (missing or incomplete compliance data must fail
  closed; record provenance and timestamps; no trade counts toward the gate without data for
  all three loaders); M0 spec section 3.1; addendum v2.1.1 filter evidence matrix

## Context

Spec section 3.1 labels the F&O ban, circuit and surveillance filters "verified" when NSE
history exists and "estimated" otherwise, and the gate counts only verified-label trades. M3
had no loaders, so every instrument-day was estimated: it was simulated and could fill a
position slot, but its trades never counted.

Raj tightened this on 11 Dec 2026: missing or incomplete compliance data must mean "no
eligible trade", provenance and fetch times must be recorded, and nothing may count toward
the gate unless all three datasets cover the relevant dates.

Sources differ in how much history exists:

- F&O ban: a daily archive file per trade date (`fo_secban_DDMMYYYY.csv`).
- Price bands: NSE's daily "complete list of price bands" (`sec_list_DDMMYYYY.csv`), which a
  third-party check found back to at least January 2020.
- ASM/GSM: NSE publishes only the current lists (`/api/reportASM`, `/api/reportGSM`) and
  circulars announcing changes. There is no public daily archive.

## Decision

1. **Provenance first.** Every ingested file gets an immutable `compliance_files` row:
   dataset, source, URL or file name, file date, fetch time and how it is known (`download`
   from the sidecar the downloader writes, `declared` by the operator, or `file_mtime`),
   SHA-256, size, row count, loader version. The same content is never ingested twice.
2. **Coverage is explicit.** `compliance_coverage` says which trade dates a file is a
   complete list for (surveillance has two parts, ASM and GSM; both are needed). A symbol's
   absence from a list means "not listed" only on a covered date. Dates are never filled
   from neighbouring files. A different file for a covered date is refused unless the
   operator passes `--replace`; the superseded file stays in `compliance_files`.
3. **Parsers fail closed.** An unrecognised layout raises instead of returning an empty list.
4. **Universe fails closed.** With the default policy, an instrument-day with no ban,
   surveillance or band evidence, or with no band evidence for the previous session (needed
   to tell whether the previous close was locked), is excluded and counted under
   `compliance_missing_*`. This replaces "estimated" for those three filters. Spread and MIS
   eligibility stay always-estimated, as section 3.1 says. The benchmark (Nifty 500)
   universe fails closed on surveillance and bands too (ban does not apply to it).
5. **Gate criterion A0.** The gate is PENDING unless every session from the first
   walk-forward window to the end of the pre-holdout period has all three datasets.
   Criteria A1 to A10 are unchanged.
6. **Holdout guard.** `algot backtest holdout` refuses to start, and so does not spend the
   holdout, if any holdout session lacks evidence.
7. **Exploratory escape hatch.** `algot backtest run --exploratory` keeps uncovered
   instrument-days with estimated labels for diagnostics. It is not available to `research`
   or `holdout`, and `run` output is always marked `gate_eligible: false`.
8. **Run reproducibility.** The dataset hash includes the checksums of the compliance files
   that cover the run's dates.

## Consequences

- With no compliance data loaded, research runs produce no trades and the gate stays
  PENDING. That is intended.
- ASM/GSM history before the first daily snapshot has to be rebuilt from NSE circulars or
  bought, then loaded with `compliance-surveillance --intervals` and an explicit covered
  window. Whoever declares that window vouches that the file is complete for it.
- The synthetic golden VWAP trade list changed (two estimated trades on the instrument with
  partial evidence are gone); the exploratory policy reproduces the M3 hashes exactly.
