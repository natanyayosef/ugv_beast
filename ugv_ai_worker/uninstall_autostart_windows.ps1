# ==============================================================================
# uninstall_autostart_windows.ps1
# Stops the silent UGV Beast AI background service and removes Windows autostart.
# ==============================================================================
$RunKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$RegName = "UGVBeastAiWorker"

try {
    Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:5055/shutdown" -TimeoutSec 2 | Out-Null
} catch {}

if (Get-ItemProperty -Path $RunKey -Name $RegName -ErrorAction SilentlyContinue) {
    Remove-ItemProperty -Path $RunKey -Name $RegName
    Write-Host "Removed $RegName from Windows startup and stopped background service."
} else {
    Write-Host "Background service stopped (no startup entry was registered)."
}
