"""
Export a wide table of the current pinned QA set from BigQuery.

Reads tests/fixtures/gads_mcc_reference.json for the pinned filters, then queries
the managed view and writes a CSV (and optional Markdown) table showing:
customer_id, campaign_id, campaign_name, ad_group_id, ad_group_name, and all dimensions.

Usage (repo root):
  python scripts/export_gads_mcc_reference_table.py
  python scripts/export_gads_mcc_reference_table.py --csv-out artifacts/gads_mcc_reference_table.csv --md-out artifacts/gads_mcc_reference_table.md
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from google.cloud import bigquery

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "gads_mcc_reference.json"

COLUMNS = [
    "changes_made",
    "case_id",
    "note",
    "customer_id",
    "campaign_id",
    "campaign_name",
    "ad_group_id",
    "ad_group_name",
    "Seg_T1",
    "Seg_T2",
    "Seg_Camp_Type",
    "Seg_COU",
    "Seg_is_SPZ",
    "Seg_List",
    "Seg_Match",
    "SSE_COM",
    "SSE_COMGroup",
    "Seg_COM2LType",
    "SVI_1",
    "SVI_2",
]


def _norm(v):
    if v is None:
        return None
    if hasattr(v, "item"):
        try:
            return v.item()
        except Exception:
            pass
    return v


def _md_escape(s: str) -> str:
    return s.replace("|", "\\|").replace("\n", " ")


def main() -> int:
    p = argparse.ArgumentParser(description="Export gads_mcc pinned QA set as a wide table.")
    p.add_argument("--csv-out", type=Path, default=Path("artifacts/gads_mcc_reference_table.csv"))
    p.add_argument("--md-out", type=Path, default=None, help="Optional Markdown output path")
    p.add_argument(
        "--changes-from",
        type=Path,
        default=None,
        help="Optional campaign-changes CSV (from diff script). Adds changes_made=1 for changed case_id rows.",
    )
    args = p.parse_args()

    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    view_fqn = data["view_fqn"]
    cases = data["cases"]

    client = bigquery.Client(project="reporting-446813")

    rows_out: list[dict[str, object]] = []
    changed_case_ids: set[str] = set()
    if args.changes_from:
        with args.changes_from.open("r", encoding="utf-8", newline="") as f:
            r = csv.DictReader(f)
            for row in r:
                cid = (row.get("case_id") or "").strip()
                if cid:
                    changed_case_ids.add(cid)

    for case in cases:
        case_id = case.get("id")
        note = case.get("note", "")
        filt = case.get("filter", {}) or {}

        if "campaign_id" in filt:
            where = "campaign_id = @campaign_id AND (@ad_group_id IS NULL OR ad_group_id = @ad_group_id)"
            params = [
                bigquery.ScalarQueryParameter("campaign_id", "INT64", int(filt["campaign_id"])),
                bigquery.ScalarQueryParameter(
                    "ad_group_id", "INT64", int(filt["ad_group_id"]) if "ad_group_id" in filt else None
                ),
            ]
        else:
            where = "campaign_name = @campaign_name AND ad_group_name = @ad_group_name"
            params = [
                bigquery.ScalarQueryParameter("campaign_name", "STRING", filt["campaign_name"]),
                bigquery.ScalarQueryParameter("ad_group_name", "STRING", filt["ad_group_name"]),
            ]

        sql = f"""
        SELECT
          customer_id,
          campaign_id,
          campaign_name,
          ad_group_id,
          ad_group_name,
          Seg_T1,
          Seg_T2,
          Seg_Camp_Type,
          Seg_COU,
          Seg_is_SPZ,
          Seg_List,
          Seg_Match,
          SSE_COM,
          SSE_COMGroup,
          Seg_COM2LType,
          SVI_1,
          SVI_2
        FROM `{view_fqn}`
        WHERE {where}
        ORDER BY segments_date DESC
        LIMIT 1
        """

        qrows = list(
            client.query(sql, job_config=bigquery.QueryJobConfig(query_parameters=params)).result()
        )
        if not qrows:
            raise SystemExit(f"No row found for case_id={case_id!r} filter={filt!r}")
        r = {k: _norm(v) for k, v in dict(qrows[0].items()).items()}

        out = {
            "changes_made": 1 if (case_id in changed_case_ids) else 0,
            "case_id": case_id,
            "note": note,
            **{k: r.get(k) for k in COLUMNS if k not in ("changes_made", "case_id", "note")},
        }
        rows_out.append(out)

    args.csv_out.parent.mkdir(parents=True, exist_ok=True)
    with args.csv_out.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows_out)
    print(f"Wrote {args.csv_out}")

    if args.md_out:
        args.md_out.parent.mkdir(parents=True, exist_ok=True)
        lines: list[str] = []
        lines.append("# gads_mcc reference table\n")
        lines.append(f"- view: `{view_fqn}`")
        lines.append(f"- fixture_version: `{data.get('fixture_version')}`\n")
        lines.append("| " + " | ".join(COLUMNS) + " |")
        lines.append("|" + "|".join(["---"] * len(COLUMNS)) + "|")
        for row in rows_out:
            cells = []
            for col in COLUMNS:
                v = row.get(col)
                s = "" if v is None else str(v)
                cells.append(_md_escape(s))
            lines.append("| " + " | ".join(cells) + " |")
        args.md_out.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"Wrote {args.md_out}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

