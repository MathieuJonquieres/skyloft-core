# Push the current branch to the dev VM, sync dependencies, restart the core and prove it.
#
#   .\scripts\vm\deploy.ps1                 # uses $env:SKYLOFT_VM_HOST
#   .\scripts\vm\deploy.ps1 -Vm 192.0.2.128
#
# Refuses on a dirty working tree: git is the transport, so uncommitted work would silently
# not arrive. See docs/planning/environments.md.

[CmdletBinding()]
param(
    [string]$Vm = $env:SKYLOFT_VM_HOST,
    [string]$User = 'skyloft',
    [int]$Port = 8000,
    [string]$Remote = 'vm',
    [switch]$SkipDeps
)

$ErrorActionPreference = 'Stop'
$repo = Resolve-Path (Join-Path $PSScriptRoot '..\..')

if (-not $Vm) {
    throw "no VM address: set `$env:SKYLOFT_VM_HOST or pass -Vm`n  hint: on the VM, run: ip -4 addr show"
}

Write-Host "== working tree" -ForegroundColor Cyan
$dirty = & git -C $repo status --porcelain
if ($dirty) {
    throw "uncommitted changes: commit or stash first, git is the transport`n$dirty"
}

Write-Host "== ssh $User@$Vm" -ForegroundColor Cyan
& ssh -o BatchMode=yes -o ConnectTimeout=5 "$User@$Vm" 'true'
if ($LASTEXITCODE -ne 0) {
    throw "cannot reach $User@$Vm`n  hint: is the VM running? right address from 'ip -4 addr show'? key in ~/.ssh/config?"
}

Write-Host "== git push $Remote" -ForegroundColor Cyan
& git -C $repo push --quiet $Remote "HEAD:main"
if ($LASTEXITCODE -ne 0) { throw "push failed`n  hint: git remote add $Remote ${User}@${Vm}:/srv/skyloft.git" }

if (-not $SkipDeps) {
    Write-Host "== uv sync" -ForegroundColor Cyan
    & ssh "$User@$Vm" 'cd /srv/skyloft && ~/.local/bin/uv sync --quiet --extra dev'
    if ($LASTEXITCODE -ne 0) { throw "uv sync failed on the VM (dependency change?)" }
}

Write-Host "== restart" -ForegroundColor Cyan
& ssh "$User@$Vm" 'sudo systemctl restart skyloft.service'
if ($LASTEXITCODE -ne 0) { throw "restart failed`n  hint: ssh $User@$Vm 'sudo journalctl -u skyloft -n 50 --no-pager'" }

Write-Host "== health" -ForegroundColor Cyan
$health = $null
foreach ($attempt in 1..10) {
    try {
        $health = Invoke-RestMethod -Uri "http://${Vm}:${Port}/api/health" -TimeoutSec 3
        break
    } catch {
        Start-Sleep -Milliseconds 500
    }
}
if (-not $health) { throw "no answer on http://${Vm}:${Port}/api/health`n  hint: ssh $User@$Vm 'journalctl -u skyloft -n 50 --no-pager'" }

Write-Host "ok $($health.status) $($health.version) -> http://${Vm}:${Port}" -ForegroundColor Green
