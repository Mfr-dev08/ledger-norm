<#
.SYNOPSIS
    Builds ledger-norm as one standalone Windows 10/11 program with PyInstaller.

.DESCRIPTION
    Writes dist\ledger-norm-v<version>-windows-x64.exe and dist\SHA256SUMS.txt. Attach
    both to a GitHub release. Do not commit them.


    SMARTSCREEN
      Unsigned downloads usually show "Windows protected your PC". Users can select
      "More info", then "Run anyway". Never ask them to turn off SmartScreen or
      antivirus protection. Signing shows your publisher name and lets reputation
      build over time. It does not remove the warning at once, and EV certificates no
      longer skip it.

.PARAMETER Python
    Python to use as it is, with requirements-build.txt already installed. By default
    the script creates .venv-build and installs the requirements there.

.PARAMETER SkipTests
    Skip the unit tests. The built program is still checked.

.PARAMETER CertThumbprint
    SHA-1 thumbprint of a code signing certificate in your certificate store.

.PARAMETER TimestampUrl
    RFC 3161 timestamp server of your certificate provider. Required for signing.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\build_exe.ps1
#>
[CmdletBinding()]
param(
    [string]$Python = "",
    [switch]$SkipTests,
    [string]$CertThumbprint = "",
    [string]$TimestampUrl = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$Dist = Join-Path $Root "dist"
$Build = Join-Path $Root "build"

function Invoke-Native {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Failed with exit code ${LASTEXITCODE}: $Program $($Arguments -join ' ')"
    }
}

if ($CertThumbprint -and -not $TimestampUrl) {
    throw "Signing needs -TimestampUrl from your certificate provider."
}

Push-Location $Root
try {
    if (-not $Python) {
        $Python = Join-Path $Root ".venv-build\Scripts\python.exe"
        if (-not (Test-Path $Python)) {
            Invoke-Native "py" @("-3", "-m", "venv", ".venv-build")
        }
        Invoke-Native $Python @("-m", "pip", "install", "-r", "requirements-build.txt")
    }
    # Stops early if Python was installed without "tcl/tk and IDLE".
    Invoke-Native $Python @("-c", "import tkinter; tkinter.Tcl()")
    if (-not $SkipTests) {
        Invoke-Native $Python @("-m", "pytest", "-q")
    }

    $version = & $Python -c "import ledger_norm; print(ledger_norm.__version__)"
    if ($LASTEXITCODE -ne 0) { throw "Cannot read the version." }
    $name = "ledger-norm-v$version-windows-x64"
    $program = Join-Path $Dist "$name.exe"

    Invoke-Native $Python @(
        "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--noupx",
        "--distpath", $Dist, "--workpath", $Build, "--specpath", $Build,
        "--name", $name,
        "--windowed",
        "--hidden-import", "tkinter",
        "--add-data", "$(Join-Path $Root 'profiles');profiles",
        "--add-data", "$(Join-Path $Root 'samples');samples",
        "ledger_norm_gui.py"
    )

    if ($CertThumbprint) {
        Invoke-Native "signtool" @(
            "sign", "/sha1", $CertThumbprint, "/fd", "SHA256",
            "/tr", $TimestampUrl, "/td", "SHA256", $program
        )
    }

    # Start-Process waits for windowed programs, which the call operator does not.
    $check = Start-Process -FilePath $program -ArgumentList "--self-test" -Wait -PassThru
    if ($check.ExitCode -ne 0) {
        throw "The program failed its self-test with exit code $($check.ExitCode)"
    }

    $hash = (Get-FileHash -Algorithm SHA256 -Path $program).Hash.ToLower()
    $line = "$hash  $(Split-Path $program -Leaf)"
    Set-Content -Path (Join-Path $Dist "SHA256SUMS.txt") -Value $line -Encoding Ascii
    Write-Host "Self-test passed. Built $program"
    Write-Host "SHA-256: $hash"
}
finally {
    Pop-Location
}
