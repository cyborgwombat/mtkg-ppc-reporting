"""
Export segmentation logic artifacts from dbt/models/marts/gads_mcc.sql.

Outputs:
  artifacts/segmentation_logic.sql  – raw SQL snippet for segmentation dimensions (recommended)
  artifacts/dimension_logic.md      – humanized markdown (optional; best-effort)

Run standalone:
  python scripts/export_dimension_logic.py
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SQL_FILE = ROOT / "dbt" / "models" / "marts" / "gads_mcc.sql"
ARTIFACTS_DIR = ROOT / "artifacts"

# Ordered list – controls output order in the docs.
DIMENSIONS = [
    "Seg_T2",
    "Seg_T1",
    "Seg_Camp_Type",
    "Seg_COU",
    "Seg_is_SPZ",
    "SSE_COM",
    "Seg_List",
    "Seg_Match",
    "SSE_COMGroup",
    "Seg_COM2LType",
    "SVI_1",
    "SVI_2",
]

# Human-readable label shown in the markdown header for each dimension.
DIM_LABELS: dict[str, str] = {
    "Seg_T2":        "Seg_T2 — Campaign type prefix (first 3 chars)",
    "Seg_T1":        "Seg_T1 — Campaign intent tier",
    "Seg_Camp_Type": "Seg_Camp_Type — Campaign channel type",
    "Seg_COU":       "Seg_COU — Country",
    "Seg_is_SPZ":    "Seg_is_SPZ — SPZ flag ('SPZ' / '-')",
    "SSE_COM":       "SSE_COM — COM brand code",
    "Seg_List":      "Seg_List — Audience list tier",
    "Seg_Match":     "Seg_Match — Match type",
    "SSE_COMGroup":  "SSE_COMGroup — COM brand group",
    "Seg_COM2LType": "Seg_COM2LType — COM 2L ad-group type",
    "SVI_1":         "SVI_1 — Segment value index 1",
    "SVI_2":         "SVI_2 — Segment value index 2",
}


# ---------------------------------------------------------------------------
# Condition humaniser
# ---------------------------------------------------------------------------

def _ws(s: str) -> str:
    """Collapse all whitespace to single spaces."""
    return " ".join(s.split())


def _humanize_condition(raw: str) -> str:
    c = _ws(raw)

    # REGEXP_CONTAINS(UPPER(x.field), r'PAT') → field contains 'PAT'
    c = re.sub(
        r"REGEXP_CONTAINS\(UPPER\(\w+\.(campaign_name|ad_group_name)\),\s*r'([^']+)'\)",
        lambda m: f"{m.group(1)} contains '{m.group(2)}'",
        c,
    )
    # REGEXP_CONTAINS(x.field, r'PAT') → field contains 'PAT'
    c = re.sub(
        r"REGEXP_CONTAINS\(\w+\.(campaign_name|ad_group_name),\s*r'([^']+)'\)",
        lambda m: f"{m.group(1)} contains '{m.group(2)}'",
        c,
    )

    # SUBSTR(x.field, start, len) = 'VAL' → field[start:start+len] = 'VAL'
    c = re.sub(
        r"SUBSTR\(\w+\.(campaign_name|ad_group_name),\s*(\d+),\s*(\d+)\)\s*=\s*'([^']+)'",
        lambda m: f"{m.group(1)} chars {m.group(2)}-{int(m.group(2))+int(m.group(3))-1} = '{m.group(4)}'",
        c,
    )
    # SUBSTR(x.field, start, len) IN ('A', 'B')
    c = re.sub(
        r"SUBSTR\(\w+\.(campaign_name|ad_group_name),\s*(\d+),\s*(\d+)\)\s*IN\s*\(([^)]+)\)",
        lambda m: f"{m.group(1)} chars {m.group(2)}-{int(m.group(2))+int(m.group(3))-1} in ({m.group(4)})",
        c,
    )

    # b.DimName = 'X' → DimName = 'X'
    c = re.sub(r"\bb\.(\w+)", r"\1", c)

    return c


def _humanize_value(raw: str) -> str:
    v = _ws(raw).strip()
    # Bare quoted string → strip quotes
    if re.fullmatch(r"'[^']*'", v):
        return v[1:-1]
    if v.upper() == "NULL":
        return "NULL"
    # CONCAT(...) → keep readable
    v = re.sub(r"\bb\.(\w+)", r"\1", v)
    # SUBSTR(b.field, ...) → shorten
    v = re.sub(
        r"SUBSTR\(\w+\.(ad_group_name|campaign_name),\s*(-?\d+)(?:,\s*\d+)?\)",
        lambda m: f"{m.group(1)}[{m.group(2)}:]",
        v,
    )
    return v


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

Rule = tuple[int, str, str]  # (priority, condition, value)


def _parse_case(block: str) -> list[Rule]:
    """Extract WHEN/THEN/ELSE rules from a CASE block string."""
    rules: list[Rule] = []
    # Each WHEN clause ends just before the next WHEN, ELSE, or END.
    when_re = re.compile(
        r"WHEN\s+((?:(?!THEN\s).)+?)\s+THEN\s+((?:(?!WHEN\b|ELSE\b|END\b).)+)",
        re.DOTALL | re.IGNORECASE,
    )
    else_re = re.compile(r"ELSE\s+((?:(?!END\b).)+)", re.DOTALL | re.IGNORECASE)

    for i, m in enumerate(when_re.finditer(block), start=1):
        cond = _humanize_condition(m.group(1))
        val = _humanize_value(m.group(2))
        rules.append((i, cond, val))

    else_m = else_re.search(block)
    if else_m:
        rules.append((len(rules) + 1, "(else)", _humanize_value(else_m.group(1))))

    return rules


def _parse_if(true_expr: str, false_expr: str, cond: str) -> list[Rule]:
    return [
        (1, _humanize_condition(cond), _humanize_value(true_expr)),
        (2, "(else)", _humanize_value(false_expr)),
    ]


def extract_all(sql: str) -> dict[str, list[Rule]]:
    seg_sql = extract_segmentation_sql(sql)

    def _extract_case_for_dim(seg: str, dim_name: str) -> str | None:
        """Extract the CASE...END block that feeds `AS <dim_name>`."""
        # Find the last "AS <dim>" occurrence in the segmentation SELECT list.
        as_re = re.compile(rf"\bAS\s+{re.escape(dim_name)}\b", re.IGNORECASE)
        as_ms = list(as_re.finditer(seg))
        if not as_ms:
            return None
        as_m = as_ms[-1]

        # Find nearest preceding CASE before the AS anchor.
        head = seg[: as_m.start()]
        case_re = re.compile(r"\bCASE\b", re.IGNORECASE)
        case_ms = list(case_re.finditer(head))
        if not case_ms:
            return None
        start = case_ms[-1].start()

        # Walk forward from that CASE to find its matching END using a CASE/END stack.
        token_re = re.compile(r"\b(CASE|END)\b", re.IGNORECASE)
        depth = 0
        end_pos: int | None = None
        for tm in token_re.finditer(seg[start:]):
            tok = tm.group(1).upper()
            if tok == "CASE":
                depth += 1
            else:  # END
                depth -= 1
                if depth == 0:
                    end_pos = start + tm.end()
                    break
        if end_pos is None:
            return None
        return seg[start:end_pos]

    result: dict[str, list[Rule]] = {}

    for dim in DIMENSIONS:
        # 1) Prefer CASE ... END AS dim (exact block via stack)
        case_block = _extract_case_for_dim(seg_sql, dim)
        if case_block:
            result[dim] = _parse_case(case_block)
            continue

        esc = re.escape(dim)

        # 2) IF(cond, true, false) AS dim  (single-line or short multiline)
        if_pat = re.compile(
            rf"IF\s*\(\s*(.+?)\s*,\s*(.+?)\s*,\s*(.+?)\s*\)\s*AS\s+{esc}\b",
            re.DOTALL | re.IGNORECASE,
        )
        if_ms = list(if_pat.finditer(seg_sql))
        if if_ms:
            m = if_ms[-1]
            result[dim] = _parse_if(m.group(2), m.group(3), m.group(1))
            continue

        # 3) Simple scalar expression AS dim (e.g. SUBSTR)
        substr_pat = re.compile(
            rf"(SUBSTR\([^)]+\))\s+AS\s+{esc}\b",
            re.DOTALL | re.IGNORECASE,
        )
        substr_ms = list(substr_pat.finditer(seg_sql))
        if substr_ms:
            m = substr_ms[-1]
            expr = _ws(m.group(1))
            expr = re.sub(
                r"SUBSTR\(\w+\.campaign_name,\s*(\d+),\s*(\d+)\)",
                lambda mm: f"campaign_name chars 1-{mm.group(2)}",
                expr,
            )
            result[dim] = [(1, "(always)", expr)]
            continue

        # 4) Fallback: any single expression AS dim (keep as-is)
        fb_pat = re.compile(
            rf"([A-Z0-9_().,'\s-]+?)\s+AS\s+{esc}\b",
            re.IGNORECASE,
        )
        fb_ms = list(fb_pat.finditer(seg_sql))
        if fb_ms:
            m = fb_ms[-1]
            result[dim] = [(1, "(always)", _ws(m.group(1)))]
            continue

    return result


def extract_segmentation_sql(sql: str) -> str:
    """
    Return the raw SQL snippet that defines segmentation dimensions.

    This is intentionally "dumb" string slicing (not SQL parsing) and is meant
    to be a reliable artifact you can Ctrl+F for `AS Seg_Match`, etc.
    """
    low = sql.lower()
    seg_start = low.find("segmentation logic begins")
    if seg_start == -1:
        return sql

    seg = sql[seg_start:]
    low_seg = seg.lower()

    # Trim after the first "from enriched as e" which marks the end of the select-list.
    end_idx = low_seg.find("from enriched as e")
    if end_idx != -1:
        seg = seg[:end_idx]

    return seg.strip() + "\n"


# ---------------------------------------------------------------------------
# Writers
# ---------------------------------------------------------------------------

def write_markdown(rules_map: dict[str, list[Rule]], out: Path) -> None:
    lines: list[str] = [
        "# Dimension Logic Reference",
        "",
        f"_Auto-generated from `{SQL_FILE.relative_to(ROOT).as_posix()}`_",
        "",
    ]

    for dim in DIMENSIONS:
        rules = rules_map.get(dim)
        if not rules:
            continue
        label = DIM_LABELS.get(dim, dim)
        lines += [f"## {label}", ""]
        lines += ["| Priority | Condition | Value |", "|---|---|---|"]
        for pri, cond, val in rules:
            # Escape pipe chars inside cells
            cond_e = cond.replace("|", "\\|")
            val_e = val.replace("|", "\\|")
            lines.append(f"| {pri} | {cond_e} | {val_e} |")
        lines.append("")

    out.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def print_console(rules_map: dict[str, list[Rule]]) -> None:
    """Print a compact, readable summary of all dimension rules to stdout."""
    sep = "-" * 60
    print()
    print("=" * 60)
    print("  DIMENSION LOGIC REFERENCE")
    print("=" * 60)
    for dim in DIMENSIONS:
        rules = rules_map.get(dim, [])
        if not rules:
            continue
        label = DIM_LABELS.get(dim, dim)
        print(f"\n{label}")
        print(sep)
        for pri, cond, val in rules:
            marker = "IF  " if pri == 1 else ("ELIF" if cond != "(else)" else "ELSE")
            cond_display = f"  {cond}" if cond != "(else)" else ""
            print(f"  {marker}{cond_display}  →  {val}")
    print()


def main() -> None:
    parser = argparse.ArgumentParser(description="Export dimension logic reference (markdown).")
    parser.add_argument(
        "--write-md",
        action="store_true",
        help="Also write artifacts/dimension_logic.md (best-effort; may lag behind SQL changes).",
    )
    parser.add_argument(
        "--debug-out",
        type=Path,
        default=None,
        help="Optional path to write debug info about extracted blocks.",
    )
    args = parser.parse_args()

    sql = SQL_FILE.read_text(encoding="utf-8")
    rules_map = extract_all(sql)
    seg_sql = extract_segmentation_sql(sql)

    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    raw_out = ARTIFACTS_DIR / "segmentation_logic.sql"

    raw_out.write_text(seg_sql, encoding="utf-8")

    print(f"Segmentation SQL snippet written -> {raw_out}")

    if args.write_md:
        md_out = ARTIFACTS_DIR / "dimension_logic.md"
        write_markdown(rules_map, md_out)
        # Avoid Unicode arrows; Windows default console encoding can be cp1252.
        print(f"Dimension logic reference updated -> {md_out}")

    if args.debug_out:
        args.debug_out.parent.mkdir(parents=True, exist_ok=True)
        # Provide just enough context to diagnose parsing mismatches quickly.
        seg_marker_idx = sql.lower().find("segmentation logic begins")
        seg_snip = sql[seg_marker_idx : seg_marker_idx + 4000] if seg_marker_idx != -1 else sql[:4000]
        args.debug_out.write_text(
            "=== SOURCE SQL FILE ===\n"
            + str(SQL_FILE)
            + "\n\n=== SEGMENTATION SNIPPET (first 4000 chars) ===\n"
            + seg_snip
            + "\n\n=== GENERATED MARKDOWN (full) ===\n"
            + ((ARTIFACTS_DIR / "dimension_logic.md").read_text(encoding="utf-8") if args.write_md else "(md not written)\n"),
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
