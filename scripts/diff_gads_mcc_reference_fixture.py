"""
Diff two gads_mcc reference fixtures and write a human-friendly report.

Produces:
- CSV: one row per changed (case_id, column)
- Markdown summary

Usage (repo root):
  python scripts/diff_gads_mcc_reference_fixture.py --before path/to/old.json --after tests/fixtures/gads_mcc_reference.json

Typical use from run_gads_mcc.ps1:
  - copy fixture to a temp file
  - refresh --write
  - run this diff script to artifacts/
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _index_cases(data: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for c in data.get("cases", []):
        cid = c.get("id")
        if cid:
            out[str(cid)] = c
    return out


def main() -> int:
    p = argparse.ArgumentParser(description="Diff gads_mcc_reference.json snapshots.")
    p.add_argument("--before", required=True, type=Path)
    p.add_argument("--after", required=True, type=Path)
    p.add_argument("--csv-out", type=Path, default=Path("artifacts/gads_mcc_reference_diff.csv"))
    p.add_argument("--md-out", type=Path, default=Path("artifacts/gads_mcc_reference_diff.md"))
    p.add_argument(
        "--campaign-csv-out",
        type=Path,
        default=Path("artifacts/gads_mcc_reference_campaign_changes.csv"),
        help="Per-campaign summary of changes (one row per case_id).",
    )
    p.add_argument(
        "--campaign-md-out",
        type=Path,
        default=Path("artifacts/gads_mcc_reference_campaign_changes.md"),
        help="Human-readable per-campaign change summary.",
    )
    args = p.parse_args()

    before = _load(args.before)
    after = _load(args.after)

    b_cases = _index_cases(before)
    a_cases = _index_cases(after)

    before_ver = before.get("fixture_version")
    after_ver = after.get("fixture_version")

    changed_rows: list[dict[str, object]] = []
    changed_case_ids: set[str] = set()
    per_case_changed_cols: dict[str, set[str]] = {}

    all_case_ids = sorted(set(b_cases.keys()) | set(a_cases.keys()))
    for cid in all_case_ids:
        b = b_cases.get(cid)
        a = a_cases.get(cid)
        if b is None:
            changed_case_ids.add(cid)
            changed_rows.append(
                {
                    "case_id": cid,
                    "change_type": "added_case",
                    "column": "",
                    "before": "",
                    "after": "",
                }
            )
            continue
        if a is None:
            changed_case_ids.add(cid)
            changed_rows.append(
                {
                    "case_id": cid,
                    "change_type": "removed_case",
                    "column": "",
                    "before": "",
                    "after": "",
                }
            )
            continue

        b_filt = b.get("filter", {}) or {}
        a_filt = a.get("filter", {}) or {}
        if b_filt != a_filt:
            changed_case_ids.add(cid)
            per_case_changed_cols.setdefault(cid, set()).add("filter")
            changed_rows.append(
                {
                    "case_id": cid,
                    "change_type": "filter_changed",
                    "column": "filter",
                    "before": json.dumps(b_filt, sort_keys=True),
                    "after": json.dumps(a_filt, sort_keys=True),
                }
            )

        b_exp = b.get("expected", {}) or {}
        a_exp = a.get("expected", {}) or {}
        all_cols = sorted(set(b_exp.keys()) | set(a_exp.keys()))
        for col in all_cols:
            bv = b_exp.get(col)
            av = a_exp.get(col)
            if bv != av:
                changed_case_ids.add(cid)
                per_case_changed_cols.setdefault(cid, set()).add(col)
                changed_rows.append(
                    {
                        "case_id": cid,
                        "change_type": "value_changed",
                        "column": col,
                        "before": "" if bv is None else str(bv),
                        "after": "" if av is None else str(av),
                    }
                )

    # Ensure output dirs exist
    args.csv_out.parent.mkdir(parents=True, exist_ok=True)
    args.md_out.parent.mkdir(parents=True, exist_ok=True)
    args.campaign_csv_out.parent.mkdir(parents=True, exist_ok=True)
    args.campaign_md_out.parent.mkdir(parents=True, exist_ok=True)

    # Write CSV
    with args.csv_out.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(
            f,
            fieldnames=["case_id", "change_type", "column", "before", "after"],
        )
        w.writeheader()
        w.writerows(changed_rows)

    # Write Markdown
    lines: list[str] = []
    lines.append("# gads_mcc reference diff\n")
    lines.append(f"- before: `{args.before}` (fixture_version={before_ver})")
    lines.append(f"- after: `{args.after}` (fixture_version={after_ver})\n")
    lines.append(f"## Summary\n- changed cases: **{len(changed_case_ids)}**")
    lines.append(f"- changed rows: **{len(changed_rows)}**\n")
    if changed_rows:
        lines.append("## Top changes (first 50)\n")
        lines.append("| case_id | change_type | column | before | after |")
        lines.append("|---|---|---|---|---|")
        for r in changed_rows[:50]:
            before_cell = str(r["before"]).replace("|", "\\|")
            after_cell = str(r["after"]).replace("|", "\\|")
            lines.append(
                f"| {r['case_id']} | {r['change_type']} | {r['column']} | {before_cell} | {after_cell} |"
            )
        lines.append("")
    else:
        lines.append("No changes detected.\n")

    args.md_out.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Campaign-level summary artifacts (easy to read)
    campaign_rows: list[dict[str, str]] = []
    for cid in sorted(changed_case_ids):
        a = a_cases.get(cid) or {}
        exp = a.get("expected", {}) or {}
        campaign_id = str(exp.get("campaign_id", ""))
        campaign_name = str(exp.get("campaign_name", ""))
        ad_group_id = str(exp.get("ad_group_id", ""))
        ad_group_name = str(exp.get("ad_group_name", ""))
        cols = sorted(per_case_changed_cols.get(cid, set()))
        campaign_rows.append(
            {
                "case_id": cid,
                "campaign_id": campaign_id,
                "campaign_name": campaign_name,
                "ad_group_id": ad_group_id,
                "ad_group_name": ad_group_name,
                "changed_columns": ", ".join(cols),
                "changes_made": "1",
            }
        )

    with args.campaign_csv_out.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(
            f,
            fieldnames=[
                "case_id",
                "campaign_id",
                "campaign_name",
                "ad_group_id",
                "ad_group_name",
                "changes_made",
                "changed_columns",
            ],
        )
        w.writeheader()
        w.writerows(campaign_rows)

    md2: list[str] = []
    md2.append("# gads_mcc campaign changes\n")
    md2.append(f"- changed campaigns: **{len(campaign_rows)}**")
    md2.append(f"- before: `{args.before}` (fixture_version={before_ver})")
    md2.append(f"- after: `{args.after}` (fixture_version={after_ver})\n")
    if campaign_rows:
        md2.append("| case_id | campaign_id | campaign_name | ad_group_id | ad_group_name | changed_columns |")
        md2.append("|---|---:|---|---:|---|---|")
        for r in campaign_rows:
            md2.append(
                "| {case_id} | {campaign_id} | {campaign_name} | {ad_group_id} | {ad_group_name} | {changed_columns} |".format(
                    **{k: str(v).replace("|", "\\|") for k, v in r.items()}
                )
            )
        md2.append("")
    else:
        md2.append("No campaign-level changes.\n")
    args.campaign_md_out.write_text("\n".join(md2) + "\n", encoding="utf-8")

    print(f"Wrote {args.csv_out}")
    print(f"Wrote {args.md_out}")
    print(f"Wrote {args.campaign_csv_out}")
    print(f"Wrote {args.campaign_md_out}")
    print(f"Changed cases: {len(changed_case_ids)}; changed rows: {len(changed_rows)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

