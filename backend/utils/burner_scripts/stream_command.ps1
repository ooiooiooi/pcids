param()

$ErrorActionPreference = "Stop"
$commandLine = [string]$env:PCIDS_STREAM_CMD
if ([string]::IsNullOrWhiteSpace($commandLine)) {
    [Console]::Error.WriteLine("[ERROR] 未提供 PCIDS_STREAM_CMD，无法执行流式命令。")
    exit 2
}

$timeoutSeconds = 0
$timeoutRaw = [string]$env:PCIDS_STREAM_TIMEOUT_SECONDS
if ([string]::IsNullOrWhiteSpace($timeoutRaw)) {
    $timeoutRaw = "0"
}
[void][int]::TryParse($timeoutRaw, [ref]$timeoutSeconds)
$cmdExe = [string]$env:ComSpec
if ([string]::IsNullOrWhiteSpace($cmdExe)) {
    $cmdExe = "cmd.exe"
}

$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = $cmdExe
$psi.Arguments = "/d /s /c $commandLine"
$psi.UseShellExecute = $false
$psi.RedirectStandardOutput = $true
$psi.RedirectStandardError = $true
$psi.CreateNoWindow = $true

$proc = New-Object System.Diagnostics.Process
$proc.StartInfo = $psi

try {
    $null = $proc.Start()
    $stdoutTask = $proc.StandardOutput.ReadToEndAsync()
    $stderrTask = $proc.StandardError.ReadToEndAsync()

    $timedOut = $false
    if ($timeoutSeconds -gt 0) {
        $timedOut = -not $proc.WaitForExit($timeoutSeconds * 1000)
    } else {
        $proc.WaitForExit()
    }

    if ($timedOut) {
        try {
            & taskkill /PID $proc.Id /T /F | Out-Null
        } catch {
        }
        [Console]::Error.WriteLine("[ERROR] 脚本执行超时")
        Start-Sleep -Milliseconds 500
        exit 124
    }

    $proc.WaitForExit()
    $stdout = $stdoutTask.GetAwaiter().GetResult()
    $stderr = $stderrTask.GetAwaiter().GetResult()
    if (-not [string]::IsNullOrWhiteSpace($stdout)) {
        [Console]::Out.Write($stdout)
    }
    if (-not [string]::IsNullOrWhiteSpace($stderr)) {
        [Console]::Error.Write($stderr)
    }
    exit $proc.ExitCode
} finally {
    if ($proc) {
        $proc.Dispose()
    }
}
