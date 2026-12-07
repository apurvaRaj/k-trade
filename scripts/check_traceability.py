"""CI check for docs/architecture/traceability.md (addendum section 7).

Rules:
1. Every row has an Id, a Gate (one or more of M0..M8) and a Status
   (planned, tested, ci, manual).
2. A row whose earliest gate is at or before the current milestone must not be "planned".
3. A row with Status "tested" must be referenced by at least one test via
   ``@pytest.mark.req("<Id>")``.
4. Every id referenced by a test must exist in the matrix (catches typos).
5. Every FR-xx and NFR-xx id from the SRS appears in the matrix.

Usage: python scripts/check_traceability.py [--matrix PATH] [--tests DIR]
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATUSES = {"planned", "tested", "ci", "manual"}
SRS_IDS = [f"FR-{i:02d}" for i in range(1, 19)] + [f"NFR-{i:02d}" for i in range(1, 14)]
_MILESTONE = re.compile(r"\bM([0-8])\b")
_CURRENT = re.compile(r"^Current milestone:\s*\**\s*M([0-8])", re.M)
_REQ_MARK = re.compile(r"mark\.req\(([^)]*)\)")
_QUOTED = re.compile(r"[\"']([A-Z][A-Z0-9-]+)[\"']")


@dataclass(frozen=True)
class Row:
    id: str
    gates: tuple[int, ...]
    status: str
    line: int


def parse_matrix(text: str) -> tuple[int, list[Row], list[str]]:
    errors: list[str] = []
    current = _CURRENT.search(text)
    if current is None:
        return -1, [], ["matrix has no 'Current milestone: Mx' line"]
    rows: list[Row] = []
    header: list[str] | None = None
    for n, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line.startswith("|"):
            header = None if not line else header
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if header is None:
            header = [c.lower() for c in cells]
            continue
        if set(line) <= {"|", "-", ":", " "}:
            continue
        if "id" not in header or "gate" not in header or "status" not in header:
            continue
        rec = dict(zip(header, cells, strict=False))
        row_id = rec["id"].strip("`")
        gates = tuple(int(m) for m in _MILESTONE.findall(rec["gate"]))
        status = rec["status"].lower()
        if not row_id:
            errors.append(f"line {n}: row without an id")
            continue
        if not gates:
            errors.append(f"line {n}: {row_id} has no gate (M0..M8)")
        if status not in STATUSES:
            errors.append(f"line {n}: {row_id} status {status!r} not in {sorted(STATUSES)}")
        rows.append(Row(row_id, gates, status, n))
    return int(current.group(1)), rows, errors


def test_references(tests_dir: Path) -> dict[str, list[str]]:
    refs: dict[str, list[str]] = {}
    for path in sorted(tests_dir.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        for mark in _REQ_MARK.finditer(source):
            for req_id in _QUOTED.findall(mark.group(1)):
                refs.setdefault(req_id, []).append(str(path.relative_to(tests_dir.parent)))
    return refs


def check(matrix: Path, tests_dir: Path) -> list[str]:
    current, rows, errors = parse_matrix(matrix.read_text(encoding="utf-8"))
    if current < 0:
        return errors
    refs = test_references(tests_dir)
    ids = [r.id for r in rows]
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        errors.append(f"duplicate id {dup}")
    for row in rows:
        if row.gates and min(row.gates) <= current and row.status == "planned":
            errors.append(
                f"line {row.line}: {row.id} is gated at M{min(row.gates)} (current M{current})"
                " but still 'planned'"
            )
        if row.status == "tested" and row.id not in refs:
            errors.append(f"line {row.line}: {row.id} is 'tested' but no test has req({row.id!r})")
    for req_id, where in sorted(refs.items()):
        if req_id not in ids:
            errors.append(f"tests reference unknown requirement {req_id}: {', '.join(where)}")
    for srs_id in SRS_IDS:
        if srs_id not in ids:
            errors.append(f"SRS requirement {srs_id} missing from the matrix")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--matrix", type=Path, default=ROOT / "docs" / "architecture" / "traceability.md"
    )
    parser.add_argument("--tests", type=Path, default=ROOT / "tests")
    args = parser.parse_args(argv)
    errors = check(args.matrix, args.tests)
    for error in errors:
        print(f"traceability: {error}", file=sys.stderr)
    if not errors:
        print("traceability: OK")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
