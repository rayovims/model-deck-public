param(
    [Parameter(Mandatory=$true)][ValidateSet('start','stop')][string]$Action,
    [Parameter(Mandatory=$true)][ValidateRange(1024,65535)][int]$Port,
    [Parameter(Mandatory=$true)][string]$Root,
    [Parameter(Mandatory=$true)][string]$TaskName
)
$ErrorActionPreference = 'Stop'
$expected = [IO.Path]::GetFullPath((Join-Path $Root 'python_embeded\python.exe'))
$listeners = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
$owners = @($listeners | Select-Object -ExpandProperty OwningProcess -Unique)
foreach ($processId in $owners) {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$processId"
    if (!$process -or $process.ExecutablePath -ne $expected -or
        $process.CommandLine -notmatch 'ComfyUI[\\/]main\.py' -or
        $process.CommandLine -notmatch "--port\s+$Port(?:\s|$)") {
        throw "Port $Port belongs to an unexpected process; refusing service control."
    }
}
if ($Action -eq 'start') {
    if (!$owners.Count) { Start-ScheduledTask -TaskName $TaskName }
} else {
    # Never stop all Python processes or the other GPU's listener.
    Stop-ScheduledTask -TaskName $TaskName
    foreach ($processId in $owners) {
        Stop-Process -Id $processId -ErrorAction SilentlyContinue
    }
}
