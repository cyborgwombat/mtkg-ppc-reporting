"""
Refresh tests/fixtures/gads_mcc_reference.json from the live managed view.

Keeps each case's id, note, and filter; re-fills expected.* from BigQuery for those filters.

Usage (repo root):
  python scripts/refresh_gads_mcc_reference_fixture.py          # print only
  python scripts/refresh_gads_mcc_reference_fixture.py --write  # update JSON file
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from google.cloud import bigquery

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "gads_mcc_reference.json"

COLS = """
  campaign_name, ad_group_name,
  Seg_T1, Seg_T2, Seg_COU, Seg_SPZ, Seg_List, Seg_Match,
  SSE_COM, SSE_COMGroup, Seg_COM2LType,
  SVI_1, SVI_2
""".replace("\n", " ")


def _norm(v):
    if v is None:
        return None
    if hasattr(v, "item"):
        try:
            return v.item()
        except Exception:
            pass
    return v


def fetch_expected(client: bigquery.Client, view_fqn: str, filt: dict) -> dict:
    sql = f"""
    SELECT {COLS}
    FROM `{view_fqn}`
    WHERE campaign_name = @cname AND ad_group_name = @ag
    ORDER BY segments_date DESC
    LIMIT 1
    """
    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("cname", "STRING", filt["campaign_name"]),
            bigquery.ScalarQueryParameter("ag", "STRING", filt["ad_group_name"]),
        ]
    )
    rows = list(client.query(sql, job_config=job_config).result())
    if not rows:
        raise RuntimeError(f"No row for filter {filt!r}")
    r = dict(rows[0].items())
    keys = sorted(r.keys())
    return {k: _norm(r[k]) for k in keys}


def main() -> int:
    parser = argparse.ArgumentParser(description="Refresh gads_mcc reference fixture from BigQuery.")
    parser.add_argument(
        "--write",
        "-w",
        action="store_true",
        help=f"Write {FIXTURE.relative_to(ROOT)} (default: print only)",
    )
    args = parser.parse_args()

    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    client = bigquery.Client(project="reporting-446813")
    view = data["view_fqn"]

    updates: list[tuple[str, dict]] = []
    for case in data["cases"]:
        cid = case["id"]
        filt = case["filter"]
        try:
            exp = fetch_expected(client, view, filt)
        except RuntimeError as e:
            print(f"ERROR [{cid}]: {e}", flush=True)
            return 1
        updates.append((cid, exp))
        if not args.write:
            print(f"=== {cid} ===")
            print(json.dumps(exp, indent=2, sort_keys=True))

    if len(data["cases"]) != len(updates):
        raise SystemExit("internal: cases/updates length mismatch")
    for case, (_, exp) in zip(data["cases"], updates):
        case["expected"] = exp

    if args.write:
        old_ver = int(data.get("fixture_version", 0))
        data["fixture_version"] = old_ver + 1
        data["description"] = (
            "Pinned campaign/ad_group rows and expected segmentation outputs for regression checks. "
            "Updated automatically by scripts/refresh_gads_mcc_reference_fixture.py --write "
            "(e.g. from run_gads_mcc.ps1 after deploy)."
        )
        FIXTURE.write_text(json.dumps(data, indent=2, sort_keys=False) + "\n", encoding="utf-8")
        print(f"Wrote {FIXTURE} (fixture_version={data['fixture_version']})")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
