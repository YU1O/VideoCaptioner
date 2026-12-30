[CmdletBinding()]
param(
    [string]$RepoRoot = '',
    [string]$TargetRoot = 'C:\Tools\VideoCaptioner',
    [switch]$DryRun,
    [switch]$Clean
)

$ErrorActionPreference = 'Stop'

if (-not $RepoRoot) {
    $RepoRoot = Split-Path -Parent $PSScriptRoot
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

function Test-SameFileContent {
    param([string]$SourcePath, [string]$DestPath)
    $sourceHash = (Get-FileHash -LiteralPath $SourcePath -Algorithm SHA256).Hash
    $destHash = (Get-FileHash -LiteralPath $DestPath -Algorithm SHA256).Hash
    if ($sourceHash -eq $destHash) {
        return $true
    }

    $textExt = [IO.Path]::GetExtension($SourcePath).ToLowerInvariant()
    if ($textExt -in '.py', '.md', '.txt', '.json', '.yaml', '.yml', '.toml', '.ini', '.cfg', '.ts', '.int') {
        try {
            $sourceText = [IO.File]::ReadAllText($SourcePath)
            $destText = [IO.File]::ReadAllText($DestPath)
            return (($sourceText -replace "`r`n", "`n") -eq ($destText -replace "`r`n", "`n"))
        } catch { }
    }
    return $false
}

function Remove-CachedPyc {
    param([string]$DestFile)
    $destDir = Split-Path -Parent $DestFile
    $cacheDir = Join-Path $destDir '__pycache__'
    if (Test-Path -LiteralPath $cacheDir) {
        $baseName = [IO.Path]::GetFileNameWithoutExtension($DestFile)
        Get-ChildItem -LiteralPath $cacheDir -File -Filter ($baseName + '.*.pyc') -ErrorAction SilentlyContinue |
            Remove-Item -Force -ErrorAction SilentlyContinue
    }
}

function Sync-Directory {
    param(
        [string]$SourceDir,
        [string]$DestDir,
        [string]$DisplayPrefix,
        [string]$ProtectedRelativeDir = ''
    )

    if (-not (Test-Path -LiteralPath $SourceDir -PathType Container)) {
        throw "源目录不存在: $SourceDir"
    }
    if (-not (Test-Path -LiteralPath $DestDir -PathType Container)) {
        New-Item -ItemType Directory -Path $DestDir -Force | Out-Null
    }

    $sourceRoot = (Resolve-Path -LiteralPath $SourceDir).Path.TrimEnd('\', '/')
    $destRoot = (Resolve-Path -LiteralPath $DestDir).Path.TrimEnd('\', '/')
    $protectedPrefix = ''
    if ($ProtectedRelativeDir) {
        $protectedPrefix = $ProtectedRelativeDir.Trim('\', '/') + '\'
    }

    $sourceFiles = @(Get-ChildItem -LiteralPath $sourceRoot -Recurse -File | Where-Object {
        $_.FullName -notmatch '[\\/]__pycache__[\\/]' -and $_.Extension -notin '.pyc', '.pyo'
    } | Where-Object {
        if (-not $protectedPrefix) { return $true }
        $relCheck = Get-RelativePath -Root $sourceRoot -FullName $_.FullName
        return (-not $relCheck.StartsWith($protectedPrefix, [StringComparison]::OrdinalIgnoreCase))
    })

    $copied = 0
    $unchanged = 0
    $removed = 0
    $sourceRelSet = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)

    foreach ($file in $sourceFiles) {
        $rel = Get-RelativePath -Root $sourceRoot -FullName $file.FullName
        [void]$sourceRelSet.Add($rel)
        $dest = Join-Path $destRoot $rel

        if (Test-Path -LiteralPath $dest -PathType Leaf) {
            if (Test-SameFileContent -SourcePath $file.FullName -DestPath $dest) {
                $unchanged++
                continue
            }
        }

        if ($DryRun) {
            Write-Host "[需要同步] $DisplayPrefix$rel"
            $copied++
            continue
        }

        $destDir = Split-Path -Parent $dest
        if (-not (Test-Path -LiteralPath $destDir)) {
            New-Item -ItemType Directory -Path $destDir -Force | Out-Null
        }
        Copy-Item -LiteralPath $file.FullName -Destination $dest -Force
        if ($file.Extension -ieq '.py') {
            Remove-CachedPyc -DestFile $dest
        }
        Write-Host "[已同步] $DisplayPrefix$rel"
        $copied++
    }

    if ($Clean) {
        $targetFiles = @(Get-ChildItem -LiteralPath $destRoot -Recurse -File -Filter '*.py' -ErrorAction SilentlyContinue | Where-Object {
            $_.FullName -notmatch '[\\/]__pycache__[\\/]'
        })
        foreach ($tf in $targetFiles) {
            $rel = Get-RelativePath -Root $destRoot -FullName $tf.FullName
            if ($protectedPrefix -and $rel.StartsWith($protectedPrefix, [StringComparison]::OrdinalIgnoreCase)) {
                continue
            }
            if (-not $sourceRelSet.Contains($rel)) {
                if ($DryRun) {
                    Write-Host "[需要清理] $DisplayPrefix$rel"
                } else {
                    Remove-Item -LiteralPath $tf.FullName -Force
                    Write-Host "[已清理] $DisplayPrefix$rel"
                }
                $removed++
            }
        }
    }

    return [pscustomobject]@{ Copied = $copied; Unchanged = $unchanged; Removed = $removed }
}

function Sync-SingleFile {
    param(
        [string]$SourceFile,
        [string]$DestFile,
        [string]$DisplayName
    )

    if (-not (Test-Path -LiteralPath $SourceFile -PathType Leaf)) {
        throw "源文件不存在: $SourceFile"
    }

    if (Test-Path -LiteralPath $DestFile -PathType Leaf) {
        if (Test-SameFileContent -SourcePath $SourceFile -DestPath $DestFile) {
            return [pscustomobject]@{ Copied = 0; Unchanged = 1; Removed = 0 }
        }
    }

    if ($DryRun) {
        Write-Host "[需要同步] $DisplayName"
        return [pscustomobject]@{ Copied = 1; Unchanged = 0; Removed = 0 }
    }

    $destDir = Split-Path -Parent $DestFile
    if (-not (Test-Path -LiteralPath $destDir)) {
        New-Item -ItemType Directory -Path $destDir -Force | Out-Null
    }
    Copy-Item -LiteralPath $SourceFile -Destination $DestFile -Force
    Write-Host "[已同步] $DisplayName"
    return [pscustomobject]@{ Copied = 1; Unchanged = 0; Removed = 0 }
}

if (-not (Test-Path -LiteralPath $RepoRoot -PathType Container)) {
    throw "仓库根目录不存在: $RepoRoot"
}
$sourceAppDir = Join-Path $RepoRoot 'app'
$sourcePrepDir = Join-Path $RepoRoot 'prep'
$sourceMain = Join-Path $RepoRoot 'main.py'
$sourceCli = Join-Path $RepoRoot 'cli.py'
$sourceSubtitleStyleDir = Join-Path $RepoRoot 'resource\subtitle_style'
$sourceFontsDir = Join-Path $RepoRoot 'resource\fonts'
if (-not (Test-Path -LiteralPath (Join-Path $sourceAppDir 'config.py'))) {
    throw "仓库根目录不像 VideoCaptioner 仓库: $RepoRoot"
}
if (-not (Test-Path -LiteralPath $TargetRoot -PathType Container)) {
    throw "目标目录不存在: $TargetRoot"
}
$targetRoot = (Resolve-Path -LiteralPath $TargetRoot).Path.TrimEnd('\', '/')

$exePath = Join-Path $targetRoot 'VideoCaptioner.exe'
$running = @(Get-TargetRunningProcesses -ExePath $exePath)
if ($running.Count -gt 0) {
    $pids = ($running | ForEach-Object { $_.Id }) -join ', '
    if ($DryRun) {
        Write-Warning "VideoCaptioner 正在运行（PID: $pids），实际同步前请先关闭。"
    } else {
        throw "VideoCaptioner 正在运行（PID: $pids），请先关闭后再同步。"
    }
}

$results = @()
$results += Sync-Directory -SourceDir $sourceAppDir -DestDir (Join-Path $targetRoot 'app') -DisplayPrefix 'app\'
if (Test-Path -LiteralPath $sourcePrepDir -PathType Container) {
    $results += Sync-Directory -SourceDir $sourcePrepDir -DestDir (Join-Path $targetRoot 'prep') -DisplayPrefix 'prep\' -ProtectedRelativeDir 'models'
}
if (Test-Path -LiteralPath $sourceMain -PathType Leaf) {
    $results += Sync-SingleFile -SourceFile $sourceMain -DestFile (Join-Path $targetRoot '_pystand_static.int') -DisplayName 'main.py -> _pystand_static.int'
}
if (Test-Path -LiteralPath $sourceCli -PathType Leaf) {
    $results += Sync-SingleFile -SourceFile $sourceCli -DestFile (Join-Path $targetRoot 'cli.py') -DisplayName 'cli.py'
}
if (Test-Path -LiteralPath $sourceSubtitleStyleDir -PathType Container) {
    $results += Sync-Directory -SourceDir $sourceSubtitleStyleDir -DestDir (Join-Path $targetRoot 'resource\subtitle_style') -DisplayPrefix 'resource\subtitle_style\'
}
if (Test-Path -LiteralPath $sourceFontsDir -PathType Container) {
    $results += Sync-Directory -SourceDir $sourceFontsDir -DestDir (Join-Path $targetRoot 'resource\fonts') -DisplayPrefix 'resource\fonts\'
}

$totalCopied = ($results | Measure-Object -Property Copied -Sum).Sum
$totalUnchanged = ($results | Measure-Object -Property Unchanged -Sum).Sum
$totalRemoved = ($results | Measure-Object -Property Removed -Sum).Sum
if ($null -eq $totalCopied) { $totalCopied = 0 }
if ($null -eq $totalUnchanged) { $totalUnchanged = 0 }
if ($null -eq $totalRemoved) { $totalRemoved = 0 }

if ($DryRun) {
    "DryRun 完成：$totalCopied 个文件需要同步，$totalUnchanged 个文件未变化，$totalRemoved 个文件可清理。"
} else {
    "同步完成：$totalCopied 个文件已同步，$totalUnchanged 个文件未变化，$totalRemoved 个文件已清理。"
}