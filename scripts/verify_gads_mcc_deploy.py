"""
Compare preview-predicted changes against actual post-deploy changes for
the reference QA campaigns.

Reads:
  artifacts/gads_mcc_preview_cell_changes.csv   -- what the preview said would change
  artifacts/gads_mcc_reference_diff.csv         -- what actually changed (post-deploy fixture diff)

Outputs:
  artifacts/gads_mcc_deploy_verify.md           -- human-readable verification report (always written)

Exit codes:
  0  perfect match (or both empty — no changes predicted, none observed)
  2  discrepancies found (unexpected changes OR predicted changes that didn't happen)
  1  error (missing input files, bad CSV, etc.)
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / "artifacts"

PREVIEW_CSV = ARTIFACTS / "gads_mcc_preview_cell_changes.csv"
DIFF_CSV    = ARTIFACTS / "gads_mcc_reference_diff.csv"
VERIFY_MD   = ARTIFACTS / "gads_mcc_deploy_verify.md"


def _load_preview(path: Path) -> set[tuple[str, str, str, str]]:
    """Return set of (case_id, column, before, after) from preview cell changes."""
    rows: set[tuple[str, str, str, str]] = set()
    with path.open(encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            rows.add((
                r["case_id"],
                r["column"],
                r.get("before", ""),
                r.get("after", ""),
            ))
    return rows


def _load_actual(path: Path) -> set[tuple[str, str, str, str]]:
    """Return set of (case_id, column, before, after) from post-deploy diff, value_changed rows only."""
    rows: set[tuple[str, str, str, str]] = set()
    with path.open(encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            if r.get("change_type") == "value_changed":
                rows.add((
                    r["case_id"],
                    r["column"],
                    r.get("before", ""),
                    r.get("after", ""),
                ))
    return rows


def main() -> int:
    missing = [p for p in (PREVIEW_CSV, DIFF_CSV) if not p.exists()]
    if missing:
        for p in missing:
            print(f"ERROR: missing input file: {p}", file=sys.stderr)
        return 1

    predicted = _load_preview(PREVIEW_CSV)
    actual    = _load_actual(DIFF_CSV)

    matched     = predicted & actual
    missed      = predicted - actual   # preview said would change, but didn't
    unexpected  = actual - predicted   # changed but wasn't predicted

    lines: list[str] = ["# Deploy Verification Report\n"]
    lines.append(f"- Predicted changes:   **{len(predicted)}** cell(s)")
    lines.append(f"- Actual changes:      **{len(actual)}** cell(s)")
    lines.append(f"- Matched:             **{len(matched)}**")
    lines.append(f"- Missed (no-op):      **{len(missed)}**")
    lines.append(f"- Unexpected:          **{len(unexpected)}**\n")

    if not missed and not unexpected:
        lines.append("**PASS** — reality matched the preview exactly.\n")
    else:
        lines.append("**FAIL** — discrepancies detected.\n")

    if missed:
        lines.append("## Predicted changes that did NOT happen")
        lines.append("_(view may not have updated as expected)_\n")
        lines.append("| case_id | column | expected before | expected after |")
        lines.append("|---|---|---|---|")
        for cid, col, bef, aft in sorted(missed):
            lines.append(f"| {cid} | {col} | {bef} | {aft} |")
        lines.append("")

    if unexpected:
        lines.append("## Unexpected changes NOT predicted by preview")
        lines.append("_(side-effects or preview logic gap)_\n")
        lines.append("| case_id | column | before | after |")
        lines.append("|---|---|---|---|")
        for cid, col, bef, aft in sorted(unexpected):
            lines.append(f"| {cid} | {col} | {bef} | {aft} |")
        lines.append("")

    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    VERIFY_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")

    if not missed and not unexpected:
        print(f"Deploy verification: PASS ({len(matched)} change(s) matched preview). → {VERIFY_MD}")
        return 0
    else:
        print(f"Deploy verification: FAIL — {len(missed)} missed, {len(unexpected)} unexpected. See {VERIFY_MD}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
