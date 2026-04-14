"""
Parse dbt/models/marts/gads_mcc.sql and emit a human-readable dimension
logic reference.

Outputs:
  artifacts/dimension_logic.md   – one section per dimension, rules as table
  artifacts/dimension_logic.csv  – flat: dimension, priority, condition, value

Run standalone:
  python scripts/export_dimension_logic.py
"""
from __future__ import annotations

import csv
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
    "Seg_SPZ",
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
    "Seg_SPZ":       "Seg_SPZ — SPZ flag (1/0)",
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
    result: dict[str, list[Rule]] = {}

    for dim in DIMENSIONS:
        esc = re.escape(dim)

        # 1. CASE ... END AS dim
        # Find the END AS <dim> anchor first, then walk back to the LAST CASE
        # before it. This avoids accidentally capturing earlier CASE blocks
        # (e.g. CASE...ELSE 0...END in base_agg) when the regex spans the
        # whole file.
        end_m = re.search(rf"END\s+AS\s+{esc}\b", sql, re.IGNORECASE)
        if end_m:
            # Find the last CASE keyword that appears before this END
            last_case_m = None
            for cm in re.finditer(r"CASE\b", sql[: end_m.start()], re.IGNORECASE):
                last_case_m = cm
            if last_case_m:
                block = sql[last_case_m.start() : end_m.start()]
                result[dim] = _parse_case(block)
                continue

        # 2. IF(cond, true, false) AS dim  (single-line or short multiline)
        m = re.search(
            rf"IF\s*\(\s*(.+?)\s*,\s*(.+?)\s*,\s*(.+?)\s*\)\s*AS\s+{esc}\b",
            sql, re.DOTALL | re.IGNORECASE,
        )
        if m:
            result[dim] = _parse_if(m.group(2), m.group(3), m.group(1))
            continue

        # 3. Simple scalar expression AS dim (e.g. SUBSTR)
        m = re.search(
            rf"(SUBSTR\([^)]+\))\s+AS\s+{esc}\b",
            sql, re.DOTALL | re.IGNORECASE,
        )
        if m:
            expr = _ws(m.group(1))
            expr = re.sub(
                r"SUBSTR\(\w+\.campaign_name,\s*(\d+),\s*(\d+)\)",
                lambda mm: f"campaign_name chars 1-{mm.group(2)}",
                expr,
            )
            result[dim] = [(1, "(always)", expr)]
            continue

    return result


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


def write_csv(rules_map: dict[str, list[Rule]], out: Path) -> None:
    with out.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["dimension", "priority", "condition", "value"])
        for dim in DIMENSIONS:
            for pri, cond, val in rules_map.get(dim, []):
                w.writerow([dim, pri, cond, val])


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
    sql = SQL_FILE.read_text(encoding="utf-8")
    rules_map = extract_all(sql)

    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    md_out = ARTIFACTS_DIR / "dimension_logic.md"
    csv_out = ARTIFACTS_DIR / "dimension_logic.csv"

    write_markdown(rules_map, md_out)
    write_csv(rules_map, csv_out)

    print(f"Dimension logic reference updated → {md_out}")


if __name__ == "__main__":
    main()
