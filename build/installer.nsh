!include "LogicLib.nsh"

!ifndef BUILD_UNINSTALLER
!include "nsDialogs.nsh"
Var pcidsClearInstallData
Var pcidsClearDataCheckbox
Var pcidsDeleteTools
Var pcidsDeleteToolsCheckbox
Var pcidsToolsStaging

!macro customPageAfterChangeDir
  Page custom PcidsDataPageCreate PcidsDataPageLeave

Function PcidsDataPageCreate
  !insertmacro MUI_HEADER_TEXT "历史数据和工具" "选择本次安装要清理的内容。"
  nsDialogs::Create 1018
  Pop $0
  ${If} $0 == error
    Abort
  ${EndIf}
  ${NSD_CreateLabel} 0 0 100% 24u "默认保留上一次安装的历史数据，包括烧录任务、履历和本地下载。"
  Pop $0
  ${NSD_CreateCheckbox} 0 34u 100% 12u "清除历史数据"
  Pop $pcidsClearDataCheckbox
  ${NSD_SetState} $pcidsClearDataCheckbox $pcidsClearInstallData
  ${NSD_CreateLabel} 0 54u 100% 24u "选中后将重置安装目录中的应用数据。现有离线授权和本机部署配置会保留。"
  Pop $0
  ${NSD_CreateCheckbox} 0 84u 100% 12u "删除 tools"
  Pop $pcidsDeleteToolsCheckbox
  ${NSD_SetState} $pcidsDeleteToolsCheckbox $pcidsDeleteTools
  ${NSD_CreateLabel} 0 102u 100% 24u "选中后将删除安装目录下的 resources\tools。默认保留已部署的工具。"
  Pop $0
  nsDialogs::Show
FunctionEnd

Function PcidsDataPageLeave
  ${NSD_GetState} $pcidsClearDataCheckbox $pcidsClearInstallData
  ${NSD_GetState} $pcidsDeleteToolsCheckbox $pcidsDeleteTools
  ${If} $pcidsClearInstallData == ${BST_CHECKED}
    MessageBox MB_YESNO|MB_ICONEXCLAMATION|MB_DEFBUTTON2 "确定清除 PCIDS 的历史数据吗？此操作无法撤销。" IDYES +2
    Abort
  ${EndIf}
FunctionEnd
!macroend
!endif

!macro CloseRunningPcidsProcesses
  DetailPrint "Closing running PCIDS processes..."
  ExecWait '"$SYSDIR\taskkill.exe" /F /T /IM "程控安装部署系统.exe"' $8
  ExecWait '"$SYSDIR\taskkill.exe" /F /T /IM "嵌入式软件安装性测试工具.exe"' $8
  ExecWait '"$SYSDIR\taskkill.exe" /F /T /IM "pcids_backend.exe"' $8
  Sleep 1000
!macroend

!macro customInit
  StrCpy $pcidsClearInstallData ${BST_UNCHECKED}
  StrCpy $pcidsDeleteTools ${BST_UNCHECKED}
!macroend

!ifndef BUILD_UNINSTALLER
!macro customCheckAppRunning
  !insertmacro CloseRunningPcidsProcesses
  ; Stage the tools before the previous uninstaller removes its resources.
  ReadRegStr $R6 SHELL_CONTEXT "${INSTALL_REGISTRY_KEY}" InstallLocation
  ${If} $R6 != ""
    !insertmacro StagePcidsTools "$R6"
  ${EndIf}
!macroend
!endif

; electron-builder calls this hook before removing $INSTDIR. Defining it also
; replaces the template's default recursive removal, so keep that final RMDir.
!macro customRemoveFiles
  IfFileExists "$INSTDIR\data\*.*" 0 pcids_remove_install_files
    ReadRegStr $1 HKLM "SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders" "Common AppData"
    StrCpy $0 "$1\PCIDS-InstallDataBackup"
    CreateDirectory "$0"
    DetailPrint "Preserving PCIDS data before uninstall or upgrade..."
    ExecWait '"$SYSDIR\robocopy.exe" "$INSTDIR\data" "$0" /MIR /COPY:DAT /DCOPY:DAT /R:1 /W:1' $9
    ${If} $9 >= 8
      MessageBox MB_ICONSTOP "Failed to preserve PCIDS data. Uninstall has been stopped. Robocopy exit code: $9$\r$\nSource: $INSTDIR\data$\r$\nBackup: $0"
      Abort
    ${EndIf}
    ${If} ${FileExists} "$INSTDIR\data\app_data.db"
      ${IfNot} ${FileExists} "$0\app_data.db"
        MessageBox MB_ICONSTOP "PCIDS database backup verification failed: $0\app_data.db"
        Abort
      ${EndIf}
    ${EndIf}
  pcids_remove_install_files:
  RMDir /r "$INSTDIR"
!macroend

!macro RequirePlainPcidsDirectory DIRECTORY ERROR_MESSAGE
  ${If} ${FileExists} "${DIRECTORY}\*.*"
    System::Call 'kernel32::GetFileAttributesW(w "${DIRECTORY}") i .r9'
    IntOp $9 $9 & 0x400
    ${If} $9 != 0
      MessageBox MB_ICONSTOP "${ERROR_MESSAGE}$\r$\n${DIRECTORY}"
      Abort
    ${EndIf}
  ${EndIf}
!macroend

!macro StagePcidsTools PREVIOUS_INSTALL
  !insertmacro RequirePlainPcidsDirectory "${PREVIOUS_INSTALL}" "无法处理工具：原安装目录使用了目录链接。"
  !insertmacro RequirePlainPcidsDirectory "${PREVIOUS_INSTALL}\resources" "无法处理工具：原 resources 目录使用了目录链接。"
  StrCpy $R7 "${PREVIOUS_INSTALL}.pcids-tools-backup"
  !insertmacro RequirePlainPcidsDirectory "$R7" "无法暂存工具：暂存目录使用了目录链接。"
  ${If} ${FileExists} "$R7\.pcids-tools-staging"
    StrCpy $pcidsToolsStaging "$R7"
  ${EndIf}
  ${If} ${FileExists} "${PREVIOUS_INSTALL}\resources\tools\*.*"
    ; Keep the backup on the old volume so staging large toolsets is a rename.
    ${If} ${FileExists} "$R7\*.*"
    ${AndIf} $pcidsToolsStaging == ""
      MessageBox MB_ICONSTOP "tools 暂存位置已被占用，安装已停止。$\r$\n$R7"
      Abort
    ${EndIf}
    CreateDirectory "$R7"
    ClearErrors
    FileOpen $9 "$R7\.pcids-tools-staging" w
    ${If} ${Errors}
      MessageBox MB_ICONSTOP "无法创建 tools 暂存目录，安装已停止。$\r$\n$R7"
      Abort
    ${EndIf}
    FileClose $9
    StrCpy $pcidsToolsStaging "$R7"
    ClearErrors
    Rename "${PREVIOUS_INSTALL}\resources\tools" "$pcidsToolsStaging\tools"
    ${If} ${Errors}
      MessageBox MB_ICONSTOP "无法暂存已部署的 tools，安装已停止。$\r$\n$pcidsToolsStaging"
      Abort
    ${EndIf}
  ${EndIf}
!macroend

!macro RemovePcidsToolsDirectory DIRECTORY
  ${If} ${FileExists} "${DIRECTORY}\*.*"
    InitPluginsDir
    File /oname=$PLUGINSDIR\remove-tools-directory.ps1 "${PROJECT_DIR}\scripts\remove-installed-tools.ps1"
    nsExec::Exec '"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$PLUGINSDIR\remove-tools-directory.ps1" -Directory "${DIRECTORY}"'
    Pop $9
    ${If} $9 != 0
      MessageBox MB_ICONSTOP "无法删除 tools 目录。$\r$\n${DIRECTORY}"
      Abort
    ${EndIf}
  ${EndIf}
!macroend

!macro FinishPcidsTools
  !insertmacro RequirePlainPcidsDirectory "$INSTDIR" "无法处理工具：安装目录使用了目录链接。"
  !insertmacro RequirePlainPcidsDirectory "$INSTDIR\resources" "无法处理工具：resources 目录使用了目录链接。"
  ${If} $pcidsDeleteTools == ${BST_CHECKED}
    !insertmacro RemovePcidsToolsDirectory "$INSTDIR\resources\tools"
    ${If} $pcidsToolsStaging != ""
      !insertmacro RemovePcidsToolsDirectory "$pcidsToolsStaging\tools"
    ${EndIf}
  ${ElseIf} $pcidsToolsStaging != ""
  ${AndIf} ${FileExists} "$pcidsToolsStaging\tools\*.*"
    DetailPrint "正在恢复已部署的 tools..."
    ClearErrors
    Rename "$pcidsToolsStaging\tools" "$INSTDIR\resources\tools"
    ${If} ${Errors}
      !insertmacro RequirePlainPcidsDirectory "$INSTDIR\resources\tools" "无法恢复工具：目标 tools 目录使用了目录链接。"
      !insertmacro RequirePlainPcidsDirectory "$pcidsToolsStaging\tools" "无法跨安装目录恢复 tools 链接，原链接保留于下列位置。"
      ClearErrors
      ExecWait '"$SYSDIR\robocopy.exe" "$pcidsToolsStaging\tools" "$INSTDIR\resources\tools" /E /COPY:DAT /DCOPY:DAT /SL /SJ /XC /XN /XO /R:1 /W:1' $9
      ${If} ${Errors}
      ${OrIf} $9 >= 8
        MessageBox MB_ICONSTOP "无法恢复已部署的 tools，原文件保留于下列位置。$\r$\n$pcidsToolsStaging"
        Abort
      ${EndIf}
      !insertmacro RemovePcidsToolsDirectory "$pcidsToolsStaging\tools"
    ${EndIf}
  ${EndIf}
  ${If} $pcidsToolsStaging != ""
    Delete "$pcidsToolsStaging\.pcids-tools-staging"
    RMDir "$pcidsToolsStaging"
  ${EndIf}
!macroend

!macro CopyPcidsInstallSettings SOURCE TARGET
  ${If} ${FileExists} "${SOURCE}\*.*"
    ClearErrors
    ExecWait '"$SYSDIR\robocopy.exe" "${SOURCE}" "${TARGET}" agent.json agent-discovery.yaml repository_download.yaml /COPY:DAT /R:1 /W:1 /XJ' $9
    ${If} ${Errors}
    ${OrIf} $9 >= 8
      MessageBox MB_ICONSTOP "无法保留 PCIDS 本机部署配置。$\r$\n${SOURCE}"
      Abort
    ${EndIf}
  ${EndIf}
  ${If} ${FileExists} "${SOURCE}\license\*.*"
    !insertmacro RequirePlainPcidsDirectory "${SOURCE}\license" "无法保留离线授权：授权目录使用了目录链接。"
    ClearErrors
    ExecWait '"$SYSDIR\robocopy.exe" "${SOURCE}\license" "${TARGET}\license" /E /COPY:DAT /R:1 /W:1 /XJ' $9
    ${If} ${Errors}
    ${OrIf} $9 >= 8
      MessageBox MB_ICONSTOP "无法保留 PCIDS 离线授权。$\r$\n${SOURCE}\license"
      Abort
    ${EndIf}
  ${EndIf}
!macroend

!macro ClearPcidsInstallHistory INST_DATA BACKUP
  !insertmacro RequirePlainPcidsDirectory "$INSTDIR" "无法清除历史数据：安装目录使用了目录链接。"
  !insertmacro RequirePlainPcidsDirectory "${INST_DATA}" "无法清除历史数据：数据目录使用了目录链接。"
  !insertmacro RequirePlainPcidsDirectory "${BACKUP}" "无法清除历史数据：备份目录使用了目录链接。"
  StrCpy $R8 "$PLUGINSDIR\pcids-clean-data"
  CreateDirectory "$R8"
  !insertmacro CopyPcidsInstallSettings "${BACKUP}" "$R8"
  !insertmacro CopyPcidsInstallSettings "${INST_DATA}" "$R8"

  ClearErrors
  FileOpen $0 "$R8\.pcids-no-legacy-migration" w
  ${If} ${Errors}
    MessageBox MB_ICONSTOP "无法初始化 PCIDS 数据目录。"
    Abort
  ${EndIf}
  FileClose $0

  DetailPrint "正在清除 PCIDS 安装目录中的历史数据..."
  ClearErrors
  ExecWait '"$SYSDIR\robocopy.exe" "$R8" "${INST_DATA}" /MIR /COPY:DAT /DCOPY:DAT /R:1 /W:1 /XJ' $9
  ${If} ${Errors}
  ${OrIf} $9 >= 8
  ${OrIf} ${FileExists} "${INST_DATA}\app_data.db"
  ${OrIfNot} ${FileExists} "${INST_DATA}\.pcids-no-legacy-migration"
    MessageBox MB_ICONSTOP "清除 PCIDS 历史数据失败。$\r$\n${INST_DATA}"
    Abort
  ${EndIf}
  ${If} ${FileExists} "${BACKUP}\*.*"
    ClearErrors
    RMDir /r "${BACKUP}"
    ${If} ${Errors}
      MessageBox MB_ICONSTOP "无法删除 PCIDS 安装数据的临时备份。$\r$\n${BACKUP}"
      Abort
    ${EndIf}
  ${EndIf}
!macroend

!macro customInstall
  ; Keep CodeArts pipeline commands independent from the user-selected
  ; installation folder. This is a machine variable because the Windows
  ; CodeArts Agent commonly runs under a different service account.
  WriteRegExpandStr HKLM "SYSTEM\CurrentControlSet\Control\Session Manager\Environment" "PCIDS_FLASH_ADAPTER" "$INSTDIR\resources\flash-adapter\pcids-flash.cmd"
  DetailPrint "Configured PCIDS_FLASH_ADAPTER for CodeArts Agent."
  WriteRegExpandStr HKLM "SYSTEM\CurrentControlSet\Control\Session Manager\Environment" "PCIDS_INSTALL_ADAPTER" "$INSTDIR\resources\install-adapter\pcids-install.cmd"
  DetailPrint "Configured PCIDS_INSTALL_ADAPTER for CodeArts Agent."

  ; Restore data saved by the previous-version uninstaller before creating
  ; package defaults. This staging directory is used only during upgrade or
  ; uninstall; normal application runtime stays entirely below $INSTDIR\data.
  StrCpy $1 "$INSTDIR\data"
  CreateDirectory "$1"
  ReadRegStr $3 HKLM "SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders" "Common AppData"
  StrCpy $2 "$3\PCIDS-InstallDataBackup"
  ${If} $pcidsClearInstallData == ${BST_CHECKED}
    ${If} $3 == ""
      MessageBox MB_ICONSTOP "无法定位 PCIDS 安装数据的临时备份。"
      Abort
    ${EndIf}
    !insertmacro ClearPcidsInstallHistory "$1" "$2"
    Goto pcids_restore_complete
  ${EndIf}
  IfFileExists "$2\*.*" 0 pcids_restore_complete
    DetailPrint "Restoring PCIDS data saved before upgrade..."
    ExecWait '"$SYSDIR\robocopy.exe" "$2" "$1" /E /COPY:DAT /DCOPY:DAT /R:1 /W:1' $9
    ${If} $9 >= 8
      MessageBox MB_ICONSTOP "Failed to restore PCIDS data after upgrade. Robocopy exit code: $9$\r$\nBackup: $2$\r$\nTarget: $1"
      Abort
    ${EndIf}
    ${If} ${FileExists} "$2\app_data.db"
      ${IfNot} ${FileExists} "$1\app_data.db"
        MessageBox MB_ICONSTOP "PCIDS database restore verification failed: $1\app_data.db"
        Abort
      ${EndIf}
    ${EndIf}
    RMDir /r "$2"
  pcids_restore_complete:

  !insertmacro FinishPcidsTools

  ; Keep all writable configuration and business data below the operator-
  ; selected installation directory.
  DetailPrint "Granting workstation users access to PCIDS data: $1"
  ExecWait '"$SYSDIR\icacls.exe" "$1" /grant "*S-1-5-32-545:(OI)(CI)M" /T /C' $9
  ${If} $9 != 0
    MessageBox MB_ICONSTOP "Failed to set PCIDS data directory permissions. Exit code: $9$\r$\nPath: $1"
    Abort
  ${EndIf}
  IfFileExists "$1\agent-discovery.yaml" +3 0
    SetOutPath "$1"
    File /oname=agent-discovery.yaml "${PROJECT_DIR}\backend\config\agent-discovery.yaml"
  DetailPrint "LAN Agent discovery config: $1\agent-discovery.yaml"

  StrCpy $0 "$1\logs"
  CreateDirectory "$0"
  DetailPrint "Runtime logs: $0"

  ; Refresh existing Explorer icons when an upgrade preserves the shortcut paths.
  System::Call 'shell32::SHChangeNotify(i 0x00002000, i 0x0005, w "$appExe", p 0)'
  ${IfNot} ${isNoDesktopShortcut}
  ${AndIf} ${FileExists} "$newDesktopLink"
    SetOutPath "$INSTDIR"
    CreateShortCut "$newDesktopLink" "$appExe" "" "$INSTDIR\resources\pcids-desktop.ico" 0 "" "" "${APP_DESCRIPTION}"
    WinShell::SetLnkAUMI "$newDesktopLink" "${APP_ID}"
    System::Call 'shell32::SHChangeNotify(i 0x00002000, i 0x0005, w "$newDesktopLink", p 0)'
  ${EndIf}
  ${If} ${FileExists} "$newStartMenuLink"
    System::Call 'shell32::SHChangeNotify(i 0x00002000, i 0x0005, w "$newStartMenuLink", p 0)'
  ${EndIf}

  DetailPrint "Burner drivers are installed separately with install-burner-drivers.ps1."
!macroend

!macro customUnInstall
  DeleteRegValue HKLM "SYSTEM\CurrentControlSet\Control\Session Manager\Environment" "PCIDS_FLASH_ADAPTER"
  DeleteRegValue HKLM "SYSTEM\CurrentControlSet\Control\Session Manager\Environment" "PCIDS_INSTALL_ADAPTER"
  !insertmacro CloseRunningPcidsProcesses
!macroend
