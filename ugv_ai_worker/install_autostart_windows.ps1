# ==============================================================================
# install_autostart_windows.ps1
# Registers the UGV Beast AI Service to start silently at Windows login
# (using windowless pythonw.exe — zero terminal window, 0% GPU in standby)
# and launches it immediately as an independent background process.
# ==============================================================================
$ErrorActionPreference = "Stop"

$WorkerDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonwPath = Join-Path $WorkerDir ".venv\Scripts\pythonw.exe"
$ScriptPath = Join-Path $WorkerDir "ai_worker.py"

if (-not (Test-Path $PythonwPath)) {
    throw "pythonw.exe not found at $PythonwPath"
}

$RunKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$RegName = "UGVBeastAiWorker"
$CmdLine = "`"$PythonwPath`" `"$ScriptPath`" --daemon"

Set-ItemProperty -Path $RunKey -Name $RegName -Value $CmdLine
Write-Host "[1/2] Registered silent Windows startup service ($RegName)."

# Spawn detached via WMI Win32_Process so it survives independent of any parent shell
$StartupCfg = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ ShowWindow = [uint16]0 }
$ProcRes = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
    CommandLine = $CmdLine
    CurrentDirectory = $WorkerDir
    ProcessStartupInformation = $StartupCfg
}
if ($ProcRes.ReturnValue -ne 0) {
    Start-Process -FilePath $PythonwPath -ArgumentList @($ScriptPath, "--daemon") -WorkingDirectory $WorkerDir
}

$resp = $null
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Milliseconds 500
    try {
        $resp = Invoke-RestMethod -Uri "http://127.0.0.1:5055/status" -TimeoutSec 2
        if ($resp.ok) { break }
    } catch {}
}

if (-not $resp -or -not $resp.ok) {
    throw "Background AI service did not respond on 127.0.0.1:5055 within 10s."
}

Write-Host "[2/2] Background AI service is active (PID detached, GPU loaded: $($resp.gpu_loaded), Device: $($resp.device))."
