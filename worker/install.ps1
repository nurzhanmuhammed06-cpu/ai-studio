# Wayne worker for the Azure Windows VM: installs Tailscale (private network to the Wayne server),
# a portable Python and worker/agent.py, and starts the worker at every boot, before anyone logs in.
#
# Run in PowerShell as Administrator on the VM (the server prints the exact line: see docs/09-worker.md):
#   irm https://raw.githubusercontent.com/nurzhanmuhammed06-cpu/ai-studio/claude/fervent-cerf-3az1e7/worker/install.ps1 -OutFile $env:TEMP\wayne.ps1
# powershell -ExecutionPolicy Bypass -File $env:TEMP\wayne.ps1 -Core http://100.x.y.z:8787 -Token
param(
    [Parameter(Mandatory = $true)][string]$Core,
    [Parameter(Mandatory = $true)][string]$Token,
    [string]$Name = "azure-win",
    [string]$Branch = "claude/fervent-cerf-3az1e7"
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$dir = "C:\wayne-worker"
New-Item -ItemType Directory -Force $dir | Out-Null

# 1. Tailscale: the worker reaches the Wayne server over it; no ports are opened anywhere
$ts = "C:\Program Files\Tailscale\tailscale.exe"
if (-not (Test-Path $ts)) {
    Write-Host "== Installing Tailscale"
    $msi = "$env:TEMP\tailscale.msi"
    Invoke-WebRequest "https://pkgs.tailscale.com/stable/tailscale-setup-latest-amd64.msi" -OutFile $msi -UseBasicParsing
    Start-Process msiexec.exe -ArgumentList "/i `"$msi`" /qn" -Wait
}
$state = & $ts status 2>&1 | Out-String
if ($state -match "Logged out|NeedsLogin|not logged in|stopped") {
    Write-Host "== Log in to Tailscale with the SAME account as on the server: open the link below in a browser"
    & $ts up --unattended
}

# 2. Portable Python (standard library is all the worker needs)
$py = "$dir\python\python.exe"
if (-not (Test-Path $py)) {
    Write-Host "== Downloading Python"
    $zip = "$env:TEMP\python-embed.zip"
    Invoke-WebRequest "https://www.python.org/ftp/python/3.12.8/python-3.12.8-embed-amd64.zip" -OutFile $zip -UseBasicParsing
    Expand-Archive $zip "$dir\python" -Force
}

# 3. The worker itself and its settings
Write-Host "== Downloading the worker"
Invoke-WebRequest "https://raw.githubusercontent.com/nurzhanmuhammed06-cpu/ai-studio/$Branch/worker/agent.py" -OutFile "$dir\agent.py" -UseBasicParsing
@"
CORE_URL=$Core
WORKER_TOKEN=$Token
WORKER_NAME=$Name
WORK_DIR=C:\wayne-work
"@ | Set-Content "$dir\worker.env" -Encoding ASCII
icacls "$dir\worker.env" /inheritance:r /grant:r "${env:USERNAME}:F" "SYSTEM:F" "Administrators:F" | Out-Null

# 4. Start at boot as this user (Unity's licence lives in this user's profile), and at logon
Write-Host "== Enter this Windows user's password: the worker will start every time the VM boots"
$cred = Get-Credential -UserName "$env:USERDOMAIN\$env:USERNAME" -Message "Windows password (to start the Wayne worker at boot)"
$run = "`"$dir\agent.py`" --env `"$dir\worker.env`""
$action = New-ScheduledTaskAction -Execute $py -Argument $run -WorkingDirectory $dir
$triggers = @((New-ScheduledTaskTrigger -AtStartup), (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME))
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "WayneWorker" -Action $action -Trigger $triggers -Settings $settings `
    -User $cred.UserName -Password $cred.GetNetworkCredential().Password -RunLevel Highest -Force | Out-Null
Start-ScheduledTask -TaskName "WayneWorker"

Write-Host ""
Write-Host "DONE. Worker '$Name' is running and will start at every boot."
Write-Host "Check in Telegram: /workers (it should be green)."
Write-Host "Next: install Unity Hub + Unity 6 (with WebGL Build Support), Blender, GIMP 3."
Write-Host "After installing programs: Stop-ScheduledTask WayneWorker; Start-ScheduledTask WayneWorker"
