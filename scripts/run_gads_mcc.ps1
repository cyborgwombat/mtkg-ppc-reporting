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

  # Do not refresh tests/fixtures/gads_mcc_reference.json or run pytest after deploy
  [switch]$SkipReferenceFixture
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

Write-Host "Applying managed view + running invariants..."
$invariantsPath = [System.IO.Path]::Combine($repoRoot, 'dbt', 'invariants')
& $pythonForDbt scripts/run_gads_mcc_compile_apply_and_invariants.py --project $ProjectId --manifest-path $manifestPath --invariants-dir $invariantsPath
if (-not $?) {
  Write-Error "Apply or invariants failed (see errors above)."
}

if (-not $SkipReferenceFixture) {
  Write-Host "Refreshing segmentation reference fixture + regression test..."
  & $pythonForDbt scripts/refresh_gads_mcc_reference_fixture.py --write
  if (-not $?) {
    Write-Error "refresh_gads_mcc_reference_fixture.py failed."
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
