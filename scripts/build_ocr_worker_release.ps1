param(
    [string]$Version = "0.2.0",
    [string]$WorkerPythonHome = "runtime\ocr-worker",
    [string]$OutputDir = "release"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$WorkerHome = (Resolve-Path -LiteralPath $WorkerPythonHome).Path
$WorkerPython = Join-Path $WorkerHome "python.exe"
if (-not (Test-Path -LiteralPath $WorkerPython)) {
    throw "OCR Worker Python 环境无效：$WorkerPython"
}
$Manifest = Join-Path $Root "resources\ocr\skill_refiner_manifest.json"
if (-not (Test-Path -LiteralPath $Manifest)) {
    throw "缺少 OCR Worker 模型清单：$Manifest"
}

$BuildRoot = Join-Path $Root ".build"
$Payload = Join-Path $BuildRoot "ocr-worker-payload"
if (Test-Path -LiteralPath $Payload) {
    $ResolvedPayload = (Resolve-Path -LiteralPath $Payload).Path
    if (-not $ResolvedPayload.StartsWith($Root, [StringComparison]::OrdinalIgnoreCase)) {
        throw "拒绝清理工作区外路径：$ResolvedPayload"
    }
    Remove-Item -LiteralPath $ResolvedPayload -Recurse -Force
}
New-Item -ItemType Directory -Path $Payload -Force | Out-Null

Copy-Item -LiteralPath $WorkerHome -Destination (Join-Path $Payload "python") -Recurse -Force
New-Item -ItemType Directory -Path (Join-Path $Payload "app") -Force | Out-Null
Copy-Item -LiteralPath (Join-Path $Root "src\uma_assistant") -Destination (Join-Path $Payload "app\uma_assistant") -Recurse -Force
Copy-Item -LiteralPath (Join-Path $Root "resources\ocr") -Destination (Join-Path $Payload "resources\ocr") -Recurse -Force

$Layout = @{
    schema = 1
    python = "python\python.exe"
    package_root = "app"
    manifest = "resources\ocr\skill_refiner_manifest.json"
} | ConvertTo-Json
Set-Content -LiteralPath (Join-Path $Payload "worker-layout.json") -Value $Layout -Encoding UTF8

$env:PYTHONPATH = Join-Path $Payload "app"
& (Join-Path $Payload "python\python.exe") -X utf8 -m uma_assistant.ocr_worker.selfcheck --manifest (Join-Path $Payload "resources\ocr\skill_refiner_manifest.json")
if ($LASTEXITCODE -ne 0) { throw "OCR Worker 发布包离线自检失败" }

$ResolvedOutput = Join-Path $Root $OutputDir
New-Item -ItemType Directory -Path $ResolvedOutput -Force | Out-Null
$Archive = Join-Path $ResolvedOutput "ocr-worker-runtime-$Version.zip"
if (Test-Path -LiteralPath $Archive) {
    Remove-Item -LiteralPath $Archive -Force
}
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.IO.Compression.ZipFile]::CreateFromDirectory($Payload, $Archive, [System.IO.Compression.CompressionLevel]::Optimal, $false)
$Hash = (Get-FileHash -LiteralPath $Archive -Algorithm SHA256).Hash.ToLowerInvariant()
Write-Output "OCR Worker 发布包：$Archive"
Write-Output "SHA256: $Hash"
