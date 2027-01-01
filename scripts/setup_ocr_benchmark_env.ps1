param(
    [switch]$RapidOnly,
    [switch]$PaddleOnly,
    [switch]$SkipWarmup
)

$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path -Parent $PSScriptRoot
$basePython = Join-Path $repoRoot '.venv\Scripts\python.exe'
$benchRoot = Join-Path $repoRoot 'runtime\ocr-bench'
$cacheRoot = Join-Path $benchRoot 'cache'
$warmupScript = Join-Path $repoRoot 'scripts\warmup_ocr_benchmark_models.py'

if (-not (Test-Path -LiteralPath $basePython)) {
    throw "Base virtual environment Python not found: $basePython"
}

function Ensure-BenchVenv {
    param([string]$Name)

    $venvRoot = Join-Path $benchRoot $Name
    $python = Join-Path $venvRoot 'Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $python)) {
        New-Item -ItemType Directory -Force -Path $benchRoot | Out-Null
        & $basePython -m venv $venvRoot
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to create benchmark environment: $venvRoot"
        }
    }
    return $python
}

function Install-BenchPackages {
    param(
        [string]$Python,
        [string[]]$Packages
    )

    & $Python -X utf8 -m pip install @Packages
    if ($LASTEXITCODE -ne 0) {
        throw "Package installation failed for $Python"
    }
    & $Python -X utf8 -m pip check
    if ($LASTEXITCODE -ne 0) {
        throw "Dependency check failed for $Python"
    }
}

if (-not $PaddleOnly) {
    $rapidPython = Ensure-BenchVenv -Name 'rapid'
    Install-BenchPackages -Python $rapidPython -Packages @(
        'rapidocr==3.10.1',
        'onnxruntime==1.23.2'
    )
    if (-not $SkipWarmup) {
        & $rapidPython -X utf8 $warmupScript rapid --cache-root $cacheRoot
        if ($LASTEXITCODE -ne 0) {
            throw 'RapidOCR Japanese model warmup failed'
        }
    }
}

if (-not $RapidOnly) {
    $paddlePython = Ensure-BenchVenv -Name 'paddle'
    Install-BenchPackages -Python $paddlePython -Packages @(
        'paddleocr==3.8.0',
        'paddlepaddle==3.3.1'
    )
    if (-not $SkipWarmup) {
        & $paddlePython -X utf8 $warmupScript paddle --cache-root $cacheRoot
        if ($LASTEXITCODE -ne 0) {
            throw 'PaddleOCR Japanese model warmup failed'
        }
    }
}

Write-Output "OCR benchmark environments are ready under: $benchRoot"
