# Local system-level samples only. No process names, identifiers or raw counters emitted.
$ErrorActionPreference = 'Stop'
$enginePeak = $null
$memoryPeak = $null
$samples = 0
for ($i=0; $i -lt 3; $i++) {
    try {
        $engines = @(Get-CimInstance -ClassName Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine -OperationTimeoutSec 5)
        $values = @($engines | Where-Object { $_.Name -ne '_Total' -and $_.UtilizationPercentage -ne $null } | ForEach-Object { [double]$_.UtilizationPercentage })
        if ($values.Count -gt 0) {
            $max = [double]($values | Measure-Object -Maximum).Maximum
            if ($max -ge 0 -and $max -le 100) {
                if ($null -eq $enginePeak -or $max -gt $enginePeak) { $enginePeak = $max }
                $samples++
            }
        }
    } catch { }
    try {
        $mem = @(Get-CimInstance -ClassName Win32_PerfFormattedData_GPUPerformanceCounters_GPUAdapterMemory -OperationTimeoutSec 5 | Where-Object { $_.Name -ne '_Total' -and $_.DedicatedUsage -ne $null })
        if ($mem.Count -gt 0) {
            $maxMem = [double](($mem | Measure-Object -Property DedicatedUsage -Maximum).Maximum) / 1048576
            if ($null -eq $memoryPeak -or $maxMem -gt $memoryPeak) { $memoryPeak = $maxMem }
        }
    } catch { }
    if ($i -lt 2) { Start-Sleep -Seconds 1 }
}
$result = @{gpu_samples=$samples}
if ($null -ne $enginePeak) { $result.gpu_engine_peak_pct = $enginePeak }
if ($null -ne $memoryPeak) { $result.gpu_adapter_dedicated_peak_mib = $memoryPeak }
Write-Output ('ODK_METRICS ' + ($result | ConvertTo-Json -Compress))
