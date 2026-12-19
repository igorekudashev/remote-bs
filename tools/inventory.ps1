$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$result = Join-Path $root 'results'
New-Item -ItemType Directory -Force $result | Out-Null
$os = Get-CimInstance Win32_OperatingSystem
$hardware = Get-CimInstance Win32_ComputerSystem
$report = [ordered]@{
    date = Get-Date -Format 'yyyy-MM-dd'
    os = $os | Select-Object Caption, Version, BuildNumber
    processors = @(Get-CimInstance Win32_Processor | Select-Object Name, NumberOfCores, NumberOfLogicalProcessors)
    ramBytes = $hardware.TotalPhysicalMemory
    hypervisorPresent = $hardware.HypervisorPresent
    features = @(Get-CimInstance Win32_OptionalFeature -Filter "Name='HypervisorPlatform' OR Name='VirtualMachinePlatform' OR Name='Microsoft-Hyper-V-All' OR Name='Microsoft-Windows-Subsystem-Linux'" |
        Select-Object Name, InstallState)
    gpu = @(Get-CimInstance Win32_VideoController |
        Select-Object Name, DriverVersion, CurrentHorizontalResolution, CurrentVerticalResolution, CurrentRefreshRate)
    network = @(Get-NetAdapter -Physical | Select-Object InterfaceDescription, Status, LinkSpeed)
}
if (Get-Command nvidia-smi.exe -ErrorAction SilentlyContinue) {
    $report.nvidia = @(nvidia-smi.exe --query-gpu=name,driver_version,memory.total --format=csv)
}
if (Get-Command vulkaninfo.exe -ErrorAction SilentlyContinue) {
    $report.vulkan = @(vulkaninfo.exe --summary 2>$null | Select-String 'apiVersion|deviceName|driverInfo' |
        ForEach-Object { $_.Line.Trim() })
}
$emu = Join-Path $root '.local\sdk\emulator\emulator.exe'
if (Test-Path $emu) {
    $report.emulator = @(& $emu -accel-check)
}
if (Get-Command ffmpeg.exe -ErrorAction SilentlyContinue) {
    $report.ffmpeg = ffmpeg.exe -version | Select-Object -First 1
    foreach ($codec in 'h264_qsv', 'h264_amf', 'h264_nvenc') {
        $check = @(ffmpeg.exe -nostdin -hide_banner -loglevel error -f lavfi -i 'testsrc2=s=1280x720:r=60,format=nv12' -frames:v 8 -c:v $codec -f null - 2>&1)
        $report[$codec] = [ordered]@{ exit = $LASTEXITCODE
            messages = @($check | Select-Object -First 2 | ForEach-Object { "$_" -replace ' @ [0-9a-fA-F]+', '' })
        }
    }
}
$report | ConvertTo-Json -Depth 5 | Set-Content -Encoding utf8 -LiteralPath (Join-Path $result 'host.json')
Get-Content -LiteralPath (Join-Path $result 'host.json')
