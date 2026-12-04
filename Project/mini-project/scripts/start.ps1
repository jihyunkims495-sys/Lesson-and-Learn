param([int]$Port = 8015)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
$env:UV_CACHE_DIR = Join-Path $PWD '.uv-cache'
$env:PYTHONUTF8 = '1'
uv sync --frozen
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
docker compose --env-file .env.local up -d --wait postgres
if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL startup failed.' }
uv run --no-sync python -m app --port $Port
