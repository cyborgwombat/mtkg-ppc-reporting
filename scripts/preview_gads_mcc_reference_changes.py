"""
Preview how the pinned QA campaigns would change if we applied the currently-compiled gads_mcc model.

This does NOT write anything to BigQuery. It:
- reads dbt/target/manifest.json to get compiled SELECT for model gads_mcc
- runs a query that computes "new" results from the compiled SELECT
- compares them to the current managed view for the pinned QA set (tests/fixtures/gads_mcc_reference.json)
- writes preview artifacts to artifacts/

Exit codes:
- 0: no changes detected
- 2: changes detected (approval required)
- 1: error
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from google.cloud import bigquery


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "gads_mcc_reference.json"
DEFAULT_MANIFEST = ROOT / "dbt" / "target" / "manifest.json"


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


def _norm(v):
    if v is None:
        return None
    if hasattr(v, "item"):
        try:
            return v.item()
        except Exception:
            pass
    return v


def _read_compiled_select(manifest_path: Path, package_name: str) -> str:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    node_id = f"model.{package_name}.gads_mcc"
    node = manifest["nodes"].get(node_id)
    if not node:
        raise KeyError(f"Node not found in manifest: {node_id}")
    compiled = node.get("compiled_code") or node.get("compiled_sql")
    if not compiled or not isinstance(compiled, str):
        raise ValueError(f"Compiled SQL missing for node: {node_id}")
    return compiled.strip().rstrip(";")


def main() -> int:
    p = argparse.ArgumentParser(description="Preview gads_mcc reference campaign changes before apply.")
    p.add_argument("--manifest-path", type=Path, default=DEFAULT_MANIFEST)
    p.add_argument("--package-name", default="example_dbt")
    p.add_argument("--project", default="reporting-446813")
    p.add_argument("--artifacts-dir", type=Path, default=ROOT / "artifacts")
    args = p.parse_args()

    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    view_fqn = data["view_fqn"]
    cases = data["cases"]

    compiled_select = _read_compiled_select(args.manifest_path, package_name=args.package_name)

    client = bigquery.Client(project=args.project)

    # Determine which DIM_COLS exist in the current managed view so preview works
    # even when introducing brand-new columns (treat missing cur_* as NULL).
    view_table = client.get_table(view_fqn)
    cur_cols = {f.name for f in view_table.schema}
    cur_dim_cols = [c for c in DIM_COLS if c in cur_cols]
    missing_cur_dim_cols = [c for c in DIM_COLS if c not in cur_cols]

    # Build VALUES list for pinned pairs (campaign_id, ad_group_id, case_id)
    pinned: list[tuple[str, int, int]] = []
    for c in cases:
        filt = c.get("filter") or {}
        if "campaign_id" not in filt or "ad_group_id" not in filt:
            raise ValueError(f"Case missing campaign_id/ad_group_id in filter: {c.get('id')}")
        pinned.append((str(c.get("id")), int(filt["campaign_id"]), int(filt["ad_group_id"])))

    struct_items = ",\n".join(
        [f"STRUCT('{cid}' AS case_id, {camp} AS campaign_id, {ag} AS ad_group_id)" for (cid, camp, ag) in pinned]
    )

    # For new_model we expect the compiled SELECT to include all DIM_COLS referenced here.
    new_dim_select = ", ".join([f"ANY_VALUE({c}) AS {c}" for c in DIM_COLS])
    # For current view, only reference columns that exist; otherwise emit NULL as the column.
    cur_dim_select_parts: list[str] = []
    for c in cur_dim_cols:
        cur_dim_select_parts.append(f"ANY_VALUE(c.{c}) AS {c}")
    for c in missing_cur_dim_cols:
        # Use NULL typed as STRING; most dimensions are STRING, and NULL compares cleanly.
        cur_dim_select_parts.append(f"CAST(NULL AS STRING) AS {c}")
    cur_dim_select = ", ".join(cur_dim_select_parts)

    sql = f"""
    WITH
      pinned AS (
        SELECT * FROM UNNEST([
          {struct_items}
        ])
      ),
      new_model AS (
        {compiled_select}
      ),
      new_rows AS (
        SELECT
          p.case_id,
          p.campaign_id,
          p.ad_group_id,
          ANY_VALUE(n.customer_id) AS customer_id,
          ANY_VALUE(n.campaign_name) AS campaign_name,
          ANY_VALUE(n.ad_group_name) AS ad_group_name,
          {new_dim_select}
        FROM pinned p
        JOIN new_model n
          ON n.campaign_id = p.campaign_id
         AND n.ad_group_id = p.ad_group_id
        GROUP BY p.case_id, p.campaign_id, p.ad_group_id
      ),
      cur_rows AS (
        SELECT
          p.case_id,
          p.campaign_id,
          p.ad_group_id,
          ANY_VALUE(c.customer_id) AS customer_id,
          ANY_VALUE(c.campaign_name) AS campaign_name,
          ANY_VALUE(c.ad_group_name) AS ad_group_name,
          {cur_dim_select}
        FROM pinned p
        JOIN `{view_fqn}` c
          ON c.campaign_id = p.campaign_id
         AND c.ad_group_id = p.ad_group_id
        GROUP BY p.case_id, p.campaign_id, p.ad_group_id
      )
    SELECT
      COALESCE(n.case_id, c.case_id) AS case_id,
      COALESCE(n.campaign_id, c.campaign_id) AS campaign_id,
      COALESCE(n.campaign_name, c.campaign_name) AS campaign_name,
      COALESCE(n.ad_group_id, c.ad_group_id) AS ad_group_id,
      COALESCE(n.ad_group_name, c.ad_group_name) AS ad_group_name,
      {", ".join([f"c.{col} AS cur_{col}, n.{col} AS new_{col}" for col in DIM_COLS])}
    FROM cur_rows c
    FULL OUTER JOIN new_rows n
      USING (case_id, campaign_id, ad_group_id)
    """

    rows = list(client.query(sql).result())

    changed_campaign_rows: list[dict[str, str]] = []
    changed_cells: list[dict[str, str]] = []
    preview_table_rows: list[dict[str, str]] = []

    for r in rows:
        r = {k: _norm(v) for k, v in dict(r.items()).items()}
        case_id = str(r["case_id"])
        campaign_id = str(r["campaign_id"])
        campaign_name = "" if r.get("campaign_name") is None else str(r.get("campaign_name"))
        ad_group_id = str(r["ad_group_id"])
        ad_group_name = "" if r.get("ad_group_name") is None else str(r.get("ad_group_name"))

        any_change = False
        changed_cols: list[str] = []
        for col in DIM_COLS:
            cur = r.get(f"cur_{col}")
            new = r.get(f"new_{col}")
            if cur != new:
                any_change = True
                changed_cols.append(col)
                changed_cells.append(
                    {
                        "case_id": case_id,
                        "campaign_id": campaign_id,
                        "ad_group_id": ad_group_id,
                        "column": col,
                        "before": "" if cur is None else str(cur),
                        "after": "" if new is None else str(new),
                    }
                )
        # Wide preview table row (always emit; flag changes_made).
        wide: dict[str, str] = {
            "case_id": case_id,
            "campaign_id": campaign_id,
            "campaign_name": campaign_name,
            "ad_group_id": ad_group_id,
            "ad_group_name": ad_group_name,
            "changes_made": "1" if any_change else "0",
        }
        for col in DIM_COLS:
            cur = r.get(f"cur_{col}")
            new = r.get(f"new_{col}")
            wide[f"cur_{col}"] = "" if cur is None else str(cur)
            wide[f"new_{col}"] = "" if new is None else str(new)
        preview_table_rows.append(wide)
        if any_change:
            changed_campaign_rows.append(
                {
                    "case_id": case_id,
                    "campaign_id": campaign_id,
                    "campaign_name": campaign_name,
                    "ad_group_id": ad_group_id,
                    "ad_group_name": ad_group_name,
                    "changes_made": "1",
                    "changed_columns": ", ".join(sorted(changed_cols)),
                }
            )

    args.artifacts_dir.mkdir(parents=True, exist_ok=True)
    campaign_csv = args.artifacts_dir / "gads_mcc_preview_campaign_changes.csv"
    cell_csv = args.artifacts_dir / "gads_mcc_preview_cell_changes.csv"
    md = args.artifacts_dir / "gads_mcc_preview_campaign_changes.md"
    table_csv = args.artifacts_dir / "gads_mcc_preview_reference_table.csv"

    with campaign_csv.open("w", encoding="utf-8", newline="") as f:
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
        w.writerows(changed_campaign_rows)

    with cell_csv.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(
            f,
            fieldnames=["case_id", "campaign_id", "ad_group_id", "column", "before", "after"],
        )
        w.writeheader()
        w.writerows(changed_cells)

    # Wide preview table (current vs new side-by-side)
    table_fields = [
        "case_id",
        "campaign_id",
        "ad_group_id",
        *[f"cur_{c}" for c in DIM_COLS],
        "campaign_name",
        "ad_group_name",
        *[f"new_{c}" for c in DIM_COLS],
        "changes_made",
    ]
    with table_csv.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=table_fields)
        w.writeheader()
        w.writerows(preview_table_rows)

    lines: list[str] = []
    lines.append("# gads_mcc preview (reference campaigns)\n")
    lines.append(f"- changes detected: **{len(changed_campaign_rows)}** campaigns")
    lines.append(f"- cell changes: **{len(changed_cells)}**\n")
    if changed_campaign_rows:
        lines.append("| case_id | campaign_id | campaign_name | ad_group_id | ad_group_name | changed_columns |")
        lines.append("|---|---:|---|---:|---|---|")
        for rr in changed_campaign_rows[:200]:
            lines.append(
                "| {case_id} | {campaign_id} | {campaign_name} | {ad_group_id} | {ad_group_name} | {changed_columns} |".format(
                    **{k: str(v).replace("|", "\\|") for k, v in rr.items()}
                )
            )
        lines.append("")
    else:
        lines.append("No changes detected.\n")
    md.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"Wrote {campaign_csv}")
    print(f"Wrote {cell_csv}")
    print(f"Wrote {table_csv}")
    print(f"Wrote {md}")

    return 2 if changed_campaign_rows else 0


if __name__ == "__main__":
    raise SystemExit(main())

