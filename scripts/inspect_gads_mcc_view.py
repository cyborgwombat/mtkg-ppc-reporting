"""
Inspect the managed BigQuery view from the terminal (read-only).

This is meant for quick iteration without opening the BigQuery UI:
- prints basic row counts + NULL counts for key dimension columns
- optionally exports a local CSV sample (default 5k rows) into artifacts/csv/

Allowed BigQuery object (read-only):
  reporting-446813.marketing_analytics.gads_mcc
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime
from pathlib import Path

from google.cloud import bigquery


ROOT = Path(__file__).resolve().parents[1]

DEFAULT_VIEW_FQN = "reporting-446813.marketing_analytics.gads_mcc"

DIM_COLS = [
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

SAMPLE_COLS = [
    "segments_date",
    "customer_id",
    "campaign_id",
    "campaign_name",
    "ad_group_id",
    "ad_group_name",
    *DIM_COLS,
]


def _query_one_row(client: bigquery.Client, sql: str) -> dict[str, object]:
    rows = list(
        client.query(
            sql,
            job_config=bigquery.QueryJobConfig(
                maximum_bytes_billed=2 * 10**9,  # 2GB safety cap
            ),
        ).result()
    )
    if not rows:
        raise RuntimeError("Query returned no rows.")
    return dict(rows[0].items())


def write_sample_csv(
    client: bigquery.Client,
    view_fqn: str,
    out_csv: Path,
    limit: int,
) -> None:
    cols_sql = ", ".join([f"`{c}`" for c in SAMPLE_COLS])
    sql = f"""
    SELECT {cols_sql}
    FROM `{view_fqn}`
    ORDER BY segments_date DESC
    LIMIT {int(limit)}
    """.strip()

    it = client.query(
        sql,
        job_config=bigquery.QueryJobConfig(
            maximum_bytes_billed=2 * 10**9,
        ),
    ).result()

    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=SAMPLE_COLS)
        w.writeheader()
        for r in it:
            d = dict(r.items())
            w.writerow({k: d.get(k) for k in SAMPLE_COLS})


def print_null_examples(
    client: bigquery.Client,
    view_fqn: str,
    col: str,
    limit: int,
) -> None:
    cols_sql = ", ".join([f"`{c}`" for c in SAMPLE_COLS])
    sql = f"""
    SELECT {cols_sql}
    FROM `{view_fqn}`
    WHERE {col} IS NULL
    ORDER BY segments_date DESC
    LIMIT {int(limit)}
    """.strip()

    rows = list(
        client.query(
            sql,
            job_config=bigquery.QueryJobConfig(
                maximum_bytes_billed=2 * 10**9,
            ),
        ).result()
    )

    print(f"\n=== NULL examples for {col} (up to {limit}) ===")
    if not rows:
        print("No rows found.\n")
        return

    # Print a compact, readable subset first.
    key_cols = [
        "segments_date",
        "campaign_id",
        "campaign_name",
        "ad_group_id",
        "ad_group_name",
        col,
    ]
    for i, r in enumerate(rows, start=1):
        d = dict(r.items())
        print(f"\n[{i}]")
        for k in key_cols:
            print(f"{k}: {d.get(k)}")
    print("")


def main() -> int:
    p = argparse.ArgumentParser(description="Inspect the managed gads_mcc view (read-only).")
    p.add_argument("--project", default="reporting-446813", help="BigQuery client project.")
    p.add_argument("--view-fqn", default=DEFAULT_VIEW_FQN, help="Fully-qualified view name.")
    p.add_argument(
        "--only",
        action="append",
        dest="only_cols",
        default=None,
        help="Only print NULL counts for this dimension column. Repeatable (e.g. --only Seg_COU).",
    )
    p.add_argument(
        "--examples-null",
        dest="examples_null",
        default=None,
        help="Print example rows where this dimension column is NULL (e.g. --examples-null Seg_COU).",
    )
    p.add_argument(
        "--examples-limit",
        type=int,
        default=20,
        help="Max rows to print for --examples-null (default: 20).",
    )
    p.add_argument("--export-sample", action="store_true", help="Write a local CSV sample to artifacts/csv/.")
    p.add_argument("--sample-limit", type=int, default=5000, help="Rows to export when --export-sample is set.")
    p.add_argument(
        "--sample-csv-out",
        type=Path,
        default=ROOT / "artifacts" / "csv" / "gads_mcc_sample.csv",
        help="Where to write the sample CSV (local filesystem).",
    )
    args = p.parse_args()

    client = bigquery.Client(project=args.project)

    only = None
    if args.only_cols:
        only = []
        for c in args.only_cols:
            c = str(c).strip()
            if c:
                only.append(c)
        unknown = sorted(set(only) - set(DIM_COLS))
        if unknown:
            raise SystemExit(f"Unknown --only column(s): {', '.join(unknown)}. Allowed: {', '.join(DIM_COLS)}")

    cols = only if only else DIM_COLS
    null_exprs = ",\n  ".join([f"COUNTIF({c} IS NULL) AS {c}__null_rows" for c in cols])
    stats_sql = f"""
    SELECT
      COUNT(*) AS total_rows,
      {null_exprs}
    FROM `{args.view_fqn}`
    """.strip()

    stats = _query_one_row(client, stats_sql)
    print("\n=== gads_mcc view stats ===")
    print(f"view: {args.view_fqn}")
    print(f"run_utc: {datetime.utcnow().isoformat(timespec='seconds')}Z")
    print(f"total_rows: {stats.get('total_rows')}")
    for c in cols:
        print(f"{c} null rows: {stats.get(f'{c}__null_rows')}")
    print("")

    if args.examples_null:
        ex_col = str(args.examples_null).strip()
        if ex_col not in DIM_COLS:
            raise SystemExit(f"Unknown --examples-null column: {ex_col}. Allowed: {', '.join(DIM_COLS)}")
        print_null_examples(
            client=client,
            view_fqn=args.view_fqn,
            col=ex_col,
            limit=int(args.examples_limit),
        )

    if args.export_sample:
        write_sample_csv(
            client=client,
            view_fqn=args.view_fqn,
            out_csv=args.sample_csv_out,
            limit=args.sample_limit,
        )
        print(f"Wrote sample CSV → {args.sample_csv_out}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

