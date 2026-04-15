# Compile dbt, replace marketing_analytics.gads_mcc, run invariants.
# - Picks a Python that works with dbt-core (3.9–3.13; avoids 3.14+ mashumaro issues).
# - Prefers repo .venv; can create/repair it via py -3.12 / py -3.11 unless -NoBootstrap.
# - Resolves dbt from that same Python (ignores a random dbt on PATH).
# - If execution policy blocks .ps1, use: scripts\run_gads_mcc.cmd
# - After a successful deploy, refreshes tests/fixtures/gads_mcc_reference.json and runs pytest (use -SkipReferenceFixture to opt out)

param(
  [Parameter(Mandatory = $false)]
  [string]$ProjectId = "reporting-446813",

  # Skip auto-creation/repair of .venv; use py -3.12/-3.11 or an existing compatible interpreter only
  [switch]$NoBootstrap,

  # Skip preview gate (by default we preview changes and require approval if reference campaigns would change)
  [switch]$SkipPreview,

  # Automatically approve applying view even if preview finds changes (non-interactive)
  [switch]$AutoApprove,

  # Do not refresh tests/fixtures/gads_mcc_reference.json or run pytest after deploy
  [switch]$SkipReferenceFixture,

  # Skip exporting artifacts/gads_mcc_reference_table.csv (defaults to export on every QA run)
  [switch]$SkipReferenceTableExport,

  # Print live view stats (NULL counts etc.) and optionally export a local sample CSV.
  [switch]$InspectView,

  # When -InspectView is set, also export a local sample (default 5k rows) to artifacts/csv/gads_mcc_sample.csv
  [switch]$InspectViewExportSample
)

$ErrorActionPreference = "Stop"

function Get-VenvPythonPath {
  param([string]$RepoRoot)
  if ($env:OS -like '*Windows*') {
    return (Join-Path $RepoRoot ".venv\Scripts\python.exe")
  }
  return (Join-Path $RepoRoot ".venv/bin/python")
}

function Get-PythonVersion {
  param([string]$PythonExe)
  if (-not $PythonExe -or -not (Test-Path $PythonExe)) {
    return $null
  }
  $raw = & $PythonExe -c "import sys; print(sys.version_info[0], sys.version_info[1])" 2>$null
  if (-not $raw) {
    return $null
  }
  $parts = "$raw".Trim() -split '\s+'
  if ($parts.Count -lt 2) {
    return $null
  }
  return @{
    Major = [int]$parts[0]
    Minor = [int]$parts[1]
  }
}

function Test-PythonOkForDbt {
  param($Ver)
  if (-not $Ver) {
    return $false
  }
  # dbt-core is not reliable on Python 3.14+ (mashumaro / UnserializableField)
  if ($Ver.Major -eq 3 -and $Ver.Minor -lt 14) {
    return $true
  }
  return $false
}

function Get-PythonFromPyLauncher {
  param([string]$VersionArg)
  if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
    return $null
  }
  $out = (& py $VersionArg -c "import sys; print(sys.executable)" 2>$null).Trim()
  if ($out -and (Test-Path $out)) {
    return $out
  }
  return $null
}

function Get-AnyPathPython {
  foreach ($name in @('python', 'python3')) {
    $c = Get-Command $name -ErrorAction SilentlyContinue
    if ($c) {
      return $c.Source
    }
  }
  $py = Get-Command py -ErrorAction SilentlyContinue
  if ($py) {
    $out = (& py -c "import sys; print(sys.executable)" 2>$null).Trim()
    if ($out -and (Test-Path $out)) {
      return $out
    }
  }
  return $null
}

function Get-DbtExecutableForPython {
  param([string]$PythonExe)
  if (-not $PythonExe -or -not (Test-Path $PythonExe)) {
    return $null
  }

  $rawScripts = & $PythonExe -c "import sysconfig; print(sysconfig.get_path('scripts'))" 2>$null
  $scriptsPath = if ($null -ne $rawScripts) { "$rawScripts".Trim() } else { "" }
  if ($scriptsPath) {
    $dbtName = if ($env:OS -like '*Windows*') { "dbt.exe" } else { "dbt" }
    $fromSysconfig = Join-Path $scriptsPath $dbtName
    if (Test-Path $fromSysconfig) {
      return $fromSysconfig
    }
  }

  $parent = Split-Path $PythonExe -Parent
  foreach ($rel in @("dbt.exe", "Scripts\dbt.exe", "dbt")) {
    $candidate = Join-Path $parent $rel
    if (Test-Path $candidate) {
      return $candidate
    }
  }

  return $null
}

function Install-RequirementsIntoPython {
  param([string]$PythonExe, [string]$RequirementsPath)
  Write-Host "Installing dependencies: $RequirementsPath"
  & $PythonExe -m pip install -U pip 2>$null
  & $PythonExe -m pip install -r $RequirementsPath
  if (-not $?) {
    Write-Error "pip install failed."
  }
}

function Ensure-CompatiblePython {
  param(
    [string]$RepoRoot,
    [bool]$AllowBootstrap
  )

  $venvPy = Get-VenvPythonPath -RepoRoot $RepoRoot
  $req = Join-Path $RepoRoot "requirements.txt"

  if (Test-Path $venvPy) {
    $ver = Get-PythonVersion -PythonExe $venvPy
    if (Test-PythonOkForDbt -Ver $ver) {
      Write-Host "Using repo venv Python: $venvPy ($($ver.Major).$($ver.Minor))"
      return $venvPy
    }
    if (-not $AllowBootstrap) {
      Write-Error "Existing .venv uses Python $($ver.Major).$($ver.Minor), which dbt does not support here. Delete the .venv folder or re-run without -NoBootstrap."
    }
    Write-Host "Replacing .venv (Python $($ver.Major).$($ver.Minor) is not compatible with dbt-core; need < 3.14)..."
    Remove-Item (Join-Path $RepoRoot ".venv") -Recurse -Force
  }

  $py312 = Get-PythonFromPyLauncher -VersionArg "-3.12"
  $py311 = Get-PythonFromPyLauncher -VersionArg "-3.11"
  $bootstrapBase = if ($py312) { $py312 } elseif ($py311) { $py311 } else { $null }

  if ($bootstrapBase) {
    if ($AllowBootstrap) {
      Write-Host "Creating .venv with a dbt-compatible Python..."
      if ($py312) {
        & py "-3.12" -m venv (Join-Path $RepoRoot ".venv")
      } else {
        & py "-3.11" -m venv (Join-Path $RepoRoot ".venv")
      }
      if (-not $?) {
        Write-Error "python -m venv failed."
      }
      if (-not (Test-Path $venvPy)) {
        Write-Error "Expected venv python at $venvPy but it is missing."
      }
      Install-RequirementsIntoPython -PythonExe $venvPy -RequirementsPath $req
      Write-Host "Using repo venv Python: $venvPy"
      return $venvPy
    }
    Write-Host "Using py launcher Python (no .venv; -NoBootstrap): $bootstrapBase"
    return $bootstrapBase
  }

  # Fall back: system Python if already < 3.14
  $fallback = Get-AnyPathPython
  if ($fallback) {
    $v = Get-PythonVersion -PythonExe $fallback
    if (Test-PythonOkForDbt -Ver $v) {
      if ($AllowBootstrap) {
        Write-Host "Creating .venv from system Python $($v.Major).$($v.Minor)..."
        & $fallback -m venv (Join-Path $RepoRoot ".venv")
        if (-not $?) {
          Write-Error "python -m venv failed."
        }
        if (-not (Test-Path $venvPy)) {
          Write-Error "Expected venv python at $venvPy but it is missing."
        }
        Install-RequirementsIntoPython -PythonExe $venvPy -RequirementsPath $req
        Write-Host "Using repo venv Python: $venvPy"
        return $venvPy
      }
      Write-Host "Using system Python (no .venv; -NoBootstrap): $fallback"
      return $fallback
    }
  }

  Write-Error @"
Could not find a dbt-compatible Python (< 3.14).

Install Python 3.12 (64-bit) from https://www.python.org/downloads/ and tick "Add python.exe to PATH" / install the py launcher.

Then re-run this script. It will create .venv and install requirements automatically.
"@
}

$repoRoot = Split-Path $PSScriptRoot -Parent
Set-Location $repoRoot

# dbt BigQuery auth: repo config/dbt_service_account.json, else DBT_SERVICE_ACCOUNT env, else OAuth (adc)
$serviceAccountPath = [System.IO.Path]::Combine($repoRoot, 'config', 'dbt_service_account.json')
if (Test-Path -LiteralPath $serviceAccountPath) {
  $env:DBT_SERVICE_ACCOUNT = $serviceAccountPath
  Write-Host "BigQuery (dbt): using service account file at config\dbt_service_account.json"
}
elseif ($env:DBT_SERVICE_ACCOUNT -and (Test-Path -LiteralPath $env:DBT_SERVICE_ACCOUNT)) {
  Write-Host "BigQuery (dbt): using DBT_SERVICE_ACCOUNT=$($env:DBT_SERVICE_ACCOUNT)"
}
elseif (-not $env:DBT_TARGET -or $env:DBT_TARGET -eq 'dev') {
  $env:DBT_TARGET = 'adc'
  Write-Host @"
BigQuery (dbt): no service account JSON found. Using profile target 'adc' (OAuth / Application Default Credentials).
  Place a key at: $serviceAccountPath
  Or run: gcloud auth application-default login
"@
}

$pythonForDbt = Ensure-CompatiblePython -RepoRoot $repoRoot -AllowBootstrap (-not $NoBootstrap)

$dbtExe = Get-DbtExecutableForPython -PythonExe $pythonForDbt
if (-not $dbtExe) {
  Write-Host "dbt not found in this environment; installing requirements..."
  $req = Join-Path $repoRoot "requirements.txt"
  Install-RequirementsIntoPython -PythonExe $pythonForDbt -RequirementsPath $req
  $dbtExe = Get-DbtExecutableForPython -PythonExe $pythonForDbt
}

if (-not $dbtExe) {
  Write-Error "dbt is still missing after pip install. Check requirements.txt includes dbt-bigquery."
}

Write-Host "Using dbt: $dbtExe"

Write-Host "Installing dbt package dependencies (dbt deps)..."
& $dbtExe deps --profiles-dir dbt/profiles --project-dir dbt
if (-not $?) {
  Write-Error "dbt deps failed (see errors above). Check network access and packages.yml."
}

Write-Host "Compiling dbt model gads_mcc..."
& $dbtExe compile --profiles-dir dbt/profiles --project-dir dbt --select gads_mcc
if (-not $?) {
  Write-Error @"
dbt compile failed (see errors above). The apply step needs dbt\target\manifest.json.
"@
}

$manifestPath = [System.IO.Path]::Combine($repoRoot, 'dbt', 'target', 'manifest.json')
if (-not (Test-Path -LiteralPath $manifestPath)) {
  Write-Error "Missing: $manifestPath - dbt compile did not produce a manifest."
}

# ---------------------------------------------------------------------------
# Preview gate: compare compiled model vs live view for reference campaigns.
# Always copies gads_mcc_preview_reference_table.csv to Downloads.
# If changes are detected, prints a summary and requires approval before apply.
# ---------------------------------------------------------------------------
if (-not $SkipPreview) {
  $artifactsDir = [System.IO.Path]::Combine($repoRoot, 'artifacts')
  New-Item -ItemType Directory -Force -Path $artifactsDir *> $null
  Write-Host "Previewing reference-campaign changes (no BigQuery writes)..."
  & $pythonForDbt scripts/preview_gads_mcc_reference_changes.py --manifest-path $manifestPath --project $ProjectId --artifacts-dir $artifactsDir
  $previewExit = $LASTEXITCODE
  if ($previewExit -eq 1) {
    Write-Error "Preview failed (see errors above)."
  }

  # Always copy the wide preview table (cur_* vs new_* side-by-side) to Downloads.
  $previewTable = [System.IO.Path]::Combine($artifactsDir, 'gads_mcc_preview_reference_table.csv')
  $downloadsDir = [System.IO.Path]::Combine($env:USERPROFILE, 'Downloads')
  if ((Test-Path -LiteralPath $previewTable) -and (Test-Path -LiteralPath $downloadsDir)) {
    $timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
    Copy-Item -LiteralPath $previewTable -Destination ([System.IO.Path]::Combine($downloadsDir, 'gads_mcc_preview_reference_table.csv')) -Force
    Copy-Item -LiteralPath $previewTable -Destination ([System.IO.Path]::Combine($downloadsDir, "gads_mcc_preview_reference_table_$timestamp.csv")) -Force
    Write-Host "Copied preview table to Downloads (gads_mcc_preview_reference_table.csv + timestamped)."
  }

  # Read the campaign-level changes CSV to count how many reference campaigns would change.
  $previewCsv = [System.IO.Path]::Combine($artifactsDir, 'gads_mcc_preview_campaign_changes.csv')
  if (Test-Path -LiteralPath $previewCsv) {
    $previewRows = Import-Csv $previewCsv
    $changedCount = @($previewRows).Count
    if ($changedCount -gt 0) {
      Write-Host ""
      Write-Host ("Preview: {0} reference campaign(s) would change." -f $changedCount)
      $previewRows |
        Select-Object -First 10 case_id, campaign_id, campaign_name, ad_group_id, changed_columns |
        Format-Table -AutoSize
      if ($changedCount -gt 10) {
        Write-Host ("(Showing first 10; see {0} for full list)" -f $previewCsv)
      }
      Write-Host "See artifacts/gads_mcc_preview_campaign_changes.md for a readable summary."
      Write-Host ""

      # Approval gate — must type YES to proceed to apply.
      if (-not $AutoApprove) {
        $ans = Read-Host "Apply the view to BigQuery? Type 'YES' to continue"
        if ($ans -ne "YES") {
          Write-Error "Aborted by user (preview changes not approved)."
        }
      }
    } else {
      Write-Host "Preview: no reference campaigns would change."
    }
  }
}

# ---------------------------------------------------------------------------
# Apply managed view + invariants.
# Only reached after approval (or no changes, or -SkipPreview / -AutoApprove).
# ---------------------------------------------------------------------------
Write-Host "Applying managed view + running invariants..."
$invariantsPath = [System.IO.Path]::Combine($repoRoot, 'dbt', 'invariants')
& $pythonForDbt scripts/run_gads_mcc_compile_apply_and_invariants.py --project $ProjectId --manifest-path $manifestPath --invariants-dir $invariantsPath
if (-not $?) {
  Write-Error "Apply or invariants failed (see errors above)."
}

# ---------------------------------------------------------------------------
# Dimension logic reference (always regenerate after apply).
# ---------------------------------------------------------------------------
Write-Host "Exporting segmentation logic snippet..."
& $pythonForDbt scripts/export_dimension_logic.py
if (-not $?) {
  Write-Warning "export_dimension_logic.py failed (non-fatal)."
}

# ---------------------------------------------------------------------------
# Post-deploy QA: refresh fixture, diff, export reference table, run pytest.
# ---------------------------------------------------------------------------
if (-not $SkipReferenceFixture) {
  Write-Host "Refreshing segmentation reference fixture + regression test..."
  $fixturePath = [System.IO.Path]::Combine($repoRoot, 'tests', 'fixtures', 'gads_mcc_reference.json')
  $artifactsDir = [System.IO.Path]::Combine($repoRoot, 'artifacts')
  New-Item -ItemType Directory -Force -Path $artifactsDir *> $null
  $beforeFixture = [System.IO.Path]::Combine($artifactsDir, 'gads_mcc_reference.before.json')
  if (Test-Path -LiteralPath $fixturePath) {
    Copy-Item -LiteralPath $fixturePath -Destination $beforeFixture -Force
  }

  & $pythonForDbt scripts/refresh_gads_mcc_reference_fixture.py --write
  if (-not $?) {
    Write-Error "refresh_gads_mcc_reference_fixture.py failed."
  }

  if (Test-Path -LiteralPath $beforeFixture) {
    & $pythonForDbt scripts/diff_gads_mcc_reference_fixture.py --before $beforeFixture --after $fixturePath
    if (-not $?) {
      Write-Error "diff_gads_mcc_reference_fixture.py failed."
    }

    # Verify: did reality match what the preview predicted?
    & $pythonForDbt scripts/verify_gads_mcc_deploy.py
    $verifyExit = $LASTEXITCODE
    if ($verifyExit -eq 2) {
      Write-Warning "Deploy verification found discrepancies. See artifacts/gads_mcc_deploy_verify.md"
    } elseif ($verifyExit -eq 1) {
      Write-Warning "Deploy verification script errored (non-fatal). See above."
    }
  }

  if (-not $SkipReferenceTableExport) {
    Write-Host "Exporting reference table (CSV)..."
    $tableCsv = [System.IO.Path]::Combine($artifactsDir, 'gads_mcc_reference_table.csv')
    $changesCsv = [System.IO.Path]::Combine($artifactsDir, 'gads_mcc_reference_campaign_changes.csv')
    if (Test-Path -LiteralPath $changesCsv) {
      & $pythonForDbt scripts/export_gads_mcc_reference_table.py --csv-out $tableCsv --changes-from $changesCsv
    } else {
      & $pythonForDbt scripts/export_gads_mcc_reference_table.py --csv-out $tableCsv
    }
    if (-not $?) {
      Write-Error "export_gads_mcc_reference_table.py failed."
    }

    # Mirror preview behavior: copy reference table export to Downloads (plain + timestamped).
    $downloadsDir = [System.IO.Path]::Combine($env:USERPROFILE, 'Downloads')
    if ((Test-Path -LiteralPath $tableCsv) -and (Test-Path -LiteralPath $downloadsDir)) {
      $timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
      Copy-Item -LiteralPath $tableCsv -Destination ([System.IO.Path]::Combine($downloadsDir, 'gads_mcc_reference_table.csv')) -Force
      Copy-Item -LiteralPath $tableCsv -Destination ([System.IO.Path]::Combine($downloadsDir, "gads_mcc_reference_table_$timestamp.csv")) -Force
      Write-Host "Copied reference table to Downloads (gads_mcc_reference_table.csv + timestamped)."
    }
  }

  if ($InspectView) {
    Write-Host "Inspecting managed view (read-only)..."
    $inspectArgs = @("--project", $ProjectId)
    if ($InspectViewExportSample) {
      $inspectArgs += @("--export-sample")
    }
    & $pythonForDbt scripts/inspect_gads_mcc_view.py @inspectArgs
    if (-not $?) {
      Write-Warning "inspect_gads_mcc_view.py failed (non-fatal)."
    }
  }

  # ---------------------------------------------------------------------------
  # Final run summary (shorthand of diff + deploy verify)
  # ---------------------------------------------------------------------------
  try {
    $diffCsv = [System.IO.Path]::Combine($artifactsDir, 'csv', 'gads_mcc_reference_diff.csv')
    if (Test-Path -LiteralPath $diffCsv) {
      $diffRows = Import-Csv $diffCsv
      $repins = @($diffRows | Where-Object { $_.change_type -eq 'filter_changed' }).Count
      $valueChanges = @($diffRows | Where-Object { $_.change_type -eq 'value_changed' }).Count

      if ($valueChanges -eq 0 -and $repins -eq 0) {
        Write-Host "Summary: no changes detected (no dimension changes; no fixture repins)."
      } elseif ($valueChanges -eq 0) {
        Write-Host ("Summary: no dimension changes; fixture repins: {0} case(s)." -f $repins)
      } elseif ($repins -eq 0) {
        Write-Host ("Summary: dimension changes: {0} cell(s); no fixture repins." -f $valueChanges)
      } else {
        Write-Host ("Summary: dimension changes: {0} cell(s); fixture repins: {1} case(s)." -f $valueChanges, $repins)
      }
    } else {
      Write-Host "Summary: no diff CSV found (skipped fixture refresh or diff)."
    }
  } catch {
    Write-Warning "Summary: failed to compute diff summary (non-fatal)."
  }

  # Ensure pytest exists in the same environment we're using for dbt/BQ.
  & $pythonForDbt -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('pytest') else 1)" *> $null
  if (-not $?) {
    Write-Host "pytest not found; installing..."
    & $pythonForDbt -m pip install pytest
    if (-not $?) {
      Write-Error "Failed to install pytest."
    }
  }
  & $pythonForDbt -m pytest tests/test_gads_mcc_reference.py -q
  if (-not $?) {
    Write-Error "tests/test_gads_mcc_reference.py failed."
  }
}
