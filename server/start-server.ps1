# Start the GrenadeLab CS2 dedicated server on the gaming PC.
#
#   powershell -ExecutionPolicy Bypass -File D:\cs2-server\grenadelab\start-server.ps1
#   powershell -ExecutionPolicy Bypass -File D:\cs2-server\grenadelab\start-server.ps1 -Update
#
# Needs the CS2_RCON_PASSWORD environment variable (setx CS2_RCON_PASSWORD "...").
param(
    [string]$ServerDir = "D:\cs2-server",
    [string]$SteamCmd = "D:\steamcmd\steamcmd.exe",
    [string]$Map = "de_mirage",
    [int]$Port = 27015,
    [switch]$Update
)
$ErrorActionPreference = "Stop"

if (-not $env:CS2_RCON_PASSWORD) {
    throw "Set CS2_RCON_PASSWORD first: setx CS2_RCON_PASSWORD `"<letters and digits>`", then open a new terminal."
}

if ($Update) {
    & $SteamCmd +force_install_dir $ServerDir +login anonymous +app_update 730 validate +quit
}

# Every CS2 update overwrites gameinfo.gi and drops the Metamod line, which
# silently starts the server without any plugins. Re-add it when missing.
$gameinfo = Join-Path $ServerDir "game\csgo\gameinfo.gi"
$content = Get-Content $gameinfo -Raw
if ($content -notmatch "csgo/addons/metamod") {
    $content = $content -replace "(\r?\n[ \t]*)(Game_LowViolence[ \t]+csgo_lv)", "`$1`$2`$1Game`tcsgo/addons/metamod"
    if ($content -notmatch "csgo/addons/metamod") {
        throw "Could not find the Game_LowViolence line in $gameinfo - add 'Game csgo/addons/metamod' by hand."
    }
    Set-Content -Path $gameinfo -Value $content -NoNewline
    Write-Host "Re-added Metamod to gameinfo.gi"
}

$exe = Join-Path $ServerDir "game\bin\win64\cs2.exe"
$arguments = @(
    "-dedicated", "-insecure", "-usercon", "-console",
    # Copy the console to game\csgo\console.log so it can be read remotely.
    "-condebug",
    # Without +ip the server binds RCON (TCP) to one LAN address only, so the
    # Mac can't reach it over Tailscale. The A5 firewall rules still limit who can connect.
    "+ip", "0.0.0.0",
    "-port", $Port,
    "+sv_lan", "1",
    "+sv_hibernate_when_empty", "0",
    "+rcon_password", $env:CS2_RCON_PASSWORD,
    "+map", $Map,
    "+exec", "grenadelab.cfg"
)
$server = Start-Process -FilePath $exe -ArgumentList $arguments -WorkingDirectory (Split-Path $exe) -PassThru
# High priority: with the CS2 game running on the same PC at normal priority, a server below it (the scheduled task
# starts it below normal) gets its ticks late - slow motion in the game and "slow server tick" warnings (2026-09-28).
# The server needs ~half a core; the game can spare it.
$server.PriorityClass = "High"
Write-Host "CS2 server starting on port $Port with $Map (it opens its own console window)."
