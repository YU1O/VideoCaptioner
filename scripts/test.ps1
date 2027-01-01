[CmdletBinding()]
param(
    [string]$Python = '',
    [switch]$VerboseOutput
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot

function Resolve-PythonCommand {
    param([string]$Candidate)
    if (-not $Candidate) {
        return $null
    }
    if (Test-Path -LiteralPath $Candidate -PathType Leaf) {
        return (Resolve-Path -LiteralPath $Candidate).Path
    }
    $cmd = Get-Command $Candidate -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) {
        return $cmd.Source
    }
    return $null
}

$pythonExe = $null
if ($Python) {
    $pythonExe = Resolve-PythonCommand $Python
    if (-not $pythonExe) {
        throw "Python interpreter not found: $Python"
    }
} elseif ($env:VIDEO_CAPTIONER_PYTHON) {
    $pythonExe = Resolve-PythonCommand $env:VIDEO_CAPTIONER_PYTHON
    if (-not $pythonExe) {
        throw "Python interpreter not found in VIDEO_CAPTIONER_PYTHON: $env:VIDEO_CAPTIONER_PYTHON"
    }
} else {
    $candidates = @(
        (Join-Path 'C:\Tools\VideoCaptioner\runtime' 'python.exe'),
        (Join-Path $RepoRoot '.venv\Scripts\python.exe'),
        (Join-Path $RepoRoot 'venv\Scripts\python.exe'),
        'python'
    )
    foreach ($candidate in $candidates) {
        $resolved = Resolve-PythonCommand $candidate
        if ($resolved) {
            $pythonExe = $resolved
            break
        }
    }
}

if (-not $pythonExe) {
    throw 'No Python interpreter found. Pass -Python <path> or set VIDEO_CAPTIONER_PYTHON.'
}

Write-Host "Using Python: $pythonExe"
$env:PYTHONDONTWRITEBYTECODE = '1'
$unittestArgs = @('-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_*.py')
if ($VerboseOutput) {
    $unittestArgs += '-v'
}

Push-Location -LiteralPath $RepoRoot
try {
    & $pythonExe @unittestArgs
    $exitCode = $LASTEXITCODE
} finally {
    Pop-Location
}

exit $exitCode
