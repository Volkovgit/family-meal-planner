# Браузерный e2e на Windows: зависимости, Chromium, отчёт с скриншотами.
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Push-Location $Root
try {
    uv sync --frozen --group e2e
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    uv run playwright install chromium
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    New-Item -ItemType Directory -Force -Path "reports/e2e", "test-results" | Out-Null

    $pytestArgs = @(
        "-m", "e2e", "tests/e2e",
        "-o", "addopts=",
        "--browser", "chromium",
        "--screenshot=only-on-failure",
        "--full-page-screenshot",
        "--tracing=retain-on-failure",
        "--output=test-results",
        "--html=reports/e2e/report.html"
    )
    uv run pytest @pytestArgs
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
