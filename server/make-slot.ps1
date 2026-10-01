# Create, or bring up to date, a copy of the CS2 server install for another GrenadeLab server: one per git worktree
# (grenadelab/slots.py, server/slots.json). CounterStrikeSharp loads whatever plugin is in its install's plugins
# folder, so servers with different plugins need installs of their own.
#
# From the Mac:  python -m grenadelab.slots setup slot1   (copies this script to the main install, runs it over SSH)
#
# Safe to run again. After a CS2 update, update the main install (start-server.ps1 -Update), stop the copies and run
# it for each: it copies what changed and keeps what belongs to the copy (its plugin and plugin config, the cfg files
# and start script its branch deployed, its logs). Needs Administrator, for the URL reservation and the firewall rules
# (an admin account's SSH session has it).
param(
    [Parameter(Mandatory)] [string]$Name,
    [Parameter(Mandatory)] [string]$Dir,
    [Parameter(Mandatory)] [int]$Port,
    [Parameter(Mandatory)] [int]$ApiPort,
    [Parameter(Mandatory)] [string]$Task,
    [string]$From = "D:\cs2-server"
)
$ErrorActionPreference = "Stop"
$Dir = [IO.Path]::GetFullPath($Dir)
$From = [IO.Path]::GetFullPath($From)
if ($Dir -eq $From) {
    throw "$Name can't be the main install itself"
}
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    throw "run this as Administrator (it adds a URL reservation and firewall rules)"
}
$exe = Join-Path $Dir "game\bin\win64\cs2.exe"
if (Get-Process cs2 -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe }) {
    throw "$Name is running: stop it first (files in use can't be updated)"
}

# The copy's own, never copied over or removed. robocopy matches /XD against source and destination paths, so both.
$css = "game\csgo\addons\counterstrikesharp"
$own = @("$css\plugins\GrenadeLab", "$css\configs\plugins\GrenadeLab", "$css\logs", "grenadelab")
$ownDirs = foreach ($d in $own) { Join-Path $From $d; Join-Path $Dir $d }
$ownFiles = @("grenadelab.cfg", "gamemode_competitive_server.cfg", "console.log")
Write-Host "${Name}: copying $From to $Dir"
robocopy $From $Dir /MIR /MT:16 /R:2 /W:2 /NFL /NDL /NP /NJH /XD @ownDirs /XF @ownFiles
# robocopy: below 8 is success (1 = files copied, 2 = extra files removed, ...).
if ($LASTEXITCODE -ge 8) {
    throw "robocopy failed with exit code $LASTEXITCODE"
}

# A new copy starts with main's plugin, cfg files and start script, so it runs before its branch deploys.
foreach ($relative in @("$css\plugins\GrenadeLab", "game\csgo\cfg\grenadelab.cfg",
                        "game\csgo\cfg\gamemode_competitive_server.cfg", "grenadelab\start-server.ps1")) {
    $target = Join-Path $Dir $relative
    if (-not (Test-Path $target)) {
        New-Item -ItemType Directory -Force -Path (Split-Path $target) | Out-Null
        Copy-Item -Recurse (Join-Path $From $relative) $target
    }
}

# Main's plugin config (the token), with this server's API port.
$configPath = "$css\configs\plugins\GrenadeLab\GrenadeLab.json"
$config = Get-Content (Join-Path $From $configPath) -Raw | ConvertFrom-Json
$config.Port = $ApiPort
New-Item -ItemType Directory -Force -Path (Split-Path (Join-Path $Dir $configPath)) | Out-Null
$config | ConvertTo-Json | Set-Content -Path (Join-Path $Dir $configPath) -Encoding ascii

# Let the plugin listen on its port without Administrator (as for 8080 in docs/server-setup.md, A5).
$url = "http://+:$ApiPort/"
if (-not ((netsh http show urlacl url=$url) -match [regex]::Escape($url))) {
    netsh http add urlacl url=$url 'sddl=D:(A;;GX;;;WD)' | Out-Null
    if ($LASTEXITCODE) {
        throw "netsh http add urlacl url=$url failed"
    }
}
# Only Tailscale and the home network, as for the main server.
foreach ($rule in @(@{ Name = "CS2 RCON (GrenadeLab $Name)"; Port = $Port }, @{ Name = "GrenadeLab API ($Name)"; Port = $ApiPort })) {
    if (-not (Get-NetFirewallRule -DisplayName $rule.Name -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -DisplayName $rule.Name -Direction Inbound -Protocol TCP -LocalPort $rule.Port `
            -RemoteAddress 100.64.0.0/10, LocalSubnet -Action Allow | Out-Null
    }
}

& (Join-Path $PSScriptRoot "register-server-task.ps1") -TaskName $Task -ServerDir $Dir -Port $Port
Write-Host "${Name} ready: $Dir, game port $Port, API port $ApiPort. Start it: schtasks /run /tn $Task"
