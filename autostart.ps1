# Registers (or with -Remove, deletes) the Windows tasks that start Market Desk by itself.
param([switch]$Remove)
$ErrorActionPreference = 'Stop'
$names = 'Market Desk', 'Market Desk Wake', 'Market Desk Sign-in'
foreach ($name in $names) {
    if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
    }
}
if ($Remove) { 'Removed. A running service keeps going until you sign out.'; return }

$root = $PSScriptRoot
$user = "$env:USERDOMAIN\$env:USERNAME"
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$serve = New-ScheduledTaskAction -Execute "$root\.venv\Scripts\pythonw.exe" -Argument "-B `"$root\desk.py`" serve" -WorkingDirectory $root
$common = @{ AllowStartIfOnBatteries = $true; DontStopIfGoingOnBatteries = $true; StartWhenAvailable = $true
             ExecutionTimeLimit = [TimeSpan]::Zero; MultipleInstances = 'IgnoreNew' }

# 1) at sign-in, and every 5 minutes as a watchdog (a second copy exits at once)
$logon = New-ScheduledTaskTrigger -AtLogOn -User $user
$watch = New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName 'Market Desk' -Action $serve -Trigger $logon, $watch -Principal $principal `
    -Settings (New-ScheduledTaskSettingsSet @common) | Out-Null

# 2) weekdays 08:15: wake the laptop from sleep or hibernate
$wake = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At 08:15
Register-ScheduledTask -TaskName 'Market Desk Wake' -Action $serve -Trigger $wake -Principal $principal `
    -Settings (New-ScheduledTaskSettingsSet @common -WakeToRun) | Out-Null

# 3) at sign-in: DHI Orbit, and the dashboard
$open = "Start-Process '$env:USERPROFILE\.local\bin\dhi-orbit.exe' -WindowStyle Hidden; Start-Sleep 20; " +
        "Start-Process 'http://127.0.0.1:8790/'"
$session = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -WindowStyle Hidden -Command `"$open`""
Register-ScheduledTask -TaskName 'Market Desk Sign-in' -Action $session -Trigger $logon -Principal $principal `
    -Settings (New-ScheduledTaskSettingsSet @common) | Out-Null

Get-ScheduledTask -TaskName 'Market Desk*' | Select-Object TaskName, State
