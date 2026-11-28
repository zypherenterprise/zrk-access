# Builds deployment.zip for ZRK Access.
# Run on the development PC. Upload the zip to the Linux server and run ./deploy.sh there.
# Main:    screens 3000, reader 8000 — folder zrk-vision
# Staging: screens 2000, reader 2800 — folder staging-zrk-vision
#
#   .\create-deployment.ps1              include the recognition models (~93 MB)
#   .\create-deployment.ps1 --no-models  code only; the server must already have models/

param(
    [switch]$NoModels
)

# Windows PowerShell does not bind "--no-models" to the switch above.
if (-not $NoModels -and ($args -contains "--no-models")) {
    $NoModels = $true
}

$scriptPath = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $scriptPath

$appVersion = "unknown"
$versionFile = Join-Path $scriptPath ".version"
if (Test-Path $versionFile) {
    $appVersion = (Get-Content $versionFile -Raw).Trim()
}

Write-Host "Creating deployment package for ZRK Access v$appVersion..." -ForegroundColor Green

$zipFile = "deployment.zip"
if (Test-Path $zipFile) {
    Remove-Item $zipFile -Force
}

$utf8NoBom = New-Object System.Text.UTF8Encoding $false
$sourceShellScripts = @(
    "deploy.sh",
    "backup.sh",
    "frontend/docker-entrypoint.sh",
    "scripts/backup.sh"
)
Get-ChildItem -Path (Join-Path $scriptPath "scripts") -Filter "*.sh" -File -ErrorAction SilentlyContinue | ForEach-Object {
    $rel = "scripts/" + $_.Name
    if ($sourceShellScripts -notcontains $rel) { $sourceShellScripts += $rel }
}
foreach ($scriptName in $sourceShellScripts) {
    $sourceScriptPath = Join-Path $scriptPath $scriptName
    if (Test-Path $sourceScriptPath) {
        $bytes = [System.IO.File]::ReadAllBytes($sourceScriptPath)
        $content = [System.Text.Encoding]::UTF8.GetString($bytes)
        $content = $content -replace "`r`n", "`n" -replace "`r", "`n"
        [System.IO.File]::WriteAllText($sourceScriptPath, $content, $utf8NoBom)
    }
}

$tempDir = Join-Path $scriptPath "deployment-temp"
if (Test-Path $tempDir) {
    Remove-Item $tempDir -Recurse -Force
}
New-Item -ItemType Directory -Path $tempDir | Out-Null

function Copy-Tree {
    param([string]$Relative, [string[]]$ExcludeDirs)
    $src = Join-Path $scriptPath $Relative
    $dst = Join-Path $tempDir $Relative
    if (-not (Test-Path $src)) {
        Write-Host "  [SKIP] $Relative" -ForegroundColor DarkYellow
        return
    }
    New-Item -ItemType Directory -Path $dst -Force | Out-Null
    $robocopyArgs = @($src, $dst, "/E", "/NFL", "/NDL", "/NJH", "/NJS", "/NC", "/NS", "/XD", ".git")
    if ($ExcludeDirs) { $robocopyArgs += $ExcludeDirs }
    & robocopy @robocopyArgs | Out-Null
    if ($LASTEXITCODE -ge 8) {
        throw "Could not copy $Relative (robocopy exit $LASTEXITCODE)"
    }
    Write-Host "  [OK] $Relative" -ForegroundColor Gray
}

Copy-Tree "frontend" @("node_modules", ".next")
Copy-Tree "backend" @("captured_faces", "backups", "profiles", "branding", "vehicle_photos", "lifter_photos", "shutter_refs", "__pycache__")
Copy-Tree "vision" @("__pycache__")
if ($NoModels) {
    Write-Host "  [SKIP] models (--no-models)" -ForegroundColor DarkYellow
} else {
    Copy-Tree "models" @()
}
Copy-Tree "scripts" @("__pycache__")

$includeFiles = @(
    "docker-compose.yml",
    "Dockerfile.backend",
    ".dockerignore",
    "deploy.sh",
    "backup.sh",
    ".env.example",
    ".version",
    "requirements.txt"
)
foreach ($path in $includeFiles) {
    $sourcePath = Join-Path $scriptPath $path
    if (Test-Path $sourcePath) {
        Copy-Item -Path $sourcePath -Destination (Join-Path $tempDir $path) -Force
        Write-Host "  [OK] $path" -ForegroundColor Gray
    } else {
        Write-Host "  [SKIP] $path" -ForegroundColor DarkYellow
    }
}

Get-ChildItem -Path $tempDir -Include *.pyc,*.pyo,*.tsbuildinfo -Recurse -File -ErrorAction SilentlyContinue |
    Remove-Item -Force -ErrorAction SilentlyContinue

$envFiles = Get-ChildItem -Path $tempDir -Filter ".env*" -Recurse -Force -File -ErrorAction SilentlyContinue
foreach ($file in $envFiles) {
    if ($file.Name -ne ".env.example") {
        Remove-Item $file.FullName -Force -ErrorAction SilentlyContinue
    }
}

$criticalFiles = @(
    "docker-compose.yml",
    "Dockerfile.backend",
    ".dockerignore",
    "deploy.sh",
    "backup.sh",
    ".env.example",
    ".version",
    "requirements.txt",
    "frontend\Dockerfile",
    "frontend\docker-entrypoint.sh",
    "frontend\package.json",
    "frontend\package-lock.json",
    "frontend\prisma\schema.prisma",
    "frontend\prisma\migrations\migration_lock.toml",
    "frontend\prisma\migrations\20261017000000_baseline\migration.sql"
)
if (-not $NoModels) {
    $criticalFiles += @(
        "models\yunet\face_detection_yunet_2023mar.onnx",
        "models\insightface\models\buffalo_sc\w600k_mbf.onnx"
    )
}
$missingFiles = @()
foreach ($file in $criticalFiles) {
    if (-not (Test-Path (Join-Path $tempDir $file))) {
        $missingFiles += $file
    }
}
if ($missingFiles.Count -gt 0) {
    Write-Host "Missing: $($missingFiles -join ', ')" -ForegroundColor Red
    Remove-Item $tempDir -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}

Add-Type -AssemblyName System.IO.Compression.FileSystem
$zipPath = Join-Path $scriptPath $zipFile
if (Test-Path $zipPath) { Remove-Item $zipPath -Force }
[System.IO.Compression.ZipFile]::CreateFromDirectory($tempDir, $zipPath)
Remove-Item $tempDir -Recurse -Force -ErrorAction SilentlyContinue

$zipSize = "{0:N2}" -f ((Get-Item $zipFile).Length / 1MB)
Write-Host ""
Write-Host "ZRK Access deployment.zip is ready ($zipSize MB, v$appVersion)." -ForegroundColor Green
Write-Host "1. Upload deployment.zip to the Linux server" -ForegroundColor White
Write-Host "2. unzip deployment.zip -d zrk-vision" -ForegroundColor White
Write-Host "   Staging folder: staging-zrk-vision" -ForegroundColor White
Write-Host "3. chmod +x deploy.sh backup.sh frontend/docker-entrypoint.sh scripts/*.sh" -ForegroundColor White
Write-Host "4. ./deploy.sh" -ForegroundColor White
Write-Host "Main: screens 3000, reader 8000. Staging: screens 2000, reader 2800." -ForegroundColor Yellow
Write-Host "The zip does not contain .env, face photos, or embeddings. Those stay on the server." -ForegroundColor Yellow
if ($NoModels) {
    Write-Host "Models were left out. The server folder must already contain models/." -ForegroundColor Yellow
}
exit 0
