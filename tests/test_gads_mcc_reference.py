"""
Integration tests: compare live BigQuery view rows to tests/fixtures/gads_mcc_reference.json.

Requires Application Default Credentials or GOOGLE_APPLICATION_CREDENTIALS (same as local dbt run).

The fixture is refreshed from BigQuery automatically after each successful deploy when you run
scripts/run_gads_mcc.ps1 (omit -SkipReferenceFixture). Re-run pytest alone:

  pytest tests/test_gads_mcc_reference.py -q
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

try:
    from google.cloud import bigquery
except ImportError:  # pragma: no cover
    bigquery = None  # type: ignore[misc, assignment]

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "gads_mcc_reference.json"

pytestmark = pytest.mark.integration


def _normalize(value):
    if value is None:
        return None
    if hasattr(value, "item"):
        try:
            return value.item()
        except Exception:
            pass
    return value


@pytest.fixture(scope="module")
def bq_client():
    if bigquery is None:
        pytest.skip("google-cloud-bigquery not installed")
    project = os.environ.get("DBT_PROJECT_ID") or os.environ.get("GOOGLE_CLOUD_PROJECT") or "reporting-446813"
    return bigquery.Client(project=project)


def test_gads_mcc_reference_rows_match_fixture(bq_client):
    data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    view_fqn = data["view_fqn"]
    cases = data["cases"]

    for case in cases:
        case_id = case["id"]
        filt = case["filter"]
        expected = case["expected"]

        if "campaign_id" in filt:
            params = [
                bigquery.ScalarQueryParameter("campaign_id", "INT64", int(filt["campaign_id"])),
                bigquery.ScalarQueryParameter(
                    "ad_group_id", "INT64", int(filt["ad_group_id"]) if "ad_group_id" in filt else None
                ),
            ]
            where = "campaign_id = @campaign_id AND (@ad_group_id IS NULL OR ad_group_id = @ad_group_id)"
        else:
            params = [
                bigquery.ScalarQueryParameter("campaign_name", "STRING", filt["campaign_name"]),
                bigquery.ScalarQueryParameter("ad_group_name", "STRING", filt["ad_group_name"]),
            ]
            where = "campaign_name = @campaign_name AND ad_group_name = @ad_group_name"

        sql = f"""
        SELECT
          customer_id,
          campaign_id,
          ad_group_id,
          campaign_name,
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
        rows = list(
            bq_client.query(
                sql,
                job_config=bigquery.QueryJobConfig(query_parameters=params),
            ).result()
        )
        assert rows, f"[{case_id}] No row for filter {filt!r}"

        row = {k: _normalize(v) for k, v in sorted(dict(rows[0].items()).items())}
        for key, exp in expected.items():
            got = row.get(key)
            assert got == exp, f"[{case_id}] {key}: expected {exp!r}, got {got!r}"
