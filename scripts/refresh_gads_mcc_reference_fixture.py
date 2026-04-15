"""
Refresh tests/fixtures/gads_mcc_reference.json from the live managed view.

Keeps each case's id, note, and filter; re-fills expected.* from BigQuery for those filters.

Usage (repo root):
  python scripts/refresh_gads_mcc_reference_fixture.py          # print only
  python scripts/refresh_gads_mcc_reference_fixture.py --write  # update JSON file
"""
from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path

from google.cloud import bigquery

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "gads_mcc_reference.json"
CASES_CSV = ROOT / "tests" / "fixtures" / "gads_mcc_cases.csv"

COLS = """
  customer_id, campaign_id, ad_group_id,
  campaign_name, ad_group_name,
  Seg_T1, Seg_T2, Seg_Camp_Type, Seg_COU, Seg_is_SPZ, Seg_List, Seg_Match,
  SSE_COM, SSE_COMGroup, Seg_COM2LType,
  SVI_1, SVI_2
""".replace("\n", " ")

# Only these columns go into the `expected` block.
# Identifiers (campaign_id, ad_group_id, campaign_name, ad_group_name, customer_id)
# live in `filter` only — they are source data and should not be asserted as
# computed dimension outputs.
DIM_COLS = {
    "Seg_T1", "Seg_T2", "Seg_Camp_Type", "Seg_COU", "Seg_is_SPZ",
    "Seg_List", "Seg_Match", "SSE_COM", "SSE_COMGroup", "Seg_COM2LType",
    "SVI_1", "SVI_2",
}


def _norm(v):
    if v is None:
        return None
    if hasattr(v, "item"):
        try:
            return v.item()
        except Exception:
            pass
    return v


def _row_to_expected(row) -> dict:
    r = dict(row.items())
    return {k: _norm(r[k]) for k in sorted(DIM_COLS) if k in r}


def fetch_case(
    client: bigquery.Client, view_fqn: str, filt: dict
) -> tuple[dict, dict]:
    """
    Returns (new_filter, expected).

    If the pinned ad_group_name no longer exists for this campaign, we re-pin it
    to the latest available row for the campaign to keep the fixture usable over time.
    """
    # If we have stable IDs, prefer them.
    if "campaign_id" in filt:
        sql_pinned = f"""
        SELECT {COLS}
        FROM `{view_fqn}`
        WHERE campaign_id = @cid
          AND (@agid IS NULL OR ad_group_id = @agid)
        ORDER BY segments_date DESC
        LIMIT 1
        """
        pinned_cfg = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("cid", "INT64", int(filt["campaign_id"])),
                bigquery.ScalarQueryParameter(
                    "agid", "INT64", int(filt["ad_group_id"]) if "ad_group_id" in filt else None
                ),
            ]
        )
        pinned_rows = list(client.query(sql_pinned, job_config=pinned_cfg).result())
        if pinned_rows:
            row = {k: _norm(v) for k, v in dict(pinned_rows[0].items()).items()}
            expected = {k: row[k] for k in sorted(DIM_COLS) if k in row}
            new_filter = dict(filt)
            # Ensure we always end up pinned at the ad group level once we have IDs.
            new_filter["ad_group_id"] = row.get("ad_group_id")
            new_filter["customer_id"] = row.get("customer_id")
            new_filter["campaign_name"] = row.get("campaign_name")
            new_filter["ad_group_name"] = row.get("ad_group_name")
            return new_filter, expected

        # Re-pin by campaign_id only.
        sql_campaign = f"""
        SELECT {COLS}
        FROM `{view_fqn}`
        WHERE campaign_id = @cid
        ORDER BY segments_date DESC, ad_group_id ASC
        LIMIT 1
        """
        campaign_cfg = bigquery.QueryJobConfig(
            query_parameters=[bigquery.ScalarQueryParameter("cid", "INT64", int(filt["campaign_id"]))],
        )
        rows = list(client.query(sql_campaign, job_config=campaign_cfg).result())
        if not rows:
            raise RuntimeError(f"No rows for campaign_id={filt['campaign_id']!r}")
        row = {k: _norm(v) for k, v in dict(rows[0].items()).items()}
        expected = {k: row[k] for k in sorted(DIM_COLS) if k in row}
        new_filter = dict(filt)
        new_filter["ad_group_id"] = row["ad_group_id"]
        new_filter["customer_id"] = row.get("customer_id")
        # Keep names too (helpful for readability and any name-based tooling)
        new_filter["campaign_name"] = row.get("campaign_name")
        new_filter["ad_group_name"] = row.get("ad_group_name")
        return new_filter, expected

    # First try the fully pinned filter (campaign + adgroup).
    sql_pinned = f"""
    SELECT {COLS}
    FROM `{view_fqn}`
    WHERE campaign_name = @cname AND ad_group_name = @ag
    ORDER BY segments_date DESC
    LIMIT 1
    """
    pinned_cfg = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("cname", "STRING", filt["campaign_name"]),
            bigquery.ScalarQueryParameter("ag", "STRING", filt["ad_group_name"]),
        ]
    )
    pinned_rows = list(client.query(sql_pinned, job_config=pinned_cfg).result())
    if pinned_rows:
        row = {k: _norm(v) for k, v in dict(pinned_rows[0].items()).items()}
        expected = {k: row[k] for k in sorted(DIM_COLS) if k in row}
        return dict(filt), expected

    # Fall back: campaign-only; pick a deterministic latest row.
    sql_campaign = f"""
    SELECT {COLS}
    FROM `{view_fqn}`
    WHERE campaign_name = @cname
    ORDER BY segments_date DESC, ad_group_name ASC
    LIMIT 1
    """
    campaign_cfg = bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter("cname", "STRING", filt["campaign_name"])]
    )
    rows = list(client.query(sql_campaign, job_config=campaign_cfg).result())
    if not rows:
        raise RuntimeError(f"No rows for campaign_name={filt['campaign_name']!r}")

    row = {k: _norm(v) for k, v in dict(rows[0].items()).items()}
    expected = {k: row[k] for k in sorted(DIM_COLS) if k in row}
    new_filter = dict(filt)
    new_filter["ad_group_name"] = row["ad_group_name"]
    return new_filter, expected


def _load_cases_from_csv() -> list[dict]:
    if not CASES_CSV.exists():
        return []
    rows: list[dict] = []
    with CASES_CSV.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for r in reader:
            # Support either:
            # - case_id,campaign_id[,note]
            # - campaign_name,campaign_id
            campaign_name = (r.get("campaign_name") or "").strip()
            case_id = (r.get("case_id") or "").strip()
            campaign_id = (r.get("campaign_id") or "").strip()
            note = (r.get("note") or "").strip()
            if not campaign_id:
                continue
            if not case_id:
                if campaign_name:
                    slug = re.sub(r"[^a-z0-9]+", "_", campaign_name.lower()).strip("_")
                    case_id = slug or f"campaign_{campaign_id}"
                else:
                    case_id = f"campaign_{campaign_id}"
            rows.append(
                {
                    "id": case_id,
                    "note": note or (campaign_name if campaign_name else f"campaign_id={campaign_id}"),
                    "filter": {"campaign_id": int(campaign_id)},
                    "expected": {},
                }
            )
    # Deduplicate by id, then by campaign_id
    seen_ids: set[str] = set()
    out: list[dict] = []
    for c in rows:
        if c["id"] in seen_ids:
            continue
        seen_ids.add(c["id"])
        out.append(c)
    return out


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

    # If a cases CSV exists and we're writing, use it as the source of truth for which campaigns to track.
    if args.write:
        csv_cases = _load_cases_from_csv()
        if csv_cases:
            data["cases"] = csv_cases

    updates: list[tuple[str, dict]] = []
    for case in data["cases"]:
        cid = case["id"]
        filt = case["filter"]
        try:
            new_filt, exp = fetch_case(client, view, filt)
        except RuntimeError as e:
            print(f"ERROR [{cid}]: {e}", flush=True)
            return 1
        # Persist any re-pinning into the fixture.
        case["filter"] = new_filt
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
