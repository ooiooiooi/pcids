param(
    [Parameter(Mandatory = $true)]
    [string]$Directory
)

$ErrorActionPreference = 'Stop'

Add-Type -Namespace PcidsInstaller -Name NativeDirectory -MemberDefinition @'
    [System.Runtime.InteropServices.DllImport("kernel32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode, SetLastError = true)]
    public static extern bool RemoveDirectory(string path);
'@

function Remove-ToolsDirectory([System.IO.DirectoryInfo]$Item) {
    if ($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
        if (-not [PcidsInstaller.NativeDirectory]::RemoveDirectory($Item.FullName)) {
            throw [System.ComponentModel.Win32Exception]::new([Runtime.InteropServices.Marshal]::GetLastWin32Error())
        }
        return
    }

    foreach ($entry in $Item.EnumerateFileSystemInfos()) {
        if ($entry -is [System.IO.DirectoryInfo]) {
            Remove-ToolsDirectory $entry
        } else {
            if ($entry.IsReadOnly -and -not ($entry.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
                $entry.IsReadOnly = $false
            }
            $entry.Delete()
        }
    }
    $Item.Delete()
}

Remove-ToolsDirectory ([System.IO.DirectoryInfo]$Directory)
