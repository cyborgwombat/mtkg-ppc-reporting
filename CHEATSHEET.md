# Cheat sheet — mtkg-ppc-reporting

Quick copy/paste commands for Windows PowerShell from repo root.

## Core workflow

- **Full run (recommended)**: compile → preview gate → apply view → invariants → QA exports → pytest

```powershell
.\scripts\run_gads_mcc.cmd
```

- **Skip preview gate**: apply even if preview would show changes

```powershell
.\scripts\run_gads_mcc.cmd -SkipPreview
```

- **Auto-approve preview changes**: non-interactive apply when preview finds changes

```powershell
.\scripts\run_gads_mcc.cmd -AutoApprove
```

- **Deploy only**: skip fixture refresh, exports, and pytest

```powershell
.\scripts\run_gads_mcc.cmd -SkipReferenceFixture
```

## Inspect (stay in IDE; read-only)

- **View stats**: row count + NULL counts for key dimensions (no BigQuery writes)

```powershell
.\scripts\run_gads_mcc.cmd -InspectView
```

- **View stats + local sample CSV**: writes `artifacts/csv/gads_mcc_sample.csv` (default 5k rows)

```powershell
.\scripts\run_gads_mcc.cmd -InspectView -InspectViewExportSample
```

- **Run inspector without deploying**

```powershell
.\.venv\Scripts\python.exe .\scripts\inspect_gads_mcc_view.py
```

- **Fastest workflow: check `Seg_COU` NULL count (no deploy)**

```powershell
.\.venv\Scripts\python.exe .\scripts\inspect_gads_mcc_view.py --only Seg_COU
```

- **Fastest workflow: show example rows where `Seg_COU` is NULL (no deploy)**

```powershell
.\.venv\Scripts\python.exe .\scripts\inspect_gads_mcc_view.py --examples-null Seg_COU --examples-limit 20
```

## Outputs (where to look)

- **Downloads**: convenience copies of the wide CSVs (preview + post-deploy reference table).
- **`artifacts/`**: human-readable `.md` reports + `gads_mcc_reference.before.json`.
- **`artifacts/csv/`**: the “noisy” CSV artifacts (preview/diff/reference exports).

