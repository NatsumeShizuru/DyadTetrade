param(
    [switch]$SkipMiniQmt
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
$ruff = Join-Path $root ".venv\Scripts\ruff.exe"
$mypy = Join-Path $root ".venv\Scripts\mypy.exe"
$pytest = Join-Path $root ".venv\Scripts\pytest.exe"
$alembic = Join-Path $root ".venv\Scripts\alembic.exe"
$npm = (Get-Command npm.cmd -ErrorAction Stop).Source
$checkId = "check-{0}-{1}" -f (Get-Date -Format "yyyyMMdd-HHmmss"), $PID
$checkRoot = Join-Path $root "data\runtime-checks\$checkId"
$checkDatabase = Join-Path $checkRoot "dyadtetrade-test.db"
$checkDatabaseUrlPath = $checkDatabase.Replace([char]92, [char]47)
New-Item -ItemType Directory -Path $checkRoot -Force | Out-Null
$env:DYADTETRADE_ENABLE_LIVE_TRADING = "false"
$env:DYADTETRADE_ENABLE_QMT_LIVE_TRADING = "false"
$env:DYADTETRADE_ENABLE_QMT_SIM_TRADING = "false"
$env:DYADTETRADE_ENABLE_REALTIME_COMPUTE = "false"
$env:DYADTETRADE_EXECUTION_MODE = "disabled"
$env:DYADTETRADE_SQLITE_URL = "sqlite+aiosqlite:///$checkDatabaseUrlPath"
$env:DYADTETRADE_DUCKDB_PATH = Join-Path $checkRoot "research-test.duckdb"
$env:DYADTETRADE_DATA_ROOT = Join-Path $checkRoot "data"
$env:DYADTETRADE_USER_STRATEGIES_PATH = Join-Path $checkRoot "user-strategies"
$env:PYTHONUTF8 = "1"

function Invoke-Checked {
    param([string]$Name, [scriptblock]$Command)
    Write-Host "[check] $Name" -ForegroundColor Cyan
    & $Command
    if ($LASTEXITCODE -ne 0) {
        throw "$Name failed with exit code $LASTEXITCODE"
    }
}

Set-Location -LiteralPath $root
Invoke-Checked "environment" { & $python scripts\check_environment.py --profile dev }
Invoke-Checked "pip check" { & $python -m pip check }
Invoke-Checked "empty database migration" { & $alembic upgrade head }
Invoke-Checked "database migration diff" { & $alembic check }
Invoke-Checked "ruff" { & $ruff check . }
Invoke-Checked "ruff format" { & $ruff format --check . }
Invoke-Checked "strict mypy" { & $mypy }
Invoke-Checked "trading dependency boundary" { & $python scripts\check_trading_imports.py }
Invoke-Checked "OpenAPI and TypeScript" { & $python scripts\generate_openapi_types.py --check }
Invoke-Checked "in-memory Paper ledger" { & $python examples\paper_demo.py }
Invoke-Checked "pytest and coverage" {
    & $pytest --cov=dyadtetrade --cov-report=term --cov-report=xml:reports\coverage.xml --cov-fail-under=75
}

Push-Location frontend
try {
    Invoke-Checked "frontend tests" { & $npm test }
    Invoke-Checked "frontend eslint" { & $npm run lint }
    Invoke-Checked "frontend production build" { & $npm run build }
}
finally {
    Pop-Location
}

Invoke-Checked "live-trading fail-closed" {
    & $python -c "from dyadtetrade.core.config import get_settings; assert get_settings().enable_live_trading is False"
}

if (-not $SkipMiniQmt) {
    Invoke-Checked "miniQMT read-only data status" {
        & $python -m dyadtetrade.data.cli doctor
    }
}

Invoke-Checked "loopback readiness" { & $python scripts\check_api.py }

Write-Host "All DyadTetrade checks passed with live trading disabled." -ForegroundColor Green
