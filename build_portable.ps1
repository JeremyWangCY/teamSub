# Build the portable bundle: app + llama-server + GGUF model, unzip and run.
# ASCII only on purpose (Windows cmd/PowerShell codepage safety).
#
# Usage:  powershell -NoProfile -ExecutionPolicy Bypass -File build_portable.ps1
#         powershell ... -File build_portable.ps1 -Model Hy-MT2-1.8B-Q6_K.gguf
param(
    [string]$Model = "Hy-MT2-1.8B-Q4_K_M.gguf",
    [string]$AppDir = "C:\Users\Laptop\Apps\TeamsSub",
    [string]$OutDir = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSCommandPath
if (-not $OutDir) { $OutDir = Join-Path $root "release-artifacts" }

$exe      = Join-Path $root "dist\TeamSub.exe"
$binDir   = Join-Path $AppDir "local_llm\bin"
$modelDir = Join-Path $AppDir "local_llm\models"
$modelPath = Join-Path $modelDir $Model
$readme   = Join-Path $root "docs\PORTABLE-README.txt"
$example  = Join-Path $root "appconfig.example.json"

foreach ($p in @($exe, $binDir, $modelPath, $readme, $example)) {
    if (-not (Test-Path $p)) { throw "Missing required input: $p" }
}
if (-not (Test-Path (Join-Path $binDir "llama-server.exe"))) {
    throw "llama-server.exe not found in $binDir"
}

$version = (Select-String -Path (Join-Path $root "version_info.txt") -Pattern "filevers=\((\d+),\s*(\d+),\s*(\d+)" |
            Select-Object -First 1)
$ver = "0.0.0"
if ($version) {
    $ver = "$($version.Matches[0].Groups[1].Value).$($version.Matches[0].Groups[2].Value).$($version.Matches[0].Groups[3].Value)"
}
$name = "TeamSub-Portable-v$ver"

$stage = Join-Path $OutDir $name
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Force -Path $stage | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $stage "local_llm\bin") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $stage "local_llm\models") | Out-Null

Copy-Item $exe (Join-Path $stage "TeamSub.exe")
Copy-Item (Join-Path $binDir "*") (Join-Path $stage "local_llm\bin") -Recurse
Copy-Item $modelPath (Join-Path $stage "local_llm\models\$Model")
Copy-Item $readme (Join-Path $stage "README.txt")

# Pre-seed config: local engine, no key, no remote calls.
$cfg = Get-Content $example -Raw -Encoding UTF8 | ConvertFrom-Json
$cfg.enabled = $true
$cfg.engine = "openai"
$cfg.base_url = "http://127.0.0.1:18432/v1"
$cfg.model = "hy-mt2-1.8b"
$cfg.api_key = "local"
$cfg.reasoning = "off"
$json = $cfg | ConvertTo-Json -Depth 8
[System.IO.File]::WriteAllText((Join-Path $stage "appconfig.json"), $json, (New-Object System.Text.UTF8Encoding($false)))

$zip = Join-Path $OutDir "$name.zip"
if (Test-Path $zip) { Remove-Item $zip -Force }
# bsdtar ships with Windows 10+ and handles >1 GB far better than Compress-Archive.
& tar.exe -a -c -f $zip -C $OutDir $name
if ($LASTEXITCODE -ne 0) { throw "zip failed with exit code $LASTEXITCODE" }

$sizeGb = [math]::Round((Get-Item $zip).Length / 1GB, 2)
"built : $zip"
"size  : $sizeGb GB"
"model : $Model"
