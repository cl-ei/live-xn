<#
.SYNOPSIS
    Incrementally mirror the live-xn project to the remote server over SSH.

.DESCRIPTION
    Compares SHA-256 hashes of local files with the remote directory, uploads
    only added or changed files, and removes remote files that no longer exist
    locally. Everything under the local project directory is mirrored to the
    remote directory, including .git and .idea.

    Authentication relies on the existing SSH passwordless setup
    (BatchMode=yes, so no password prompt will appear).

.EXAMPLE
    .\deploy.ps1

.EXAMPLE
    .\deploy.ps1 -RemotePath /opt/live-xn

.EXAMPLE
    .\deploy.ps1 -DryRun
#>
[CmdletBinding()]
param(
    [string]$RemoteHost = "xn.madliar.com",
    [int]$Port = 19922,
    [string]$User = "root",
    [string]$RemotePath = "/root/live-xn",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$projectRoot = $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($projectRoot)) {
    $projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
}

if ($RemotePath -notmatch '^/[A-Za-z0-9._/-]+$' -or $RemotePath -match '(^|/)\.\.(/|$)' -or $RemotePath -eq "/") {
    throw "RemotePath must be a safe absolute path (for example /root/live-xn): $RemotePath"
}
if ($Port -lt 1 -or $Port -gt 65535) {
    throw "Invalid port: $Port"
}
if ($User -notmatch '^[A-Za-z0-9._-]+$') {
    throw "Invalid user: $User"
}
if ($RemoteHost -notmatch '^[A-Za-z0-9._:-]+$') {
    throw "Invalid host: $RemoteHost"
}

foreach ($tool in @("tar", "ssh", "scp")) {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        throw "Required command not found in PATH: $tool"
    }
}

$sshTarget = "$User@$RemoteHost"
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$workName = "live-xn-sync-$stamp-$PID"
$localWorkDir = Join-Path ([System.IO.Path]::GetTempPath()) $workName
$sshOptions = @(
    "-o", "BatchMode=yes",
    "-o", "ConnectTimeout=15",
    "-o", "ServerAliveInterval=15",
    "-o", "ServerAliveCountMax=3",
    "-o", "StrictHostKeyChecking=accept-new"
)

function Invoke-Native {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string[]]$ArgumentList,
        [Parameter(Mandatory = $true)][string]$Description
    )

    & $FilePath @ArgumentList
    if ($LASTEXITCODE -ne 0) {
        throw "$Description failed (exit code $LASTEXITCODE)."
    }
}

function Get-FileSha256 {
    param([Parameter(Mandatory = $true)][string]$Path)

    $sha = [System.Security.Cryptography.SHA256]::Create()
    $stream = [System.IO.File]::OpenRead($Path)
    try {
        $bytes = $sha.ComputeHash($stream)
        return ([System.BitConverter]::ToString($bytes) -replace '-', '').ToLowerInvariant()
    }
    finally {
        $stream.Dispose()
        $sha.Dispose()
    }
}

function Write-LfFile {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [AllowEmptyCollection()][string[]]$Lines = @()
    )

    $text = ($Lines -join "`n")
    if ($Lines.Count -gt 0) {
        $text += "`n"
    }
    [System.IO.File]::WriteAllText($Path, $text, (New-Object System.Text.UTF8Encoding($false)))
}

$rootFull = [System.IO.Path]::GetFullPath($projectRoot).TrimEnd('\', '/')
$localHashes = New-Object 'System.Collections.Generic.Dictionary[string,string]' ([System.StringComparer]::Ordinal)

Write-Host "[1/3] Scanning local files ..."
foreach ($file in (Get-ChildItem -LiteralPath $rootFull -Recurse -Force -File)) {
    $relative = $file.FullName.Substring($rootFull.Length).TrimStart('\', '/').Replace('\', '/')
    if ($relative -match '[\r\n]') {
        throw "Unsupported file name containing a line break: $($file.FullName)"
    }
    $localHashes[$relative] = Get-FileSha256 -Path $file.FullName
}

Write-Host "[2/3] Comparing with remote $sshTarget`:$RemotePath ..."
$remoteListCommand = "if [ -d '$RemotePath' ]; then cd '$RemotePath' && find . -type f -print0 | xargs -0 -r sha256sum; fi"
$sshPrefix = @("-p", "$Port") + $sshOptions
$remoteOutput = & ssh @sshPrefix @($sshTarget, $remoteListCommand) 2>$null
if ($LASTEXITCODE -ne 0) {
    throw "Remote scan failed (exit code $LASTEXITCODE)."
}

$remoteHashes = New-Object 'System.Collections.Generic.Dictionary[string,string]' ([System.StringComparer]::Ordinal)
foreach ($line in @($remoteOutput)) {
    if ($line -match '^([0-9a-fA-F]{64}) [ *](.+)$') {
        $hash = $Matches[1].ToLowerInvariant()
        $relative = $Matches[2]
        if ($relative.StartsWith("./")) {
            $relative = $relative.Substring(2)
        }
        $remoteHashes[$relative] = $hash
    }
}

$toUpload = New-Object 'System.Collections.Generic.List[string]'
foreach ($relative in $localHashes.Keys) {
    if (-not $remoteHashes.ContainsKey($relative) -or $remoteHashes[$relative] -ne $localHashes[$relative]) {
        $toUpload.Add($relative)
    }
}

$toDelete = New-Object 'System.Collections.Generic.List[string]'
foreach ($relative in $remoteHashes.Keys) {
    if (-not $localHashes.ContainsKey($relative)) {
        $toDelete.Add($relative)
    }
}

$toUpload.Sort([System.StringComparer]::Ordinal)
$toDelete.Sort([System.StringComparer]::Ordinal)

Write-Host ("      Local files: {0}, upload: {1}, delete: {2}" -f $localHashes.Count, $toUpload.Count, $toDelete.Count)
foreach ($relative in $toUpload) {
    Write-Host "      + $relative"
}
foreach ($relative in $toDelete) {
    Write-Host "      - $relative"
}

if ($toUpload.Count -eq 0 -and $toDelete.Count -eq 0) {
    Write-Host "Already up to date."
    return
}

if ($DryRun) {
    Write-Host "[DryRun] No changes were made."
    return
}

Write-Host "[3/3] Applying incremental sync ..."
New-Item -ItemType Directory -Path $localWorkDir -Force | Out-Null
try {
    $localArchive = Join-Path $localWorkDir "$workName.tar.gz"
    $localManifest = Join-Path $localWorkDir "$workName.paths"
    $localScript = Join-Path $localWorkDir "$workName.sh"
    $remoteArchive = "/tmp/$workName.tar.gz"
    $remoteManifest = "/tmp/$workName.paths"
    $remoteScript = "/tmp/$workName.sh"

    $localPaths = @($localHashes.Keys | Sort-Object)
    Write-LfFile -Path $localManifest -Lines $localPaths

    $uploadItems = @($localManifest, $localScript)
    if ($toUpload.Count -gt 0) {
        $fileList = Join-Path $localWorkDir "$workName.files"
        Write-LfFile -Path $fileList -Lines @($toUpload)
        Invoke-Native -FilePath "tar" -ArgumentList @("-czf", $localArchive, "-C", $rootFull, "-T", $fileList) -Description "Packaging changed files"
        $uploadItems = @($localArchive) + $uploadItems
    }

    $scriptText = @'
#!/bin/bash
set -euo pipefail
remote_path='__REMOTE_PATH__'
manifest='__REMOTE_MANIFEST__'
archive='__REMOTE_ARCHIVE__'

cleanup() {
    rm -f -- "$archive" "$manifest" "$0"
}
trap cleanup EXIT

mkdir -p -- "$remote_path"

if [ -f "$archive" ] && [ -s "$archive" ]; then
    tar -xzf "$archive" -C "$remote_path"
fi

declare -A allowed=()
while IFS= read -r rel || [ -n "$rel" ]; do
    if [ -n "$rel" ]; then
        allowed["$rel"]=1
    fi
done < "$manifest"

cd "$remote_path"
while IFS= read -r -d '' entry; do
    rel="${entry#./}"
    if [ -z "${allowed[$rel]+x}" ]; then
        rm -f -- "$entry"
    fi
done < <(find . \( -type f -o -type l \) -print0)
find . -mindepth 1 -depth -type d -empty -delete
'@
    $scriptText = $scriptText.Replace("__REMOTE_PATH__", $RemotePath)
    $scriptText = $scriptText.Replace("__REMOTE_MANIFEST__", $remoteManifest)
    $scriptText = $scriptText.Replace("__REMOTE_ARCHIVE__", $remoteArchive)
    $scriptText = $scriptText.Replace("`r`n", "`n")
    [System.IO.File]::WriteAllText($localScript, $scriptText, (New-Object System.Text.UTF8Encoding($false)))

    $scpArgs = @("-P", "$Port") + $sshOptions + $uploadItems + @("${sshTarget}:/tmp/")
    Invoke-Native -FilePath "scp" -ArgumentList $scpArgs -Description "Uploading changed files"

    $sshRunArgs = @("-p", "$Port") + $sshOptions + @($sshTarget, "bash '$remoteScript'")
    Invoke-Native -FilePath "ssh" -ArgumentList $sshRunArgs -Description "Remote sync"

    Write-Host "Done. Remote $sshTarget`:$RemotePath now matches the local project."
}
finally {
    if (Test-Path -LiteralPath $localWorkDir) {
        Remove-Item -LiteralPath $localWorkDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
