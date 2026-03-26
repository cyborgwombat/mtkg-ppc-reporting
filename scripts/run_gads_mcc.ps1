param(
  [Parameter(Mandatory = $false)]
  [string]$ProjectId = "reporting-446813"
)

$ErrorActionPreference = "Stop"

Write-Host "Compiling dbt model gads_mcc..."
dbt compile --profiles-dir dbt/profiles --project-dir dbt --select gads_mcc

Write-Host "Applying managed view + running invariants..."
python scripts/run_gads_mcc_compile_apply_and_invariants.py --project $ProjectId --invariants-dir dbt/invariants

