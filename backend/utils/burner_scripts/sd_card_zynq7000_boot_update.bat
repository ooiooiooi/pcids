@echo off
setlocal EnableExtensions EnableDelayedExpansion
set "SCRIPT_NAME=sd_card_zynq7000_boot_update"
set "BURNER_NAME=SD卡文件写入"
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

if "%SD_TARGET_PATH%"=="" (
  echo [ERROR] 未配置 SD_TARGET_PATH，无法写入 SD 卡。
  exit /b 2
)
if not exist "%SD_TARGET_PATH%" (
  echo [ERROR] SD 卡目标路径不存在: %SD_TARGET_PATH%
  exit /b 2
)
copy /Y "%FIRMWARE_PATH%" "%SD_TARGET_PATH%\" >nul
if errorlevel 1 exit /b !ERRORLEVEL!
if "%COMPLETION_ACTION%"=="自动弹出SD卡" echo [INFO] 已写入，请在系统托盘安全弹出 SD 卡。
exit /b 0
