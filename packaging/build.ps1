# Build the Windows zip.  Run from the repository root:  .\packaging\build.ps1
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

$version = (Select-String -Path pyproject.toml -Pattern 'version = "([^"]+)"').Matches[0].Groups[1].Value
$app = "dist\N6705C-SEQ"
$zip = "dist\N6705C-SEQ-$version-windows-x64.zip"

pyinstaller packaging\n6705c_seq.spec --noconfirm
if ($LASTEXITCODE -ne 0) { throw "pyinstaller failed" }

# The GUI self-test exercises analysis; also check that its viewer asset was bundled.
$viewer = Get-ChildItem -Path $app -Recurse -Filter viewer.html | Where-Object { $_.DirectoryName -match 'analysis[\\/]web$' }
if (-not $viewer) { throw "analysis/web/viewer.html missing from bundle" }

# A build can import everything and still miss a backend; run the real path (simulator).
# Resolve to an absolute path first: the `&` call operator can misresolve a relative
# exe path when the working directory is a UNC path (e.g. a mapped \\server\share).
$cli = (Resolve-Path "$app\n6705c-seq-cli.exe").Path
& $cli run examples\powerup.csv --demo --yes
if ($LASTEXITCODE -ne 0) { throw "self-test failed" }

$gui = (Resolve-Path "$app\N6705C-SEQ.exe").Path
$p = Start-Process -FilePath $gui -ArgumentList '--selftest' -PassThru
$null = $p.Handle
if (-not $p.WaitForExit(60000)) {
    taskkill /PID $p.Id /T /F | Out-Null
    throw "GUI self-test timed out after 60 seconds"
}
if ($p.ExitCode -ne 0) { throw "GUI self-test failed" }

Copy-Item examples -Destination $app -Recurse
Copy-Item README.md -Destination $app
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path $app -DestinationPath $zip
Write-Host "done: $zip"
