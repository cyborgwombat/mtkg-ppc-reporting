from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from google.api_core import exceptions as gcp_exceptions
from google.cloud import bigquery


MANAGED_VIEW_FQN = "reporting-446813.marketing_analytics.gads_mcc"
ALLOWLIST_READ_PREFIXES = (
    "reporting-446813.google_ads_mcc.ads_",
    "271607842584.google_ads_mcc.p_ads_",
    "reporting-446813.marketing_analytics.gads_mcc",
)


@dataclass(frozen=True)
class InvariantResult:
    path: str
    violations: int


def _retryable(exc: Exception) -> bool:
    if isinstance(exc, (gcp_exceptions.TooManyRequests, gcp_exceptions.ServiceUnavailable)):
        return True
    if isinstance(exc, gcp_exceptions.InternalServerError):
        return True
    return False


def _run_query_with_retries(
    client: bigquery.Client, sql: str, *, dry_run: bool, maximum_bytes_billed: int
) -> bigquery.table.RowIterator | None:
    delay_s = 1.0
    last_exc: Exception | None = None

    for attempt in range(1, 8):
        try:
            job_config = bigquery.QueryJobConfig(
                dry_run=dry_run,
                use_query_cache=not dry_run,
                maximum_bytes_billed=maximum_bytes_billed,
            )
            job = client.query(sql, job_config=job_config)
            if dry_run:
                return None
            return job.result(timeout=600)
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if not _retryable(exc) or attempt == 7:
                raise
            time.sleep(delay_s)
            delay_s *= 2

    raise RuntimeError(f"Unexpected retry loop exit: {last_exc}")


def _read_manifest_node_compiled_sql(manifest_path: Path, node_id: str) -> str:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    node = manifest["nodes"].get(node_id)
    if not node:
        raise KeyError(f"Node not found in manifest: {node_id}")

    compiled = node.get("compiled_code") or node.get("compiled_sql")
    if not compiled or not isinstance(compiled, str):
        raise ValueError(f"Compiled SQL missing for node: {node_id}")
    return compiled.strip().rstrip(";")


def _wrap_as_create_or_replace_view(select_sql: str) -> str:
    return f"CREATE OR REPLACE VIEW `{MANAGED_VIEW_FQN}` AS\n{select_sql}"


def _ensure_only_allowlisted_objects_are_mentioned(sql: str) -> None:
    # Lightweight guard: if a fully-qualified name appears, it must start with an allowlisted prefix.
    # This does not attempt full SQL parsing; it is an additional safety net.
    # NOTE: Keep the heuristic strict to avoid false positives on things like:
    # - "e.g." in comments
    # - ad_group_name examples containing dots/pipes
    # We only treat tokens that look like <project>.<dataset>.<object>.
    import re

    fq_re = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_]+\.[A-Za-z0-9_]+$")

    tokens: list[str] = []
    for raw in sql.replace("`", " ").replace("\n", " ").split():
        cleaned = raw.strip(",);")
        if fq_re.match(cleaned):
            tokens.append(cleaned)

    offenders = sorted(
        {t for t in tokens if not any(t.startswith(prefix) for prefix in ALLOWLIST_READ_PREFIXES)}
    )
    if offenders:
        raise RuntimeError(
            "WARNING: BigQuery allowlist not followed. Proposed object(s) are outside the approved allowlist.\n"
            + "\n".join(offenders)
        )


def _iter_sql_files(dir_path: Path) -> Iterable[Path]:
    for p in sorted(dir_path.glob("*.sql")):
        if p.is_file():
            yield p


def apply_view_and_run_invariants(
    *,
    manifest_path: Path,
    package_name: str,
    invariants_dir: Path,
    project: str,
    dry_run: bool,
    maximum_bytes_billed: int,
) -> list[InvariantResult]:
    node_id = f"model.{package_name}.gads_mcc"
    compiled_select = _read_manifest_node_compiled_sql(manifest_path, node_id=node_id)
    ddl = _wrap_as_create_or_replace_view(compiled_select)

    _ensure_only_allowlisted_objects_are_mentioned(compiled_select)

    client = bigquery.Client(project=project)

    # Apply managed view (the only write target we allow).
    _run_query_with_retries(client, ddl, dry_run=dry_run, maximum_bytes_billed=maximum_bytes_billed)

    results: list[InvariantResult] = []
    for sql_path in _iter_sql_files(invariants_dir):
        sql = sql_path.read_text(encoding="utf-8")
        _ensure_only_allowlisted_objects_are_mentioned(sql)
        rows = _run_query_with_retries(
            client, sql, dry_run=dry_run, maximum_bytes_billed=maximum_bytes_billed
        )
        if dry_run:
            results.append(InvariantResult(path=str(sql_path), violations=0))
            continue

        first = next(iter(rows), None)  # type: ignore[arg-type]
        if first is None:
            raise RuntimeError(f"Invariant returned no rows: {sql_path}")
        violations = int(first["violations"])
        results.append(InvariantResult(path=str(sql_path), violations=violations))

    return results


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compile/apply managed gads_mcc view and run read-only invariants."
    )
    parser.add_argument(
        "--project",
        default=os.getenv("DBT_PROJECT_ID")
        or os.getenv("GOOGLE_CLOUD_PROJECT")
        or os.getenv("GCLOUD_PROJECT")
        or "",
        help="BigQuery billing project (default: DBT_PROJECT_ID/GOOGLE_CLOUD_PROJECT/GCLOUD_PROJECT)",
    )
    parser.add_argument(
        "--manifest-path",
        default=str(Path("dbt") / "target" / "manifest.json"),
        help="Path to dbt manifest.json (default: dbt/target/manifest.json)",
    )
    parser.add_argument(
        "--package-name",
        default=os.getenv("DBT_PACKAGE_NAME", "example_dbt"),
        help="dbt package name (default: env DBT_PACKAGE_NAME or 'example_dbt')",
    )
    parser.add_argument(
        "--invariants-dir",
        default=str(Path("dbt") / "invariants"),
        help="Directory containing invariant SQL files (default: dbt/invariants)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Dry-run BigQuery queries only")
    parser.add_argument(
        "--maximum-bytes-billed",
        type=int,
        default=10**9,
        help="Max bytes billed safety cap (default: 1GB)",
    )
    args = parser.parse_args()
    if not args.project:
        print(
            "Missing BigQuery project. Set DBT_PROJECT_ID (recommended) or pass --project.",
            file=sys.stderr,
        )
        return 2

    manifest_path = Path(args.manifest_path)
    invariants_dir = Path(args.invariants_dir)
    if not manifest_path.exists():
        print(f"manifest.json not found: {manifest_path}", file=sys.stderr)
        return 2
    if not invariants_dir.exists():
        print(f"invariants dir not found: {invariants_dir}", file=sys.stderr)
        return 2

    results = apply_view_and_run_invariants(
        manifest_path=manifest_path,
        package_name=args.package_name,
        invariants_dir=invariants_dir,
        project=str(args.project),
        dry_run=bool(args.dry_run),
        maximum_bytes_billed=int(args.maximum_bytes_billed),
    )

    failed = [r for r in results if r.violations != 0]
    for r in results:
        print(f"{r.violations}\t{r.path}")

    if failed:
        print("\nInvariant failures:", file=sys.stderr)
        for r in failed:
            print(f"- {r.path}: violations={r.violations}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

