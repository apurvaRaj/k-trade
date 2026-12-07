"""The traceability CI check itself, and the real matrix passing it."""

from __future__ import annotations

from pathlib import Path

from scripts.check_traceability import ROOT, SRS_IDS, check, main

# Built by concatenation so the checker does not read these samples as real references.
MARK = "@pytest.mark." + "req"
HEADER = "Current milestone: M1\n\n| Id | Requirement | Gate | Status |\n|---|---|---|---|\n"
ALL_SRS = "".join(f"| {i} | x | M4 | planned |\n" for i in SRS_IDS)


def _setup(tmp_path: Path, rows: str, test_src: str = "") -> tuple[Path, Path]:
    matrix = tmp_path / "docs" / "traceability.md"
    matrix.parent.mkdir()
    matrix.write_text(HEADER + ALL_SRS + rows)
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_x.py").write_text(test_src)
    return matrix, tests


def test_real_matrix_passes() -> None:
    assert check(ROOT / "docs" / "architecture" / "traceability.md", ROOT / "tests") == []
    assert main([]) == 0


def test_tested_row_needs_a_test(tmp_path: Path) -> None:
    matrix, tests = _setup(tmp_path, "| A-ONE | x | M1 | tested |\n")
    assert any("no test has req('A-ONE')" in e for e in check(matrix, tests))
    (tests / "test_x.py").write_text(MARK + '("A-ONE")\ndef test(): ...\n')
    assert check(matrix, tests) == []


def test_due_row_cannot_stay_planned(tmp_path: Path) -> None:
    matrix, tests = _setup(tmp_path, "| A-ONE | x | M1, M4 | planned |\n")
    assert any("gated at M1" in e for e in check(matrix, tests))


def test_unknown_reference_duplicate_and_bad_rows(tmp_path: Path) -> None:
    matrix, tests = _setup(
        tmp_path,
        "| A-ONE | x | M5 | planned |\n"
        "| A-ONE | x | M5 | planned |\n"
        "| A-TWO | x | soon | maybe |\n",
        MARK + '("A-TYPO", "A-ONE")\n',
    )
    errors = check(matrix, tests)
    assert any("unknown requirement A-TYPO" in e for e in errors)
    assert any("duplicate id A-ONE" in e for e in errors)
    assert any("A-TWO has no gate" in e for e in errors)
    assert any("status 'maybe'" in e for e in errors)


def test_missing_srs_id_and_missing_milestone(tmp_path: Path) -> None:
    matrix, tests = _setup(tmp_path, "")
    matrix.write_text(matrix.read_text().replace("| FR-03 | x | M4 | planned |\n", ""))
    assert any("FR-03 missing" in e for e in check(matrix, tests))
    matrix.write_text("no milestone line\n")
    assert check(matrix, tests) == ["matrix has no 'Current milestone: Mx' line"]
    assert main(["--matrix", str(matrix), "--tests", str(tests)]) == 1
