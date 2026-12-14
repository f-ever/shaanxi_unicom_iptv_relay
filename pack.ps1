#Requires -Version 5.1
<#
.SYNOPSIS
把项目源码打包成可分发 zip（不含运行数据、虚拟环境与构建产物）。

.DESCRIPTION
排除 .venv、data、dist、build、.git、__pycache__、*.pyc、.env。
版本号取 git tag，没有 git/tag 时为 dev。

.PARAMETER Output
输出目录，默认 dist。

.EXAMPLE
.\pack.ps1
.EXAMPLE
.\pack.ps1 -Output D:\release
#>
[CmdletBinding()]
param(
    [string]$Output = 'dist'
)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

# 控制台按 UTF-8 输出，避免中文提示乱码
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

Add-Type -AssemblyName System.IO.Compression.FileSystem

$version = 'dev'
try {
    $tag = & git describe --tags --abbrev=0 2>$null
    if ($LASTEXITCODE -eq 0 -and $tag) { $version = ($tag | Out-String).Trim() }
} catch { }
$name = "shaanxi_unicom_iptv_relay-$version-src"

$outDir = if ([System.IO.Path]::IsPathRooted($Output)) {
    $Output
} else {
    Join-Path (Get-Location).Path $Output
}
New-Item -ItemType Directory -Path $outDir -Force | Out-Null

# 复制一份干净源码到临时目录（robocopy 支持按目录/文件名排除）
$stage = Join-Path ([System.IO.Path]::GetTempPath()) ("iptv-pack-" + [guid]::NewGuid().ToString('N'))
$dest = Join-Path $stage $name
New-Item -ItemType Directory -Path $dest -Force | Out-Null

try {
    $excludeDirs = @('.venv', 'data', 'dist', 'build', '.git', '__pycache__')
    $excludeFiles = @('*.pyc', '*.pyo', '*.spec', '.env')
    robocopy $PSScriptRoot $dest /E /XD @excludeDirs /XF @excludeFiles /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy 复制失败（exit $LASTEXITCODE）" }

    # 运行期数据（SQLite 等）不入包，但保留空 data 目录占位，与 git 仓库一致
    $dataDir = Join-Path $dest 'data'
    New-Item -ItemType Directory -Path $dataDir -Force | Out-Null
    New-Item -ItemType File -Path (Join-Path $dataDir '.gitkeep') -Force | Out-Null

    $archive = Join-Path $outDir "$name.zip"
    if (Test-Path -LiteralPath $archive) { Remove-Item -LiteralPath $archive -Force }
    Compress-Archive -LiteralPath $dest -DestinationPath $archive

    $zip = Get-Item -LiteralPath $archive
    $hash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLower()
    $zipFile = [System.IO.Compression.ZipFile]::OpenRead($archive)
    try {
        $count = ($zipFile.Entries | Where-Object { -not $_.FullName.EndsWith('/') }).Count
    } finally {
        $zipFile.Dispose()
    }

    Write-Host ("==> 压缩包：{0}（{1:N2} MB）" -f $archive, ($zip.Length / 1MB))
    Write-Host "==> 文件数：$count"
    Write-Host "==> SHA256：$hash"
} finally {
    if (Test-Path -LiteralPath $stage) {
        Remove-Item -LiteralPath $stage -Recurse -Force
    }
}
