[CmdletBinding()]
param(
    [string]$SourceAppDir = '',
    [string]$TargetAppDir = 'C:\Tools\VideoCaptioner\app',
    [switch]$DryRun,
    [switch]$Clean
)

$ErrorActionPreference = 'Stop'

if (-not $SourceAppDir) {
    $SourceAppDir = Join-Path (Split-Path -Parent $PSScriptRoot) 'app'
}

function Get-RelativePath {
    param([string]$Root, [string]$FullName)
    $prefix = $Root.TrimEnd('\', '/') + [IO.Path]::DirectorySeparatorChar
    if ($FullName.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
        return $FullName.Substring($prefix.Length)
    }
    throw "无法计算相对路径: $FullName (根目录: $Root)"
}

function Get-TargetRunningProcesses {
    param([string]$ExePath)
    $target = [IO.Path]::GetFullPath($ExePath)
    $result = @()
    foreach ($p in @(Get-Process -ErrorAction SilentlyContinue)) {
        $procPath = $null
        try { $procPath = $p.Path } catch { }
        if ($procPath) {
            try {
                if ([IO.Path]::GetFullPath($procPath) -ieq $target) { $result += $p }
            } catch { }
        }
    }
    return $result
}

if (-not (Test-Path -LiteralPath $SourceAppDir -PathType Container)) {
    throw "源目录不存在: $SourceAppDir"
}
if (-not (Test-Path -LiteralPath $TargetAppDir -PathType Container)) {
    throw "目标目录不存在: $TargetAppDir"
}
if (-not (Test-Path -LiteralPath (Join-Path $SourceAppDir 'config.py'))) {
    throw "源目录不像 VideoCaptioner 的 app 目录: $SourceAppDir"
}

$sourceRoot = (Resolve-Path -LiteralPath $SourceAppDir).Path.TrimEnd('\', '/')
$targetRoot = (Resolve-Path -LiteralPath $TargetAppDir).Path.TrimEnd('\', '/')
if ($sourceRoot -ieq $targetRoot) {
    throw '源目录和目标目录相同，无需同步。'
}

$exePath = Join-Path (Split-Path -Parent $targetRoot) 'VideoCaptioner.exe'
$running = @(Get-TargetRunningProcesses -ExePath $exePath)
if ($running.Count -gt 0) {
    $pids = ($running | ForEach-Object { $_.Id }) -join ', '
    if ($DryRun) {
        Write-Warning "VideoCaptioner 正在运行（PID: $pids），实际同步前请先关闭。"
    } else {
        throw "VideoCaptioner 正在运行（PID: $pids），请先关闭后再同步。"
    }
}

$sourceFiles = @(Get-ChildItem -LiteralPath $sourceRoot -Recurse -File | Where-Object {
    $_.FullName -notmatch '[\\/]__pycache__[\\/]' -and $_.Extension -notin '.pyc', '.pyo'
})

$copied = 0
$unchanged = 0
$removed = 0
$sourceRelSet = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)

foreach ($file in $sourceFiles) {
    $rel = Get-RelativePath -Root $sourceRoot -FullName $file.FullName
    [void]$sourceRelSet.Add($rel)
    $dest = Join-Path $targetRoot $rel

    $needsCopy = $true
    if (Test-Path -LiteralPath $dest -PathType Leaf) {
        $sourceHash = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash
        $destHash = (Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash
        if ($sourceHash -eq $destHash) {
            $needsCopy = $false
        } else {
            try {
                $sourceText = [IO.File]::ReadAllText($file.FullName)
                $destText = [IO.File]::ReadAllText($dest)
                if (($sourceText -replace "`r`n", "`n") -eq ($destText -replace "`r`n", "`n")) {
                    $needsCopy = $false
                }
            } catch { }
        }
    }

    if (-not $needsCopy) {
        $unchanged++
        continue
    }

    if ($DryRun) {
        Write-Host "[需要同步] $rel"
        $copied++
        continue
    }

    $destDir = Split-Path -Parent $dest
    if (-not (Test-Path -LiteralPath $destDir)) {
        New-Item -ItemType Directory -Path $destDir -Force | Out-Null
    }
    Copy-Item -LiteralPath $file.FullName -Destination $dest -Force

    $cacheDir = Join-Path $destDir '__pycache__'
    if (Test-Path -LiteralPath $cacheDir) {
        Get-ChildItem -LiteralPath $cacheDir -File -Filter ($file.BaseName + '.*.pyc') -ErrorAction SilentlyContinue |
            Remove-Item -Force -ErrorAction SilentlyContinue
    }

    Write-Host "[已同步] $rel"
    $copied++
}

if ($Clean) {
    $targetFiles = @(Get-ChildItem -LiteralPath $targetRoot -Recurse -File -Filter '*.py' | Where-Object {
        $_.FullName -notmatch '[\\/]__pycache__[\\/]'
    })
    foreach ($tf in $targetFiles) {
        $rel = Get-RelativePath -Root $targetRoot -FullName $tf.FullName
        if (-not $sourceRelSet.Contains($rel)) {
            if ($DryRun) {
                Write-Host "[需要清理] $rel"
            } else {
                Remove-Item -LiteralPath $tf.FullName -Force
                Write-Host "[已清理] $rel"
            }
            $removed++
        }
    }
}

if ($DryRun) {
    "DryRun 完成：$copied 个文件需要同步，$unchanged 个文件未变化，$removed 个文件可清理。"
} else {
    "同步完成：$copied 个文件已同步，$unchanged 个文件未变化，$removed 个文件已清理。"
}