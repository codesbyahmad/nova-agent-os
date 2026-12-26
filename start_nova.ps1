param(
  [ValidateSet("start", "stop", "status", "restart", "watch")]
  [string]$Action = "start",
  [int]$Port = 0,
  [string]$HostAddress = "",
  [switch]$Browser,
  [switch]$NoHud,
  [switch]$NoBrowser,
  [switch]$Foreground,
  [switch]$VerboseLauncher
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Launcher = Join-Path $Root "scripts\nova_launcher.py"

$Python = $env:NOVA_PYTHON
if (-not $Python -or -not (Test-Path $Python)) {
  $Candidates = @(
    (Join-Path $Root "hub\venv\Scripts\python.exe"),
    (Join-Path $Root "venv\Scripts\python.exe"),
    (Join-Path $HOME "nova_agent_os\hub\venv\Scripts\python.exe")
  )
  $Python = ($Candidates | Where-Object { Test-Path $_ } | Select-Object -First 1)
  if (-not $Python) { $Python = "python" }
}

$LauncherArgs = @($Launcher, $Action)
if ($Port -gt 0) { $LauncherArgs += @("--port", "$Port") }
if ($HostAddress) { $LauncherArgs += @("--host", $HostAddress) }
if ($Browser) { $LauncherArgs += "--browser" }
if ($NoHud) { $LauncherArgs += "--no-hud" }
if ($NoBrowser) { $LauncherArgs += "--no-browser" }
if ($Foreground) { $LauncherArgs += "--foreground" }
if ($VerboseLauncher) { $LauncherArgs += "--verbose" }

& $Python @LauncherArgs
exit $LASTEXITCODE
