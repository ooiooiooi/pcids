@echo off
setlocal EnableExtensions EnableDelayedExpansion
set "SCRIPT_NAME=gdlink_arm_mcu_flash"
set "BURNER_NAME=GDLINK"
echo [INFO] PCIDS burner script started: %SCRIPT_NAME%
echo [INFO] Associated burner type: %BURNER_NAME%
echo [CONFIG] ===== Effective script parameters =====
rem Print runtime variables through delayed expansion so USB instance
rem paths containing cmd metacharacters cannot break batch parsing.
echo [CONFIG] TASK_ID=!TASK_ID!
echo [CONFIG] TASK_TYPE=!TASK_TYPE!
echo [CONFIG] SCRIPT_NAME=!SCRIPT_NAME!
echo [CONFIG] BURNER_NAME=!BURNER_NAME!
echo [CONFIG] BURNER_SN=!BURNER_SN!
echo [CONFIG] BURNER_PORT="!BURNER_PORT!"
echo [CONFIG] BURNER_LOCATION="!BURNER_LOCATION!"
echo [CONFIG] TARGET_CHIP=!TARGET_CHIP!
echo [CONFIG] FIRMWARE_PATH=!FIRMWARE_PATH!
echo [CONFIG] IDE_NAME=!IDE_NAME!
echo [CONFIG] INTERFACE_TYPE=!INTERFACE_TYPE!
echo [CONFIG] TCK_FREQUENCY=!TCK_FREQUENCY!
echo [CONFIG] WRITE_SPEED_KHZ=!WRITE_SPEED_KHZ!
echo [CONFIG] START_ADDRESS=!START_ADDRESS!
echo [CONFIG] ERASE_MODE=!ERASE_MODE!
echo [CONFIG] WRITE_VERIFY=!WRITE_VERIFY!
echo [CONFIG] COMPLETION_ACTION=!COMPLETION_ACTION!
echo [CONFIG] CABLE_INDEX=!CABLE_INDEX!
echo [CONFIG] QSPI_FLASH_MODEL=!QSPI_FLASH_MODEL!
echo [CONFIG] TARGET_CONFIG_FILE=!TARGET_CONFIG_FILE!
echo [CONFIG] GEL_INIT_SCRIPT=!GEL_INIT_SCRIPT!
echo [CONFIG] JTAG_CHAIN_INDEX=!JTAG_CHAIN_INDEX!
echo [CONFIG] PROGRAM_VOLTAGE=!PROGRAM_VOLTAGE!
echo [CONFIG] EEPROM_WRITE=!EEPROM_WRITE!
echo [CONFIG] WRITE_CONFIG_BITS=!WRITE_CONFIG_BITS!
echo [CONFIG] PRE_ERASE=!PRE_ERASE!
echo [CONFIG] BLANK_CHECK=!BLANK_CHECK!
echo [CONFIG] EXECUTE_PROGRAM=!EXECUTE_PROGRAM!
echo [CONFIG] SD_TARGET_PATH=!SD_TARGET_PATH!
echo [CONFIG] TIMEOUT_SECONDS=!TIMEOUT_SECONDS!
echo [CONFIG] =======================================
if "%FIRMWARE_PATH%"=="" (
  echo [ERROR] 未提供固件路径，请检查任务配置中的 FIRMWARE_PATH。
  exit /b 2
)
if not exist "%FIRMWARE_PATH%" (
  echo [ERROR] 固件文件不存在: %FIRMWARE_PATH%
  exit /b 2
)

if not "%GDLINK_CMD_TEMPLATE%"=="" (
  if "%WRITE_VERIFY%"=="1" (
    echo [VERIFY_SETUP] FAIL: GDLINK custom command templates cannot guarantee readback verification. Use the native CLI or disable write verification.
    exit /b 2
  )
  set "PCIDS_CMD=%GDLINK_CMD_TEMPLATE%"
  set "PCIDS_CMD=!PCIDS_CMD:{firmware}=%FIRMWARE_PATH%!"
  set "PCIDS_CMD=!PCIDS_CMD:{target}=%TARGET_CHIP%!"
  set "PCIDS_CMD=!PCIDS_CMD:{interface}=%INTERFACE_TYPE%!"
  set "PCIDS_CMD=!PCIDS_CMD:{speed}=%WRITE_SPEED_KHZ%!"
  set "PCIDS_CMD=!PCIDS_CMD:{address}=%START_ADDRESS%!"
  set "PCIDS_CMD=!PCIDS_CMD:{erase}=%ERASE_MODE%!"
  set "PCIDS_CMD=!PCIDS_CMD:{action}=%COMPLETION_ACTION%!"
  set "PCIDS_CMD=!PCIDS_CMD:{probe}=%BURNER_SN%!"
set "PCIDS_STREAM_HELPER=%PCIDS_BURNER_SCRIPTS_DIR%\burner_scripts\stream_command.ps1"
if not exist "!PCIDS_STREAM_HELPER!" (
  echo [ERROR] Bundled burner helper not found: !PCIDS_STREAM_HELPER!
  exit /b 127
)
echo [EXEC] !PCIDS_CMD!
set "PCIDS_STREAM_CMD=!PCIDS_CMD!"
set "PCIDS_STREAM_TIMEOUT_SECONDS=%TIMEOUT_SECONDS%"
powershell -NoProfile -ExecutionPolicy Bypass -File "!PCIDS_STREAM_HELPER!"
set "PCIDS_STREAM_EXIT=!ERRORLEVEL!"


  exit /b !PCIDS_STREAM_EXIT!
)
if not "%GDLINK_CLI%"=="" if exist "%GDLINK_CLI%" if /I "%TARGET_CHIP:~0,4%"=="GD32" (
  if "%WRITE_SPEED_KHZ%"=="" set "WRITE_SPEED_KHZ=1000"
  if not defined PCIDS_BURNER_JOB_DIR exit /b 127
  set "GDLINK_CMD=%PCIDS_BURNER_JOB_DIR%\commands.gdlink"
  if "%WRITE_VERIFY%"=="1" (
    set "PCIDS_VERIFY_BACKEND=gdlink"
set "PCIDS_VERIFY_STM32F1_RETRY=0"
set "PCIDS_VERIFY_HELPER=%PCIDS_BURNER_SCRIPTS_DIR%\flash_readback.py"
if not exist "!PCIDS_VERIFY_HELPER!" (
  echo [ERROR] Bundled burner helper not found: !PCIDS_VERIFY_HELPER!
  exit /b 127
)
    if "!PYOCD_PYTHON!"=="" if exist "%PCIDS_BUNDLED_TOOLS_DIR%\SWD_Downloader\pyocd-runtime\Scripts\python.exe" set "PYOCD_PYTHON=%PCIDS_BUNDLED_TOOLS_DIR%\SWD_Downloader\pyocd-runtime\Scripts\python.exe"
    if "!PYOCD_PYTHON!"=="" if exist "%PCIDS_BUNDLED_TOOLS_DIR%\SWD_Downloader\pyocd-runtime\python.exe" set "PYOCD_PYTHON=%PCIDS_BUNDLED_TOOLS_DIR%\SWD_Downloader\pyocd-runtime\python.exe"
    if "!PYOCD_PYTHON!"=="" set "PYOCD_PYTHON=python"
    "!PYOCD_PYTHON!" "!PCIDS_VERIFY_HELPER!" --check
    if errorlevel 1 exit /b 3
  )
  if "%BURNER_SN%"=="" (
    echo [ERROR] GDLINK official CLI requires BURNER_SN.
    exit /b 2
  )
  if "%TARGET_CHIP%"=="" (
    echo [ERROR] GDLINK official CLI requires TARGET_CHIP.
    exit /b 2
  )
  >"!GDLINK_CMD!" echo c %BURNER_SN%
  >>"!GDLINK_CMD!" echo si 1
  if /I "%INTERFACE_TYPE%"=="JTAG" >>"!GDLINK_CMD!" echo si 0
  >>"!GDLINK_CMD!" echo sd %TARGET_CHIP%
  >>"!GDLINK_CMD!" echo Connect
  if /I "%ERASE_MODE%"=="chip" >>"!GDLINK_CMD!" echo erase
  if /I "%ERASE_MODE%"=="all" >>"!GDLINK_CMD!" echo erase
  if "%ERASE_MODE%"=="全片擦除" >>"!GDLINK_CMD!" echo erase
  if "%START_ADDRESS%"=="" (
    >>"!GDLINK_CMD!" echo load "%FIRMWARE_PATH%"
  ) else (
    >>"!GDLINK_CMD!" echo load "%FIRMWARE_PATH%", %START_ADDRESS%
  )
  >>"!GDLINK_CMD!" echo q
  echo [INFO] Using official GigaDevice GDLink_CLI for %TARGET_CHIP%.
  "%GDLINK_CLI%" -speed %WRITE_SPEED_KHZ% -commandfile -e "!GDLINK_CMD!"
  set "GDLINK_EXIT=!ERRORLEVEL!"
  del "!GDLINK_CMD!" >nul 2>nul
  if not "!GDLINK_EXIT!"=="0" exit /b !GDLINK_EXIT!
  if "%WRITE_VERIFY%"=="1" (
    "!PYOCD_PYTHON!" "!PCIDS_VERIFY_HELPER!"
    set "PCIDS_VERIFY_EXIT=!ERRORLEVEL!"

    if not "!PCIDS_VERIFY_EXIT!"=="0" exit /b !PCIDS_VERIFY_EXIT!
  )
  >"!GDLINK_CMD!" echo c %BURNER_SN%
  >>"!GDLINK_CMD!" echo si 1
  if /I "%INTERFACE_TYPE%"=="JTAG" >>"!GDLINK_CMD!" echo si 0
  >>"!GDLINK_CMD!" echo sd %TARGET_CHIP%
  >>"!GDLINK_CMD!" echo Connect
  set "GDLINK_DO_RESET=1"
  if /I "%COMPLETION_ACTION%"=="none" set "GDLINK_DO_RESET=0"
  if /I "%COMPLETION_ACTION%"=="off" set "GDLINK_DO_RESET=0"
  if "%COMPLETION_ACTION%"=="不处理" set "GDLINK_DO_RESET=0"
  if "!GDLINK_DO_RESET!"=="1" >>"!GDLINK_CMD!" echo r
  if /I "%COMPLETION_ACTION%"=="reset-run" >>"!GDLINK_CMD!" echo g
  if /I "%COMPLETION_ACTION%"=="run" >>"!GDLINK_CMD!" echo g
  if "%COMPLETION_ACTION%"=="复位运行" >>"!GDLINK_CMD!" echo g
  >>"!GDLINK_CMD!" echo q
  "%GDLINK_CLI%" -speed %WRITE_SPEED_KHZ% -commandfile -e "!GDLINK_CMD!"
  set "GDLINK_EXIT=!ERRORLEVEL!"
  del "!GDLINK_CMD!" >nul 2>nul
  exit /b !GDLINK_EXIT!
)
echo [INFO] Official GDLink_CLI is unavailable or target is not GD32; falling back to pyOCD CMSIS-DAP.
        if "%PYOCD_EXE%"=="" for /f "delims=" %%I in ('where pyocd.exe 2^>nul') do if "%PYOCD_EXE%"=="" set "PYOCD_EXE=%%I"
        if "%PYOCD_EXE%"=="" for /f "delims=" %%I in ('where pyocd 2^>nul') do if "%PYOCD_EXE%"=="" set "PYOCD_EXE=%%I"
        if "%PYOCD_EXE%"=="" (
          echo [ERROR] pyOCD executable not found. Configure PYOCD_EXE or bundle tools\burners\SWD_Downloader\pyocd-runtime.
          exit /b 127
        )
        if "%TARGET_CHIP%"=="" (
          echo [ERROR] 未配置 TARGET_CHIP，禁止猜测目标芯片。
          exit /b 2
        )
        if "%BURNER_SN%"=="" (
          echo [ERROR] 未配置 BURNER_SN，禁止自动选择烧录器。
          exit /b 2
        )
        set "PCIDS_FIRMWARE_EXT="
        for %%I in ("%FIRMWARE_PATH%") do set "PCIDS_FIRMWARE_EXT=%%~xI"
        if /I "!PCIDS_FIRMWARE_EXT!"==".bin" (
          if "%START_ADDRESS%"=="" (
            echo [ERROR] .bin 固件必须提供 START_ADDRESS。
            exit /b 2
          )
        )
        if "%PYOCD_PYTHON%"=="" (
  for %%I in ("%PYOCD_EXE%") do (
    if exist "%%~dpIpython.exe" if "%PYOCD_PYTHON%"=="" set "PYOCD_PYTHON=%%~dpIpython.exe"
    if exist "%%~dpI..\python.exe" if "%PYOCD_PYTHON%"=="" set "PYOCD_PYTHON=%%~dpI..\python.exe"
  )
)
if "%PYOCD_PYTHON%"=="" (
  echo [ERROR] pyOCD Python runtime not found. Configure PYOCD_PYTHON or bundle tools\burners\SWD_Downloader\pyocd-runtime.
  exit /b 127
)
if not exist "%PYOCD_PYTHON%" (
  echo [ERROR] PYOCD_PYTHON 指向的文件不存在: %PYOCD_PYTHON%
  exit /b 127
)
set "PYOCD_HELPER=%PCIDS_BURNER_SCRIPTS_DIR%\pyocd_preflight.py"
if not exist "!PYOCD_HELPER!" (
  echo [ERROR] Bundled burner helper not found: !PYOCD_HELPER!
  exit /b 127
)
        set "PYOCD_PREFLIGHT_LOG=%TEMP%\pcids_pyocd_preflight_%TASK_ID%.json"
        if "%TASK_ID%"=="" set "PYOCD_PREFLIGHT_LOG=%TEMP%\pcids_pyocd_preflight.json"
        set "PYOCD_INTERFACE=swd"
        if /I "%INTERFACE_TYPE%"=="JTAG" set "PYOCD_INTERFACE=jtag"
        echo [EXEC] "%PYOCD_PYTHON%" "%PYOCD_HELPER%" preflight --target-chip "%TARGET_CHIP%" --probe-unique-id "%BURNER_SN%" --trim-probe-nul
        call "%PYOCD_PYTHON%" "%PYOCD_HELPER%" preflight --target-chip "%TARGET_CHIP%" --probe-unique-id "%BURNER_SN%" --trim-probe-nul >"!PYOCD_PREFLIGHT_LOG!"
        set "PYOCD_PREFLIGHT_EXIT=!ERRORLEVEL!"
        if not "!PYOCD_PREFLIGHT_EXIT!"=="0" (
          echo [ERROR] pyOCD 安全预检失败，禁止进入擦除或写入。
          type "!PYOCD_PREFLIGHT_LOG!"
          del /f /q "!PYOCD_PREFLIGHT_LOG!" >nul 2>nul

          exit /b !PYOCD_PREFLIGHT_EXIT!
        )
        set "PYOCD_TARGET="
        set "PYOCD_TARGET_SUPPORTED="
        set "PYOCD_PROBE_MATCH_COUNT="
        set "PYOCD_RUNTIME_VERSION="
        set "PYOCD_ACTIVE_PACK="
        set "PYOCD_DEVICE_PACK_MISSING="
        for /f "usebackq tokens=1,* delims==" %%A in (`powershell -NoProfile -Command "$ErrorActionPreference='Stop'; $data=Get-Content -Raw -LiteralPath $env:PYOCD_PREFLIGHT_LOG | ConvertFrom-Json -ErrorAction Stop; Write-Output ('PYOCD_TARGET=' + [string]$data.resolved_target); Write-Output ('PYOCD_TARGET_SUPPORTED=' + $(if ($data.target_supported) { '1' } else { '0' })); Write-Output ('PYOCD_PROBE_MATCH_COUNT=' + [string]$data.exact_match_count); Write-Output ('PYOCD_RUNTIME_VERSION=' + [string]$data.pyocd_version); if ($data.target.pack_env) { Write-Output ('PYOCD_ACTIVE_PACK=' + [Environment]::GetEnvironmentVariable($data.target.pack_env)) }; if ($data.target.device_pack_missing) { Write-Output 'PYOCD_DEVICE_PACK_MISSING=1' }"`) do set "%%A=%%B"
        set "PYOCD_PREFLIGHT_PARSE_EXIT=!ERRORLEVEL!"
        del /f /q "!PYOCD_PREFLIGHT_LOG!" >nul 2>nul

        if not "!PYOCD_PREFLIGHT_PARSE_EXIT!"=="0" (
          echo [ERROR] pyOCD 安全预检输出解析失败，禁止进入擦除或写入。
          exit /b !PYOCD_PREFLIGHT_PARSE_EXIT!
        )
        echo [INFO] pyOCD runtime version: !PYOCD_RUNTIME_VERSION!
        if not "!PYOCD_TARGET_SUPPORTED!"=="1" (
          if "!PYOCD_DEVICE_PACK_MISSING!"=="1" echo [ERROR] 缺少目标型号 %TARGET_CHIP% 的离线器件包。
          echo [ERROR] 不支持的 pyOCD target: %TARGET_CHIP%
          exit /b 2
        )
        if "!PYOCD_PROBE_MATCH_COUNT!"=="0" (
          echo [ERROR] 未发现指定 probe: BURNER_SN=%BURNER_SN%
          exit /b 2
        )
        if not "!PYOCD_PROBE_MATCH_COUNT!"=="1" (
          echo [ERROR] BURNER_SN=%BURNER_SN% 在 pyOCD probe JSON 中的 unique_id 精确匹配数量为 !PYOCD_PROBE_MATCH_COUNT!，已拒绝执行。
          exit /b 2
        )
        echo [INFO] Resolved pyOCD target from TARGET_CHIP: %TARGET_CHIP% ^> !PYOCD_TARGET!
        echo [INFO] 已完成 pyOCD 只读预检：target Python API 校验和 probe unique_id 精确匹配均通过。
        set "PYOCD_ERASE=sector"
        if "%ERASE_MODE%"=="全片擦除" set "PYOCD_ERASE=chip"
        if /I "%ERASE_MODE%"=="chip" set "PYOCD_ERASE=chip"
        if /I "%ERASE_MODE%"=="all" set "PYOCD_ERASE=chip"
        if /I "%ERASE_MODE%"=="sector" set "PYOCD_ERASE=sector"
        set "PYOCD_FREQ=%WRITE_SPEED_KHZ%k"
        if "%WRITE_SPEED_KHZ%"=="" set "PYOCD_FREQ=1000k"
        set "PYOCD_RETRY_FREQ=50k"
        set "PYOCD_OPTIONS="
        if /I "%INTERFACE_TYPE%"=="JTAG" set "PYOCD_OPTIONS=-O dap_protocol=jtag"
        if defined PYOCD_ACTIVE_PACK set PYOCD_OPTIONS=!PYOCD_OPTIONS! --pack "!PYOCD_ACTIVE_PACK!"
        set "PYOCD_STABILITY_OPTIONS=-O reset_type=hardware -O cmsis_dap.limit_packets=true -O jlink.non_interactive=false"
        set "PYOCD_FLASH_RESET_OPTION="
        if "%COMPLETION_ACTION%"=="不处理" set "PYOCD_FLASH_RESET_OPTION=--no-reset"
        if /I "%COMPLETION_ACTION%"=="none" set "PYOCD_FLASH_RESET_OPTION=--no-reset"
        if /I "%COMPLETION_ACTION%"=="off" set "PYOCD_FLASH_RESET_OPTION=--no-reset"
        rem The readback helper opens its own session; leave the core halted until it finishes.
        if "%WRITE_VERIFY%"=="1" set "PYOCD_FLASH_RESET_OPTION=--no-reset -O resume_on_disconnect=false"
        if "%WRITE_VERIFY%"=="1" if "%COMPLETION_ACTION%"=="" set "COMPLETION_ACTION=reset-run"
        if /I "%COMPLETION_ACTION%"=="reset" set "COMPLETION_ACTION=reset-halt"
        set "PYOCD_ADDRESS_ARG="
        if /I "!PCIDS_FIRMWARE_EXT!"==".bin" set "PYOCD_ADDRESS_ARG=-a %START_ADDRESS%"
        rem Do not invoke the pip-generated pyocd.exe launcher.  It can exit with
        rem code 1 and no diagnostics on machines where the venv was copied or
        rem its base Python was installed after deployment.  The bundled Python
        rem module is the same pyOCD version and is stable in both cases.
        if "%WRITE_VERIFY%"=="1" (
            set "PCIDS_VERIFY_BACKEND=pyocd"
set "PCIDS_VERIFY_STM32F1_RETRY=1"
set "PCIDS_VERIFY_HELPER=%PCIDS_BURNER_SCRIPTS_DIR%\flash_readback.py"
if not exist "!PCIDS_VERIFY_HELPER!" (
  echo [ERROR] Bundled burner helper not found: !PCIDS_VERIFY_HELPER!
  exit /b 127
)
            "%PYOCD_PYTHON%" "!PCIDS_VERIFY_HELPER!" --check
            if errorlevel 1 exit /b 3
        )
        call "%PYOCD_PYTHON%" -m pyocd flash -u "%BURNER_SN%" -t "%PYOCD_TARGET%" -f %PYOCD_FREQ% -M halt -e %PYOCD_ERASE% %PYOCD_OPTIONS% %PYOCD_STABILITY_OPTIONS% %PYOCD_FLASH_RESET_OPTION% %PYOCD_ADDRESS_ARG% "%FIRMWARE_PATH%"
        set "PYOCD_FLASH_EXIT=!ERRORLEVEL!"
        if not "!PYOCD_FLASH_EXIT!"=="0" (
          echo [WARN] pyOCD flash failed with !PYOCD_FLASH_EXIT!, retrying same target and BURNER_SN under-reset at %PYOCD_RETRY_FREQ%.
          call "%PYOCD_PYTHON%" -m pyocd flash -u "%BURNER_SN%" -t "%PYOCD_TARGET%" -f %PYOCD_RETRY_FREQ% -M under-reset -e %PYOCD_ERASE% %PYOCD_OPTIONS% %PYOCD_STABILITY_OPTIONS% %PYOCD_FLASH_RESET_OPTION% %PYOCD_ADDRESS_ARG% "%FIRMWARE_PATH%"
          set "PYOCD_FLASH_EXIT=!ERRORLEVEL!"
        )
        if not "!PYOCD_FLASH_EXIT!"=="0" exit /b !PYOCD_FLASH_EXIT!
        if "%WRITE_VERIFY%"=="1" (
            "%PYOCD_PYTHON%" "!PCIDS_VERIFY_HELPER!"
            set "PCIDS_VERIFY_EXIT=!ERRORLEVEL!"

            if not "!PCIDS_VERIFY_EXIT!"=="0" exit /b !PCIDS_VERIFY_EXIT!
        )
        set "PYOCD_COMPLETE_EXIT=0"
        if "%COMPLETION_ACTION%"=="复位运行" (
          echo [INFO] Completion action: reset and run.
          call "%PYOCD_PYTHON%" -m pyocd commander -u "%BURNER_SN%" -t "%PYOCD_TARGET%" -f %PYOCD_RETRY_FREQ% -M attach %PYOCD_OPTIONS% -c "reset" -c "sleep 100" -c "go" -c "exit"
          set "PYOCD_COMPLETE_EXIT=!ERRORLEVEL!"
          if not "!PYOCD_COMPLETE_EXIT!"=="0" (
            echo [WARN] pyOCD reset-run failed, retrying same target and BURNER_SN with under-reset.
            call "%PYOCD_PYTHON%" -m pyocd commander -u "%BURNER_SN%" -t "%PYOCD_TARGET%" -f %PYOCD_RETRY_FREQ% -M under-reset %PYOCD_OPTIONS% -c "reset" -c "sleep 100" -c "go" -c "exit"
            set "PYOCD_COMPLETE_EXIT=!ERRORLEVEL!"
          )
        )
        if /I "%COMPLETION_ACTION%"=="reset-run" (
          echo [INFO] Completion action: reset and run.
          call "%PYOCD_PYTHON%" -m pyocd commander -u "%BURNER_SN%" -t "%PYOCD_TARGET%" -f %PYOCD_RETRY_FREQ% -M attach %PYOCD_OPTIONS% -c "reset" -c "sleep 100" -c "go" -c "exit"
          set "PYOCD_COMPLETE_EXIT=!ERRORLEVEL!"
          if not "!PYOCD_COMPLETE_EXIT!"=="0" (
            echo [WARN] pyOCD reset-run failed, retrying same target and BURNER_SN with under-reset.
            call "%PYOCD_PYTHON%" -m pyocd commander -u "%BURNER_SN%" -t "%PYOCD_TARGET%" -f %PYOCD_RETRY_FREQ% -M under-reset %PYOCD_OPTIONS% -c "reset" -c "sleep 100" -c "go" -c "exit"
            set "PYOCD_COMPLETE_EXIT=!ERRORLEVEL!"
          )
        )
        if /I "%COMPLETION_ACTION%"=="run" (
          echo [INFO] Completion action: reset and run.
          call "%PYOCD_PYTHON%" -m pyocd commander -u "%BURNER_SN%" -t "%PYOCD_TARGET%" -f %PYOCD_RETRY_FREQ% -M attach %PYOCD_OPTIONS% -c "reset" -c "sleep 100" -c "go" -c "exit"
          set "PYOCD_COMPLETE_EXIT=!ERRORLEVEL!"
          if not "!PYOCD_COMPLETE_EXIT!"=="0" (
            echo [WARN] pyOCD reset-run failed, retrying same target and BURNER_SN with under-reset.
            call "%PYOCD_PYTHON%" -m pyocd commander -u "%BURNER_SN%" -t "%PYOCD_TARGET%" -f %PYOCD_RETRY_FREQ% -M under-reset %PYOCD_OPTIONS% -c "reset" -c "sleep 100" -c "go" -c "exit"
            set "PYOCD_COMPLETE_EXIT=!ERRORLEVEL!"
          )
        )
        if "%COMPLETION_ACTION%"=="仅复位" (
          echo [INFO] Completion action: reset and halt.
          call "%PYOCD_PYTHON%" -m pyocd commander -u "%BURNER_SN%" -t "%PYOCD_TARGET%" -f %PYOCD_RETRY_FREQ% -M attach %PYOCD_OPTIONS% -c "reset halt" -c "exit"
          set "PYOCD_COMPLETE_EXIT=!ERRORLEVEL!"
          if not "!PYOCD_COMPLETE_EXIT!"=="0" (
            echo [WARN] pyOCD reset-halt failed, retrying same target and BURNER_SN with under-reset.
            call "%PYOCD_PYTHON%" -m pyocd commander -u "%BURNER_SN%" -t "%PYOCD_TARGET%" -f %PYOCD_RETRY_FREQ% -M under-reset %PYOCD_OPTIONS% -c "reset halt" -c "exit"
            set "PYOCD_COMPLETE_EXIT=!ERRORLEVEL!"
          )
        )
        if /I "%COMPLETION_ACTION%"=="reset-halt" (
          echo [INFO] Completion action: reset and halt.
          call "%PYOCD_PYTHON%" -m pyocd commander -u "%BURNER_SN%" -t "%PYOCD_TARGET%" -f %PYOCD_RETRY_FREQ% -M attach %PYOCD_OPTIONS% -c "reset halt" -c "exit"
          set "PYOCD_COMPLETE_EXIT=!ERRORLEVEL!"
          if not "!PYOCD_COMPLETE_EXIT!"=="0" (
            echo [WARN] pyOCD reset-halt failed, retrying same target and BURNER_SN with under-reset.
            call "%PYOCD_PYTHON%" -m pyocd commander -u "%BURNER_SN%" -t "%PYOCD_TARGET%" -f %PYOCD_RETRY_FREQ% -M under-reset %PYOCD_OPTIONS% -c "reset halt" -c "exit"
            set "PYOCD_COMPLETE_EXIT=!ERRORLEVEL!"
          )
        )
        exit /b !PYOCD_COMPLETE_EXIT!
