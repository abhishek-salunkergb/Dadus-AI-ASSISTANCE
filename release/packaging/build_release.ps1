$ErrorActionPreference = "Stop"

$RepoRoot = "C:\Dadus AI Agent"
$PkgDir   = Join-Path $RepoRoot "release\packaging"
$BuildDir = Join-Path $RepoRoot "release\build"
$RelDir   = Join-Path $RepoRoot "release\v1.0.0"
$BundleOut = Join-Path $RelDir "DADUS AI"
$IsccPath = "C:\Users\abhi9\AppData\Local\Programs\Inno Setup 6\ISCC.exe"

Write-Host "=== DADUS AI v1.0.0 Windows Release Build ==="

# 1. Regenerate multi-res icon cleanly
python (Join-Path $PkgDir "generate_icon.py")
if ($LASTEXITCODE -ne 0) { throw "Icon generation failed." }

# 2. Clean previous build artifacts inside release/build and previous bundle
if (Test-Path $BuildDir) { Remove-Item -Recurse -Force $BuildDir }
if (Test-Path $BundleOut) { Remove-Item -Recurse -Force $BundleOut }
New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null

# 3. Run PyInstaller using dadus.spec
Push-Location $RepoRoot
try {
    pyinstaller --noconfirm --clean --distpath $RelDir --workpath $BuildDir (Join-Path $PkgDir "dadus.spec")
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }
} finally {
    Pop-Location
}

# 4. Security Privacy Hygiene Check: assert ZERO secrets/DB/personal files exist inside bundle
$ForbiddenNames = @(".env", ".hub_secret", ".secret_key", "dadus.db", "credentials.json", "gmail_token.json", "permissions.json")
$Leaks = Get-ChildItem -Recurse -Force -File $BundleOut | Where-Object {
    ($ForbiddenNames -contains $_.Name) -or ($_.Extension -eq ".log")
}
if ($Leaks) {
    $Leaks | ForEach-Object { Write-Error "SECRET/DATA LEAK DETECTED IN BUNDLE: $($_.FullName)" }
    throw "Bundle failed secret hygiene audit."
}
Write-Host "[OK] Bundle secret hygiene check passed (zero secrets, DBs, or logs bundled)."

# 5. Build Portable ZIP (with .portable marker and release docs)
$PortableStage = Join-Path $BuildDir "portable_stage\DADUS AI Portable"
if (Test-Path $PortableStage) { Remove-Item -Recurse -Force $PortableStage }
New-Item -ItemType Directory -Force -Path $PortableStage | Out-Null
Copy-Item -Recurse -Force "$BundleOut\*" $PortableStage
"" | Set-Content -Encoding UTF8 (Join-Path $PortableStage ".portable")
foreach ($doc in @("README.md", "INSTALLATION.md", "TROUBLESHOOTING.md", "RELEASE_NOTES.md")) {
    Copy-Item -Force (Join-Path $RelDir $doc) (Join-Path $PortableStage $doc)
}
$PortableZip = Join-Path $RelDir "DADUS_AI_Portable_v1.0.0_win64.zip"
if (Test-Path $PortableZip) { Remove-Item -Force $PortableZip }
Compress-Archive -Path "$PortableStage\*" -DestinationPath $PortableZip -CompressionLevel Optimal
Write-Host "[OK] Portable ZIP built: $PortableZip"

# 6. Build Inno Setup Setup.exe
if (-not (Test-Path $IsccPath)) { throw "Inno Setup ISCC.exe not found at $IsccPath" }
& $IsccPath (Join-Path $PkgDir "dadus_installer.iss")
if ($LASTEXITCODE -ne 0) { throw "Inno Setup compilation failed." }
$SetupExe = Join-Path $RelDir "DADUS_AI_Setup_v1.0.0.exe"
Write-Host "[OK] Installer built: $SetupExe"

# 7. Compute SHA-256 Checksums
$ChecksumsPath = Join-Path $RelDir "SHA256SUMS.txt"
$Targets = @(
    $SetupExe,
    $PortableZip,
    (Join-Path $BundleOut "DADUS AI.exe")
)
$Lines = foreach ($t in $Targets) {
    $h = (Get-FileHash -Algorithm SHA256 $t).Hash.ToLowerInvariant()
    $relName = Split-Path -Leaf $t
    "$h  $relName"
}
$Lines | Set-Content -Encoding UTF8 $ChecksumsPath
Write-Host "[OK] Wrote checksums: $ChecksumsPath"
Get-Content $ChecksumsPath
