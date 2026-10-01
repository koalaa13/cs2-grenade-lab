# Register a scheduled task that starts a GrenadeLab server in the logged-in
# user's desktop session (with its console window), so the Mac can (re)start
# the server over SSH:  ssh you@gaming-pc "schtasks /run /tn GrenadeLabServer"
#
#   powershell -ExecutionPolicy Bypass -File D:\cs2-server\grenadelab\register-server-task.ps1
#
# The other servers (copies of the install, one per git worktree) get theirs from make-slot.ps1, e.g.
# -TaskName GrenadeLabServer-slot1 -ServerDir D:\cs2-slots\slot1 -Port 27016.
# Remove one again with: Unregister-ScheduledTask -TaskName GrenadeLabServer
param(
    [string]$TaskName = "GrenadeLabServer",
    [string]$ServerDir = "D:\cs2-server",
    [int]$Port = 27015
)
$ErrorActionPreference = "Stop"

$script = Join-Path $ServerDir "grenadelab\start-server.ps1"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`" -ServerDir `"$ServerDir`" -Port $Port"
# Interactive = runs only while the user is logged on, inside their session, so
# the server console window is visible and the user's environment (CS2_RCON_PASSWORD) applies.
$principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive
# Priority 4 = normal (the default, 7, is below normal); start-server.ps1 then raises the server itself to high.
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -Priority 4

Register-ScheduledTask -TaskName $TaskName -Action $action -Principal $principal -Settings $settings -Force | Out-Null
Write-Host "Registered task $TaskName"
