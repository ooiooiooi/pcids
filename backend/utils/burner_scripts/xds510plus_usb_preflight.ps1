
$ErrorActionPreference = "Continue"
$expectedPhysicalLocation = [string]$env:BURNER_PORT
$expectedInstanceAnchor = [string]$env:BURNER_LOCATION
if ([string]::IsNullOrWhiteSpace($expectedPhysicalLocation) -and $expectedInstanceAnchor -like "Port_#*") {
    $expectedPhysicalLocation = $expectedInstanceAnchor
}
if ([string]::IsNullOrWhiteSpace($expectedInstanceAnchor) -and -not [string]::IsNullOrWhiteSpace($expectedPhysicalLocation) -and $expectedPhysicalLocation -notlike "Port_#*") {
    $expectedInstanceAnchor = $expectedPhysicalLocation
}
$knownHardwareIds = @("USB\VID_0547&PID_1020")
$driverPatterns = @("SEED International", "EZUSBPLUS", "SEED USB2.0 PLUS Emulator")

function Write-Line([string]$Text) {
    [Console]::Out.WriteLine($Text)
}

function Join-Values($Value) {
    if ($null -eq $Value) { return "" }
    if ($Value -is [array]) { return (($Value | ForEach-Object { [string]$_ }) -join ", ") }
    return [string]$Value
}

function Get-ProblemName($Code) {
    if ($null -eq $Code -or $Code -eq "") { return "" }
    $map = @{
        0 = "CM_PROB_NONE";
        10 = "CM_PROB_FAILED_START";
        14 = "CM_PROB_NEED_RESTART";
        18 = "CM_PROB_REINSTALL";
        22 = "CM_PROB_DISABLED";
        28 = "CM_PROB_FAILED_INSTALL";
        31 = "CM_PROB_FAILED_ADD";
        39 = "CM_PROB_DRIVER_FAILED_LOAD";
        43 = "CM_PROB_FAILED_POST_START";
    }
    $intCode = -1
    if ([int]::TryParse([string]$Code, [ref]$intCode) -and $map.ContainsKey($intCode)) {
        return $map[$intCode]
    }
    return "CM_PROB_$Code"
}

function Get-DevicePropertyValue([string]$InstanceId, [string]$KeyName) {
    try {
        $prop = Get-PnpDeviceProperty -InstanceId $InstanceId -KeyName $KeyName -ErrorAction Stop
        return $prop.Data
    } catch {
        return $null
    }
}

function Test-ContainsAny([string]$Text, [string[]]$Patterns) {
    foreach ($pattern in $Patterns) {
        if ($Text -like "*$pattern*") {
            return $true
        }
    }
    return $false
}

Write-Line "[INFO] XDS510plus Windows USB/driver precheck"
if ([string]::IsNullOrWhiteSpace($expectedPhysicalLocation)) {
    Write-Line "[WARN] 当前 burner 未配置物理位置，改按 XDS510plus 已知 USB Hardware ID 扫描。"
} else {
    Write-Line "[INFO] 当前 burner 绑定的物理位置: $expectedPhysicalLocation"
}
if (-not [string]::IsNullOrWhiteSpace($expectedInstanceAnchor)) {
    Write-Line "[INFO] 当前 burner 绑定的实例锚点: $expectedInstanceAnchor"
}

$queries = @(
    "PNPDeviceID LIKE 'USB\\VID_0547%'"
)
$entities = @()
foreach ($query in $queries) {
    try {
        $entities += @(Get-CimInstance Win32_PnPEntity -Filter $query -ErrorAction Stop)
    } catch {
        Write-Line "[WARN] Win32_PnPEntity 查询失败: $($_.Exception.Message)"
    }
}

$records = @()
foreach ($entity in $entities) {
    $instanceId = [string]$entity.PNPDeviceID
    if ([string]::IsNullOrWhiteSpace($instanceId)) { continue }
    $hardwareIds = Get-DevicePropertyValue $instanceId "DEVPKEY_Device_HardwareIds"
    if ($null -eq $hardwareIds -and $entity.HardwareID) {
        $hardwareIds = @($entity.HardwareID)
    }
    $locationInfo = [string](Get-DevicePropertyValue $instanceId "DEVPKEY_Device_LocationInfo")
    $driverInf = [string](Get-DevicePropertyValue $instanceId "DEVPKEY_Device_DriverInfPath")
    $driverProvider = [string](Get-DevicePropertyValue $instanceId "DEVPKEY_Device_DriverProvider")
    $service = [string](Get-DevicePropertyValue $instanceId "DEVPKEY_Device_Service")
    if ([string]::IsNullOrWhiteSpace($service)) {
        $service = [string]$entity.Service
    }
    $problemCode = Get-DevicePropertyValue $instanceId "DEVPKEY_Device_ProblemCode"
    if ($null -eq $problemCode -or $problemCode -eq "") {
        $problemCode = $entity.ConfigManagerErrorCode
    }
    $hardwareText = Join-Values $hardwareIds
    $driverText = @(
        [string]$entity.Name,
        [string]$entity.Manufacturer,
        [string]$entity.Service,
        $service,
        $driverInf,
        $driverProvider,
        $hardwareText
    ) -join " | "
    $matchesLocation = -not [string]::IsNullOrWhiteSpace($expectedPhysicalLocation) -and $locationInfo -ieq $expectedPhysicalLocation
    $matchesInstance = -not [string]::IsNullOrWhiteSpace($expectedInstanceAnchor) -and (
        $instanceId -ieq $expectedInstanceAnchor -or
        $locationInfo -ieq $expectedInstanceAnchor
    )
    $matchesKnownHardware = Test-ContainsAny $hardwareText $knownHardwareIds
    $boundToSeed = Test-ContainsAny $driverText $driverPatterns
    $records += [pscustomobject]@{
        InstanceId = $instanceId
        Location = $locationInfo
        HardwareIds = $hardwareText
        Status = [string]$entity.Status
        ProblemCode = $problemCode
        ProblemName = Get-ProblemName $problemCode
        Service = $service
        DriverInf = $driverInf
        DriverProvider = $driverProvider
        BoundToSeed = $boundToSeed
        MatchesLocation = $matchesLocation
        MatchesInstance = $matchesInstance
        MatchesKnownHardware = $matchesKnownHardware
    }
}

$locationRecords = @($records | Where-Object { $_.MatchesLocation })
$instanceRecords = @($records | Where-Object { $_.MatchesInstance })
if (-not [string]::IsNullOrWhiteSpace($expectedPhysicalLocation)) {
    if ($locationRecords.Count -gt 0) {
        Write-Line "[INFO] 在该物理位置检测到 USB 设备: 是"
    } else {
        Write-Line "[INFO] 在该物理位置检测到 USB 设备: 否"
    }
}
if (-not [string]::IsNullOrWhiteSpace($expectedInstanceAnchor)) {
    if ($instanceRecords.Count -gt 0) {
        Write-Line "[INFO] 在实例锚点命中 XDS510plus 设备: 是"
    } else {
        Write-Line "[INFO] 在实例锚点命中 XDS510plus 设备: 否"
    }
}

$selected = @()
if ($locationRecords.Count -gt 0) {
    $selected = @($locationRecords)
} elseif ($instanceRecords.Count -gt 0) {
    $selected = @($instanceRecords)
} else {
    $selected = @($records | Where-Object { $_.MatchesKnownHardware })
}

if ($selected.Count -eq 0) {
    Write-Line "[ERROR] 未检测到 XDS510plus USB 设备。"
    if (-not [string]::IsNullOrWhiteSpace($expectedPhysicalLocation)) {
        Write-Line "[ERROR] 物理位置: $expectedPhysicalLocation"
    }
    if (-not [string]::IsNullOrWhiteSpace($expectedInstanceAnchor)) {
        Write-Line "[ERROR] 实例锚点: $expectedInstanceAnchor"
    }
    Write-Line "[ERROR] 处理建议: 请确认 XDS510plus 已插入当前 Windows 主机，并检查 USB 线缆/Hub/端口。"
    exit 3
}

$hasBoundDevice = $false
$hasDriverFailure = $false
foreach ($item in $selected) {
    Write-Line "[INFO] XDS510plus 设备实例ID: $($item.InstanceId)"
    Write-Line "[INFO] 物理位置: $($item.Location)"
    Write-Line "[INFO] Hardware IDs: $($item.HardwareIds)"
    Write-Line "[INFO] 当前状态: $($item.ProblemName) ($($item.Status))"
    Write-Line "[INFO] Driver INF: $($item.DriverInf)"
    Write-Line "[INFO] Driver Provider: $($item.DriverProvider)"
    Write-Line "[INFO] Service: $($item.Service)"
    Write-Line "[INFO] 已绑定 SEED/EZUSBPLUS 驱动: $($item.BoundToSeed)"
    if ($item.BoundToSeed -and (
        [string]$item.ProblemName -eq "CM_PROB_NONE" -or
        [string]$item.ProblemCode -eq "0" -or
        [string]::IsNullOrWhiteSpace([string]$item.ProblemCode) -or
        [string]$item.Status -eq "OK"
    )) {
        $hasBoundDevice = $true
    }
    if (-not $item.BoundToSeed -or ([string]$item.ProblemName -ne "CM_PROB_NONE" -and -not [string]::IsNullOrWhiteSpace([string]$item.ProblemName))) {
        $hasDriverFailure = $true
    }
}

if ($hasBoundDevice) {
    Write-Line "[INFO] SEED XDS510Plus 已绑定 EZUSBPLUS 驱动，继续执行烧录命令。"
    exit 0
}

if ($hasDriverFailure) {
    $first = $selected[0]
    Write-Line "[ERROR] 检测到 XDS510plus 物理在线，但 Windows 未正确绑定驱动。"
    Write-Line "[ERROR] 物理位置: $($first.Location)"
    Write-Line "[ERROR] 实例ID: $($first.InstanceId)"
    Write-Line "[ERROR] Hardware IDs: $($first.HardwareIds)"
    Write-Line "[ERROR] 当前状态: $($first.ProblemName) ($($first.Status))"
    Write-Line "[ERROR] 失败原因: Windows 未正确绑定 SEED EZUSBPLUS 驱动。"
    Write-Line "[ERROR] 处理建议: 请安装 SEED XDS510Plus 官方驱动后重新插拔烧录器。"
    exit 2
}

Write-Line "[ERROR] XDS510plus USB 预检查无法确认驱动绑定状态，已停止以避免继续产生模糊连接失败。"
exit 2
