# Register a scheduled task that starts the GrenadeLab server in the logged-in
# user's desktop session (with its console window), so the Mac can (re)start
# the server over SSH:  ssh you@gaming-pc "schtasks /run /tn GrenadeLabServer"
#
#   powershell -ExecutionPolicy Bypass -File D:\cs2-server\grenadelab\register-server-task.ps1
#
# Remove it again with: Unregister-ScheduledTask -TaskName GrenadeLabServer
param(
    [string]$ScriptsDir = "D:\cs2-server\grenadelab"
)
$ErrorActionPreference = "Stop"

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$ScriptsDir\start-server.ps1`""
# Interactive = runs only while the user is logged on, inside their session, so
# the server console window is visible and the user's environment (CS2_RCON_PASSWORD) applies.
$principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive
# Priority 4 = normal (the default, 7, is below normal); start-server.ps1 then raises the server itself to high.
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -Priority 4

Register-ScheduledTask -TaskName "GrenadeLabServer" -Action $action -Principal $principal -Settings $settings -Force | Out-Null
Write-Host "Registered task GrenadeLabServer"
