param(
    [string]$Python = "",
    [string]$ReleaseVersion = "",
    [string]$OutputDir = ""
)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$BuildPython = Join-Path $ProjectRoot "build/windows-release-env/Scripts/python.exe"
if (-not (Test-Path -LiteralPath $BuildPython)) {
    if (-not $Python) {
        $Candidates = @(Get-ChildItem -Path "$env:APPDATA/uv/python/cpython-3.12.*-windows-x86_64-none/python.exe" -File -ErrorAction SilentlyContinue)
        if ($Candidates.Count) { $Python = $Candidates[-1].FullName }
        else { $Python = (Get-Command python -ErrorAction Stop).Source }
    }
    & $Python -m venv (Join-Path $ProjectRoot "build/windows-release-env")
    if ($LASTEXITCODE -ne 0) { throw "Cannot create the Windows build environment" }
}
$WindowsRequirement = Join-Path $PSScriptRoot "requirements-windows-build.txt"
$UbuntuRequirement = Join-Path $PSScriptRoot "requirements-ubuntu-build.txt"
$RequirementHash = (Get-FileHash -LiteralPath $WindowsRequirement -Algorithm SHA256).Hash +
                   (Get-FileHash -LiteralPath $UbuntuRequirement -Algorithm SHA256).Hash
$Marker = Join-Path $ProjectRoot "build/windows-release-env/requirements.sha256"
if (-not (Test-Path -LiteralPath $Marker) -or (Get-Content -LiteralPath $Marker -Raw).Trim() -ne $RequirementHash) {
    & $BuildPython -m pip install --disable-pip-version-check -r $WindowsRequirement
    if ($LASTEXITCODE -ne 0) { throw "Cannot install Windows release dependencies" }
    Set-Content -LiteralPath $Marker -Value $RequirementHash -Encoding ASCII
}
$ReleaseArgs = @((Join-Path $PSScriptRoot "build_release.py"))
if ($ReleaseVersion) { $ReleaseArgs += @("--release-version", $ReleaseVersion) }
if ($OutputDir) { $ReleaseArgs += @("--output-dir", $OutputDir) }
& $BuildPython @ReleaseArgs
if ($LASTEXITCODE -ne 0) { throw "Windows release failed: $LASTEXITCODE" }
