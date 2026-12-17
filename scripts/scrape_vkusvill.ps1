<#
.SYNOPSIS
    Один мягкий шаг сбора рецептов ВкусВилл (без циклов и повторов).

.DESCRIPTION
    Запускает ровно одну порцию: `uv run --no-sync python -m tools.vkusvill scrape
    --limit 10 --delay 10 --out data/vkusvill`, печатает итог из index.json
    (recipes_written, run.failed) и завершается.

    Скрипт НЕ повторяет попытки при ненулевом коде выхода и НЕ содержит циклов:
    код 2 означает блокировку источника — нужно остановиться и подождать
    (см. docs/vkusvill-scrape-runbook.md, раздел «Что делать при блокировке»).

    Для регулярного запуска — Windows Task Scheduler, пример в runbook.
#>

$ErrorActionPreference = "Stop"

# Нативный код выхода (например, 2 при блокировке) не должен превращаться
# в исключение PowerShell 7 — скрипт обязан просто сообщить код и выйти.
if (Test-Path variable:PSNativeCommandUseErrorActionPreference) {
    $PSNativeCommandUseErrorActionPreference = $false
}

# Рабочий каталог — корень репозитория, чтобы относительный --out попал в него.
$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $repoRoot
Write-Host "Рабочий каталог: $repoRoot"

$outDir = Join-Path $repoRoot "data\vkusvill"
$exitCode = 1

$uv = Get-Command uv -ErrorAction SilentlyContinue
if ($null -eq $uv) {
    Write-Error "uv не найден в PATH. Установите uv или пропишите полный путь в задаче."
    exit 1
}

& $uv.Source run --no-sync python -m tools.vkusvill scrape --limit 10 --delay 10 --out $outDir
$exitCode = $LASTEXITCODE

$indexPath = Join-Path $outDir "index.json"
if (Test-Path -LiteralPath $indexPath) {
    try {
        $index = Get-Content -LiteralPath $indexPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $written = $index.recipes_written
        $failedCount = 0
        if ($null -ne $index.run) {
            $failedCount = @($index.run.failed).Count
        }
        Write-Host "Итог: recipes_written = $written; run.failed = $failedCount"
    }
    catch {
        Write-Warning "Не удалось прочитать $indexPath : $($_.Exception.Message)"
    }
}
else {
    Write-Warning "index.json не найден: $indexPath (сбор не записал ни одного рецепта?)"
}

if ($exitCode -ne 0) {
    Write-Host "Сбор завершился с кодом $exitCode (2 — источник заблокирован). Повторов не будет."
}

exit $exitCode
