# TransNote / publish-github.ps1
# Publish the current state of "main" to GitHub as one new commit.
#
# Why not just "git push": the local history holds private material (old chat logs, the author's
# email in commits), so it never leaves this PC. Local branch "public" has its own short history
# whose files are identical to main; that is what GitHub gets.
#
#   .\app\scripts\publish-github.ps1 -MessageFile <utf-8 text file>
#   ... -DryRun     # build the commit and scan it, do not push
param(
  [Parameter(Mandatory = $true)][string]$MessageFile,
  [switch]$DryRun
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$git = Join-Path (Split-Path -Parent $root) "TransNote-开发资料\git工具\MinGit\cmd\git.exe"
if (-not (Test-Path $git)) { $git = (Get-Command git).Source }
$py = Join-Path $root "app\runtime\venv\Scripts\python.exe"

function Git { $out = & $git -C $root @args; if ($LASTEXITCODE -ne 0) { throw "git $args failed" }; $out }

if (Git status --porcelain) { throw "Uncommitted changes: save them first (git-save.ps1)." }
$tree = Git rev-parse "main^{tree}"
$parent = & $git -C $root rev-parse --verify --quiet refs/heads/public
if ($parent -and (Git rev-parse "$parent^{tree}") -eq $tree) {
  Write-Host "public already matches main"
} else {
  # GitHub's no-reply address: the real email stays out of the public history.
  $env:GIT_AUTHOR_NAME = $env:GIT_COMMITTER_NAME = "lljjll888888-commits"
  $env:GIT_AUTHOR_EMAIL = $env:GIT_COMMITTER_EMAIL = "289206436+lljjll888888-commits@users.noreply.github.com"
  $file = (Resolve-Path $MessageFile).Path
  $new = if ($parent) { Git commit-tree $tree -p $parent -F $file } else { Git commit-tree $tree -F $file }
  Git update-ref refs/heads/public $new
  Write-Host "public -> $new"
}

& $py (Join-Path $PSScriptRoot "scan_secrets.py") --git public --git-exe $git
if ($LASTEXITCODE -ne 0) { throw "Secret scan failed, nothing was pushed." }
if ($DryRun) { exit 0 }
Git push github public:main
