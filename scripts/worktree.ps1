[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("create", "list", "remove")]
    [string]$Action,

    [string]$Branch = "",
    [string]$BaseRef = "main",
    [switch]$Force
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$WorktreeBase = Join-Path $env:USERPROFILE ".worktrees\job-hunt-automated"

function Get-SafeBranchFolder {
    param([string]$BranchName)
    if ([string]::IsNullOrWhiteSpace($BranchName)) {
        throw "-Branch is required for action '$Action'."
    }
    $trimmed = $BranchName.Trim()
    if ($trimmed.Contains("..") -or $trimmed.Contains("\") -or $trimmed.Contains(":")) {
        throw "Unsafe branch name '$BranchName'."
    }
    $safe = $trimmed -replace "[^A-Za-z0-9._-]+", "_"
    $safe = $safe.Trim("._-")
    if ([string]::IsNullOrWhiteSpace($safe)) {
        throw "Branch name '$BranchName' resolved to an empty folder name."
    }
    return $safe
}

Push-Location $RepoRoot
try {
    switch ($Action) {
        "list" {
            git worktree list
            if ($LASTEXITCODE -ne 0) {
                throw "git worktree list failed with exit code $LASTEXITCODE"
            }
        }
        "create" {
            $safeFolder = Get-SafeBranchFolder -BranchName $Branch
            if (-not (Test-Path $WorktreeBase)) {
                New-Item -ItemType Directory -Path $WorktreeBase -Force | Out-Null
            }
            $targetPath = Join-Path $WorktreeBase $safeFolder
            if (Test-Path $targetPath) {
                throw "Worktree directory already exists: $targetPath"
            }

            git show-ref --verify --quiet "refs/heads/$Branch"
            $branchExists = ($LASTEXITCODE -eq 0)
            if ($branchExists) {
                git worktree add "$targetPath" "$Branch"
            } else {
                git worktree add -b "$Branch" "$targetPath" "$BaseRef"
            }
            if ($LASTEXITCODE -ne 0) {
                throw "git worktree add failed with exit code $LASTEXITCODE"
            }
            Write-Output "Created isolated worktree outside OneDrive: $targetPath (branch=$Branch)"
        }
        "remove" {
            $safeFolder = Get-SafeBranchFolder -BranchName $Branch
            $targetPath = Join-Path $WorktreeBase $safeFolder
            if ($Force) {
                git worktree remove --force "$targetPath"
            } else {
                git worktree remove "$targetPath"
            }
            if ($LASTEXITCODE -ne 0) {
                throw "git worktree remove failed with exit code $LASTEXITCODE"
            }
            Write-Output "Removed worktree: $targetPath"
        }
    }
} finally {
    Pop-Location
}
