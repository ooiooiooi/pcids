@echo off
setlocal EnableExtensions EnableDelayedExpansion
set "SCRIPT_NAME=stlink_stm32_mcu_flash"
set "BURNER_NAME=ST-LINK"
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
                if "%STLINK_UTILITY_CLI%"=="" if not "%PCIDS_BUNDLED_TOOLS_DIR%"=="" if exist "%PCIDS_BUNDLED_TOOLS_DIR%\ST-LINK\ST-LINK-Utility-CLI-3.6\ST-LINK_CLI.exe" set "STLINK_UTILITY_CLI=%PCIDS_BUNDLED_TOOLS_DIR%\ST-LINK\ST-LINK-Utility-CLI-3.6\ST-LINK_CLI.exe"
                if "%STLINK_UTILITY_CLI%"=="" set "STLINK_UTILITY_CLI=%ProgramFiles(x86)%\STMicroelectronics\STM32 ST-LINK Utility\ST-LINK Utility\ST-LINK_CLI.exe"
                if not exist "%STLINK_UTILITY_CLI%" if exist "%ProgramFiles%\STMicroelectronics\STM32 ST-LINK Utility\ST-LINK Utility\ST-LINK_CLI.exe" set "STLINK_UTILITY_CLI=%ProgramFiles%\STMicroelectronics\STM32 ST-LINK Utility\ST-LINK Utility\ST-LINK_CLI.exe"
                if not exist "%STLINK_UTILITY_CLI%" for /f "delims=" %%I in ('where ST-LINK_CLI.exe 2^>nul') do if not exist "!STLINK_UTILITY_CLI!" set "STLINK_UTILITY_CLI=%%I"
                if not exist "%STLINK_UTILITY_CLI%" (
                  echo [ERROR] STM32 ST-LINK Utility CLI not found. Check PCIDS_BUNDLED_TOOLS_DIR or configure STLINK_UTILITY_CLI.
                  exit /b 2
                )
                set "STLINK_FREQ_KHZ=%WRITE_SPEED_KHZ%"
                if "%STLINK_FREQ_KHZ%"=="950" set "STLINK_FREQ_KHZ=900"
                set "CONNECT=SN=%BURNER_SN% %INTERFACE_TYPE% FREQ=%STLINK_FREQ_KHZ%"
                set "STLINK_CONNECT_MODE="
                set "STLINK_PREFLIGHT_LOG=%TEMP%\\pcids_stlink_preflight_%TASK_ID%.log"
                if "%TASK_ID%"=="" set "STLINK_PREFLIGHT_LOG=%TEMP%\\pcids_stlink_preflight.log"
                echo [INFO] Using STM32 ST-LINK Utility CLI: %STLINK_UTILITY_CLI%
                echo [EXEC] "%STLINK_UTILITY_CLI%" -c %CONNECT% -TVolt
                call "%STLINK_UTILITY_CLI%" -c %CONNECT% -TVolt >"!STLINK_PREFLIGHT_LOG!" 2>&1
                set "STLINK_PREFLIGHT_EXIT=!ERRORLEVEL!"
                type "!STLINK_PREFLIGHT_LOG!"
                findstr /I /C:"Connected via SWD" /C:"Connected via JTAG" "!STLINK_PREFLIGHT_LOG!" >nul
                if errorlevel 1 set "STLINK_PREFLIGHT_EXIT=2"
                if not "!STLINK_PREFLIGHT_EXIT!"=="0" (
                  echo [WARN] Normal SWD connection failed; retrying the same ST-LINK under reset.
                  echo [EXEC] "%STLINK_UTILITY_CLI%" -c %CONNECT% UR -TVolt
                  call "%STLINK_UTILITY_CLI%" -c %CONNECT% UR -TVolt >"!STLINK_PREFLIGHT_LOG!" 2>&1
                  set "STLINK_PREFLIGHT_EXIT=!ERRORLEVEL!"
                  type "!STLINK_PREFLIGHT_LOG!"
                  findstr /I /C:"Connected via SWD" /C:"Connected via JTAG" "!STLINK_PREFLIGHT_LOG!" >nul
                  if errorlevel 1 set "STLINK_PREFLIGHT_EXIT=2"
                  if not "!STLINK_PREFLIGHT_EXIT!"=="0" (
                    del /f /q "!STLINK_PREFLIGHT_LOG!" >nul 2>nul
                    exit /b 2
                  )
                  set "STLINK_CONNECT_MODE=UR"
                )
                del /f /q "!STLINK_PREFLIGHT_LOG!" >nul 2>nul
                if "%ERASE_MODE%"=="全片擦除" (
                  echo [EXEC] "%STLINK_UTILITY_CLI%" -c %CONNECT% !STLINK_CONNECT_MODE! -ME
                  "%STLINK_UTILITY_CLI%" -c %CONNECT% !STLINK_CONNECT_MODE! -ME
                  set "STLINK_ERASE_EXIT=!ERRORLEVEL!"
                  if not "!STLINK_ERASE_EXIT!"=="0" exit /b !STLINK_ERASE_EXIT!
                )
                set "STLINK_SKIP_ERASE="
                if "%ERASE_MODE%"=="不擦除" set "STLINK_SKIP_ERASE=ske"
                set "STLINK_VERIFY="
                if "%WRITE_VERIFY%"=="1" set "STLINK_VERIFY=-V after_programming"
                if /I "!PCIDS_FIRMWARE_EXT!"==".bin" (
                  echo [EXEC] "%STLINK_UTILITY_CLI%" -c %CONNECT% !STLINK_CONNECT_MODE! -P "%FIRMWARE_PATH%" %START_ADDRESS% !STLINK_SKIP_ERASE! !STLINK_VERIFY!
                  "%STLINK_UTILITY_CLI%" -c %CONNECT% !STLINK_CONNECT_MODE! -P "%FIRMWARE_PATH%" %START_ADDRESS% !STLINK_SKIP_ERASE! !STLINK_VERIFY!
                  set "STLINK_FLASH_EXIT=!ERRORLEVEL!"
                ) else (
                  echo [EXEC] "%STLINK_UTILITY_CLI%" -c %CONNECT% !STLINK_CONNECT_MODE! -P "%FIRMWARE_PATH%" !STLINK_SKIP_ERASE! !STLINK_VERIFY!
                  "%STLINK_UTILITY_CLI%" -c %CONNECT% !STLINK_CONNECT_MODE! -P "%FIRMWARE_PATH%" !STLINK_SKIP_ERASE! !STLINK_VERIFY!
                  set "STLINK_FLASH_EXIT=!ERRORLEVEL!"
                )
                if not "!STLINK_FLASH_EXIT!"=="0" exit /b !STLINK_FLASH_EXIT!
                if "%WRITE_VERIFY%"=="1" echo [WRITE_VERIFY] PASS
                set "STLINK_RESET=-Rst"
                if "%COMPLETION_ACTION%"=="复位运行" set "STLINK_RESET=-Run"
                if not "%COMPLETION_ACTION%"=="不处理" (
                  echo [EXEC] "%STLINK_UTILITY_CLI%" -c %CONNECT% !STLINK_CONNECT_MODE! !STLINK_RESET!
                  "%STLINK_UTILITY_CLI%" -c %CONNECT% !STLINK_CONNECT_MODE! !STLINK_RESET!
                  set "STLINK_RESET_EXIT=!ERRORLEVEL!"
                  exit /b !STLINK_RESET_EXIT!
                )
                exit /b 0
