# Bruce worker for the owner's own laptop: it helps only when you allow it.
# - It runs only while you have started it (desktop shortcut "Bruce - allow laptop"); "Bruce - stop laptop"
#   stops it. It does not start with Windows unless you pass -AutoStart.
# - Bruce asks in Telegram before giving it each task (/laptop on = without asking, /laptop off = never).
# - It runs at low priority and pauses while the laptop is on battery.
# - A second process can see and control this screen for /pc tasks that mention the laptop: Bruce asks first,
#   risky steps (buying, deleting, sending, installing, passwords) need your "Da" in Telegram.
#
# Run in PowerShell (no Administrator needed if Tailscale is already installed and logged in):
#   irm https://raw.githubusercontent.com/nurzhanmuhammed06-cpu/ai-studio/claude/fervent-cerf-3az1e7/worker/install-laptop.ps1 -OutFile $env:TEMP\bruce-laptop.ps1
#   powershell -ExecutionPolicy Bypass -File $env:TEMP\bruce-laptop.ps1 -Core http://100.x.y.z:8787 -Token <WORKER_TOKEN>
param(
    [Parameter(Mandatory = $true)][string]$Core,
    [Parameter(Mandatory = $true)][string]$Token,
    [string]$Name = "laptop",
    [string]$Branch = "claude/fervent-cerf-3az1e7",
    [switch]$AutoStart
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$dir = "$env:LOCALAPPDATA\bruce-laptop"
New-Item -ItemType Directory -Force $dir | Out-Null

# 1. Tailscale: the private network to the Bruce server (install the app and log in with the server's account)
$ts = "C:\Program Files\Tailscale\tailscale.exe"
if (-not (Test-Path $ts)) {
    Write-Host "Tailscale is not installed. Install it from https://tailscale.com/download/windows,"
    Write-Host "log in with the SAME account as on the server, then run this script again."
    exit 1
}

# 2. Portable Python (the worker needs only the standard library)
$py = "$dir\python\python.exe"
if (-not (Test-Path $py)) {
    Write-Host "== Downloading Python"
    $zip = "$env:TEMP\python-embed.zip"
    Invoke-WebRequest "https://www.python.org/ftp/python/3.12.8/python-3.12.8-embed-amd64.zip" -OutFile $zip -UseBasicParsing
    Expand-Archive $zip "$dir\python" -Force
}

# 3. The worker and its settings (readable only by you)
Write-Host "== Downloading the worker"
Invoke-WebRequest "https://raw.githubusercontent.com/nurzhanmuhammed06-cpu/ai-studio/$Branch/worker/agent.py" -OutFile "$dir\agent.py" -UseBasicParsing
@"
CORE_URL=$Core
WORKER_TOKEN=$Token
WORKER_NAME=$Name
WORK_DIR=$env:USERPROFILE\bruce-work
"@ | Set-Content "$dir\worker.env" -Encoding ASCII
icacls "$dir\worker.env" /inheritance:r /grant:r "${env:USERNAME}:F" | Out-Null

# 4. Start / stop scripts and desktop shortcuts
$stop = @"
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" |
  Where-Object { `$_.CommandLine -like '*bruce-laptop*--laptop*' } |
  ForEach-Object { Invoke-CimMethod -InputObject `$_ -MethodName Terminate | Out-Null }
"@
$stop | Set-Content "$dir\stop.ps1" -Encoding ASCII
@"
& '$dir\stop.ps1'
Start-Process -FilePath '$dir\python\pythonw.exe' -ArgumentList '"$dir\agent.py" --env "$dir\worker.env" --laptop' -WorkingDirectory '$dir' -WindowStyle Hidden
Start-Process -FilePath '$dir\python\pythonw.exe' -ArgumentList '"$dir\agent.py" --env "$dir\worker.env" --laptop --desktop' -WorkingDirectory '$dir' -WindowStyle Hidden
"@ | Set-Content "$dir\start.ps1" -Encoding ASCII

$shell = New-Object -ComObject WScript.Shell
$desk = [Environment]::GetFolderPath("Desktop")
foreach ($item in @(@("Bruce - allow laptop", "start.ps1"), @("Bruce - stop laptop", "stop.ps1"))) {
    $lnk = $shell.CreateShortcut("$desk\$($item[0]).lnk")
    $lnk.TargetPath = "powershell.exe"
    $lnk.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$dir\$($item[1])`""
    $lnk.WorkingDirectory = $dir
    $lnk.Save()
}
if ($AutoStart) {
    $lnk = $shell.CreateShortcut("$([Environment]::GetFolderPath('Startup'))\Bruce - allow laptop.lnk")
    $lnk.TargetPath = "powershell.exe"
    $lnk.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$dir\start.ps1`""
    $lnk.Save()
}

& "$dir\start.ps1"
Write-Host ""
Write-Host "DONE. The laptop workers '$Name' (jobs; low priority, pauses on battery) and '$Name-desktop' (screen) are running."
Write-Host "Desktop shortcuts: 'Bruce - allow laptop' starts it, 'Bruce - stop laptop' stops it."
Write-Host "In Telegram: /workers shows it; /laptop on | ask | off decides how Bruce may use it."
Write-Host "Optional: install Blender, GIMP 3 or Unity here and press 'Bruce - allow laptop' again - Bruce finds them."
