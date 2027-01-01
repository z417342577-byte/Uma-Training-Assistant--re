param(
    [switch]$SkipSelfcheck
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$BasePython = Join-Path $Root ".venv\Scripts\python.exe"
$WorkerRoot = Join-Path $Root "runtime\ocr-worker"
$WorkerPython = Join-Path $WorkerRoot "Scripts\python.exe"
$Requirements = Join-Path $Root "resources\ocr\worker-requirements.lock.txt"
$Manifest = Join-Path $Root "resources\ocr\skill_refiner_manifest.json"

if (-not (Test-Path -LiteralPath $BasePython)) {
    throw "基础虚拟环境缺少 Python：$BasePython"
}
if (-not (Test-Path -LiteralPath $Requirements)) {
    throw "缺少 Worker 固定依赖清单：$Requirements"
}
if (-not (Test-Path -LiteralPath $WorkerPython)) {
    & $BasePython -m venv $WorkerRoot
    if ($LASTEXITCODE -ne 0) { throw "创建 OCR Worker 虚拟环境失败" }
}

& $WorkerPython -X utf8 -m pip install -r $Requirements
if ($LASTEXITCODE -ne 0) { throw "OCR Worker 依赖安装失败" }
& $WorkerPython -X utf8 -m pip check
if ($LASTEXITCODE -ne 0) { throw "OCR Worker 依赖检查失败" }

if (-not $SkipSelfcheck) {
    $env:PYTHONPATH = Join-Path $Root "src"
    & $WorkerPython -X utf8 (Join-Path $Root "scripts\skill_ocr_worker_selfcheck.py") --manifest $Manifest
    if ($LASTEXITCODE -ne 0) { throw "OCR Worker 离线自检失败" }
}

Write-Output "OCR Worker 环境已准备完成：$WorkerRoot"
