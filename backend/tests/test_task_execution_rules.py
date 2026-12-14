from __future__ import annotations

import json
import unittest

from fastapi import HTTPException

from backend.models.burner import Burner
from backend.models.script import Script
from backend.models.task import BurningTask
from backend.utils.burner_automation import SYSTEM_SCRIPT_CATALOG
from backend.utils.task_execution import build_execution_plan, get_task_timeout_seconds, validate_script_execution_config


def build_script(default_config: dict, name: str = "demo_script") -> Script:
    return Script(
        id=1,
        name=name,
        type="flash",
        content="echo demo",
        default_config_json=json.dumps(default_config, ensure_ascii=False),
    )


def build_task() -> BurningTask:
    return BurningTask(
        id=1,
        software_name="demo",
        task_type="board",
        burner_id=1,
    )


def build_burner(
    sn: str = "ST123456",
    burner_type: str = "ST-LINK",
    location: str | None = None,
    port: str | None = None,
    config_json: str | None = None,
) -> Burner:
    return Burner(
        id=1,
        name="demo-burner",
        type=burner_type,
        sn=sn,
        location=location,
        port=port,
        config_json=config_json,
    )


class TaskExecutionRuleTests(unittest.TestCase):
    def test_timeout_minutes_are_converted_to_seconds(self):
        self.assertEqual(get_task_timeout_seconds({"timeout_minutes": 2}, default=120), 120)
        self.assertEqual(get_task_timeout_seconds({"timeout_minutes": 120}, default=120), 7200)

    def test_hdsc_requires_a_specific_chip_model(self):
        script = build_script({}, name="hdsc_ccid_arm_mcu_flash")
        for target in ("", "HDSC MCU", "HDSC MCU开发板"):
            with self.subTest(target=target), self.assertRaises(HTTPException) as context:
                validate_script_execution_config({"target_chip": target}, script, artifact_name="Project.hex")
            self.assertEqual(context.exception.status_code, 400)
            self.assertIn("实际芯片型号", context.exception.detail)

        config = validate_script_execution_config({"chip_model": "HC32L130J8TA"}, script, artifact_name="Project.hex")
        self.assertEqual(config["chip_model"], "HC32L130J8TA")

    def test_hex_artifact_allows_empty_start_address(self):
        script = build_script(
            {
                "interface_type": "SWD",
                "interface_type_options": ["SWD", "JTAG"],
                "start_address": "",
                "start_address_label": "起始地址",
            }
        )

        normalized = validate_script_execution_config({}, script, artifact_name="Project.hex")

        self.assertEqual(normalized.get("interface_type"), "SWD")
        self.assertIn(normalized.get("start_address"), {None, ""})

    def test_bin_artifact_requires_start_address(self):
        script = build_script(
            {
                "start_address": "",
                "start_address_label": "起始地址",
            }
        )

        with self.assertRaises(HTTPException) as context:
            validate_script_execution_config({}, script, artifact_name="firmware.bin")

        self.assertEqual(context.exception.status_code, 400)
        self.assertIn("请输入起始地址", context.exception.detail)

    def test_optional_select_field_can_be_empty_when_not_required(self):
        script = build_script(
            {
                "interface_type_options": ["SWD", "JTAG"],
            }
        )

        normalized = validate_script_execution_config({}, script, artifact_name="Project.hex")

        self.assertIsNone(normalized.get("interface_type"))

    def test_required_select_field_still_blocks_when_empty(self):
        script = build_script(
            {
                "interface_type_options": ["SWD", "JTAG"],
                "required_fields": ["interface_type"],
            }
        )

        with self.assertRaises(HTTPException) as context:
            validate_script_execution_config({}, script, artifact_name="Project.hex")

        self.assertEqual(context.exception.status_code, 400)
        self.assertIn("请选择接口类型", context.exception.detail)


    def test_invalid_numeric_option_is_rejected(self):
        script = build_script(
            {
                "write_speed_khz": 1000,
                "speed_options": [500, 1000, 2000],
            }
        )

        with self.assertRaises(HTTPException) as context:
            validate_script_execution_config(
                {"write_speed_khz": "not-a-number"},
                script,
                artifact_name="Project.hex",
            )

        self.assertEqual(context.exception.status_code, 400)

    def test_al321_flash_requires_boot_bin_and_elf(self):
        script = build_script(
            {
                "execution_operation": "SRAM下载",
                "execution_operation_options": ["SRAM下载", "Flash固化"],
                "target_config_file": "",
                "target_config_file_label": "ZynqMP ELF文件(.elf)",
                "start_address": "0x0",
            },
            name="al321_fpga_mcu_flash",
        )

        with self.assertRaises(HTTPException) as context:
            validate_script_execution_config(
                {"execution_operation": "Flash固化", "target_config_file": "fsbl.elf"},
                script,
                artifact_name="system.bit",
            )
        self.assertIn("BOOT.bin", context.exception.detail)

        normalized = validate_script_execution_config(
            {"execution_operation": "Flash固化", "target_config_file": "zynqmp_fsbl.elf"},
            script,
            artifact_name="BOOT.bin",
        )
        self.assertEqual(normalized["target_config_file"], "zynqmp_fsbl.elf")

        normalized = validate_script_execution_config(
            {"execution_operation": "Flash固化", "target_config_file": "CAN.elf"},
            script,
            artifact_name="BOOT.bin",
        )
        self.assertEqual(normalized["target_config_file"], "CAN.elf")

        with self.assertRaises(HTTPException) as context:
            validate_script_execution_config(
                {"execution_operation": "SRAM下载"},
                script,
                artifact_name="BOOT.bin",
            )
        self.assertIn("SRAM下载需要选择 FPGA bitstream", context.exception.detail)

    def test_xds510plus_validates_seed_f28335_inputs(self):
        script = build_script(
            {
                "interface_type": "JTAG",
                "interface_type_options": ["JTAG"],
                "target_config_file": "",
                "target_config_file_label": "目标配置文件",
            },
            name="xds510plus_dsp_flash",
        )

        normalized = validate_script_execution_config({}, script, artifact_name="M405C_Control.out")
        self.assertEqual(normalized.get("target_config_file", ""), "")

        normalized = validate_script_execution_config(
            {"target_config_file": r"D:\workspace\pcids\tools\burners\XDS510plus\targets\seed_xds510plus_f28335.ccxml"},
            script,
            artifact_name="M405C_Control.out",
        )
        self.assertEqual(normalized["target_config_file"], r"D:\workspace\pcids\tools\burners\XDS510plus\targets\seed_xds510plus_f28335.ccxml")

        with self.assertRaises(HTTPException):
            validate_script_execution_config({}, script, artifact_name="firmware.bin")
        with self.assertRaises(HTTPException):
            validate_script_execution_config(
                {"target_config_file": "wrong.xml"}, script, artifact_name="M405C_Control.out"
            )
        with self.assertRaises(HTTPException):
            validate_script_execution_config(
                {"target_chip": "TMS320F2808"}, script, artifact_name="M405C_Control.out"
            )

    def test_strict_swd_scripts_require_target_chip(self):
        script = build_script({}, name="stlink_stm32_mcu_flash")

        with self.assertRaises(HTTPException) as context:
            validate_script_execution_config({}, script, artifact_name="Project.hex")

        self.assertEqual(context.exception.status_code, 400)
        self.assertIn("未配置 TARGET_CHIP", context.exception.detail)

    def test_strict_swd_scripts_reject_unsafe_target_chip(self):
        script = build_script({}, name="stlink_stm32_mcu_flash")

        with self.assertRaises(HTTPException) as context:
            validate_script_execution_config({"target_chip": 'STM32H743ZIT6"&whoami'}, script, artifact_name="Project.hex")

        self.assertEqual(context.exception.status_code, 400)
        self.assertIn("TARGET_CHIP", context.exception.detail)

    def test_strict_swd_scripts_require_valid_start_address_for_bin(self):
        script = build_script({}, name="pwlink_v2_arm_mcu_flash")

        with self.assertRaises(HTTPException) as missing_context:
            validate_script_execution_config({"target_chip": "STM32F407VGT6"}, script, artifact_name="firmware.bin")
        self.assertIn("START_ADDRESS", missing_context.exception.detail)

        with self.assertRaises(HTTPException) as invalid_context:
            validate_script_execution_config(
                {"target_chip": "STM32F407VGT6", "start_address": "0xZZ"},
                script,
                artifact_name="firmware.bin",
            )
        self.assertIn("START_ADDRESS", invalid_context.exception.detail)

    def test_hex_and_elf_allow_empty_start_address_for_strict_swd_scripts(self):
        script = build_script({}, name="swd_downloader_arm_mcu_flash")

        hex_normalized = validate_script_execution_config(
            {"target_chip": "STM32F407VGT6"},
            script,
            artifact_name="firmware.hex",
        )
        elf_normalized = validate_script_execution_config(
            {"target_chip": "STM32F407VGT6"},
            script,
            artifact_name="firmware.elf",
        )

        self.assertEqual(hex_normalized["target_chip"], "STM32F407VGT6")
        self.assertEqual(elf_normalized["target_chip"], "STM32F407VGT6")
        self.assertIn(hex_normalized.get("start_address"), {None, ""})
        self.assertIn(elf_normalized.get("start_address"), {None, ""})

    def test_build_execution_plan_rejects_missing_burner_serial_for_strict_scripts(self):
        script = build_script({}, name="stlink_stm32_mcu_flash")

        with self.assertRaises(HTTPException) as context:
            build_execution_plan(
                build_task(),
                {"target_chip": "STM32F407VGT6", "start_address": "0x08000000"},
                None,
                build_burner(sn=""),
                script,
                used_file_path="firmware.bin",
            )

        self.assertEqual(context.exception.status_code, 400)
        self.assertIn("未配置 BURNER_SN", context.exception.detail)

    def test_build_execution_plan_accepts_strict_scripts_with_probe_serial_and_valid_address(self):
        script = build_script({}, name="pwlink_v2_arm_mcu_flash")

        plan = build_execution_plan(
            build_task(),
            {"target_chip": "STM32F407VGT6", "start_address": "134217728"},
            None,
            build_burner(sn="PW-001"),
            script,
            used_file_path="firmware.bin",
        )

        self.assertEqual(plan.runtime_env["TARGET_CHIP"], "STM32F407VGT6")
        self.assertEqual(plan.runtime_env["BURNER_SN"], "PW-001")
        self.assertEqual(plan.runtime_env["START_ADDRESS"], "134217728")

    def test_build_execution_plan_rejects_unsafe_burner_serial_for_strict_scripts(self):
        script = build_script({}, name="pwlink_v2_arm_mcu_flash")

        with self.assertRaises(HTTPException) as context:
            build_execution_plan(
                build_task(),
                {"target_chip": "STM32H743ZIT6", "start_address": "0x08000000"},
                None,
                build_burner(sn='PW-001"&calc'),
                script,
                used_file_path="firmware.bin",
            )

        self.assertEqual(context.exception.status_code, 400)
        self.assertIn("BURNER_SN", context.exception.detail)

    def test_build_execution_plan_infers_al321_flash_serial_from_usb_instance(self):
        script = build_script({}, name="al321_fpga_mcu_flash")

        plan = build_execution_plan(
            build_task(),
            {"execution_operation": "Flash固化"},
            None,
            build_burner(
                sn="",
                burner_type="AL321",
                location=r"USB\VID_0403&PID_6014\210512180081",
            ),
            script,
            used_file_path="firmware.bin",
        )

        self.assertEqual(plan.runtime_env["BURNER_SN"], "210512180081")

    def test_build_execution_plan_upgrades_legacy_al321_flash_timeout_only(self):
        al321_script = build_script({}, name="al321_fpga_mcu_flash")
        burner = build_burner(
            sn="210512180081",
            burner_type="AL321",
            location=r"USB\VID_0403&PID_6014\210512180081",
        )

        flash_plan = build_execution_plan(
            build_task(),
            {"execution_operation": "Flash固化", "timeout_seconds": 600},
            None,
            burner,
            al321_script,
            used_file_path="BOOT.bin",
        )
        sram_plan = build_execution_plan(
            build_task(),
            {"execution_operation": "SRAM下载", "timeout_seconds": 600},
            None,
            burner,
            al321_script,
            used_file_path="design.bit",
        )
        other_plan = build_execution_plan(
            build_task(),
            {
                "timeout_seconds": 600,
                "target_chip": "STM32F407VGT6",
                "start_address": "0x08000000",
            },
            None,
            build_burner(sn="STLINK-1", burner_type="ST-LINK"),
            build_script({}, name="stlink_stm32_mcu_flash"),
            used_file_path="firmware.bin",
        )

        self.assertEqual(flash_plan.timeout_seconds, 1200)
        self.assertEqual(flash_plan.runtime_env["TIMEOUT_SECONDS"], "1200")
        self.assertEqual(sram_plan.timeout_seconds, 600)
        self.assertEqual(other_plan.timeout_seconds, 600)

    def test_al321_jtag_frequency_is_optional_and_only_applies_to_flash(self):
        name = "al321_fpga_mcu_flash"
        defaults = next(item["default_config"] for item in SYSTEM_SCRIPT_CATALOG if item["name"] == name)
        script = build_script(defaults, name=name)
        burner = build_burner(sn="210512180081", burner_type="AL321")
        for operation, artifact, frequency, expected in (
            ("Flash固化", "BOOT.bin", None, "0"),
            ("Flash固化", "BOOT.bin", "15 MHz", "15000000"),
            ("SRAM下载", "design.bit", "15 MHz", "0"),
        ):
            with self.subTest(operation=operation, frequency=frequency):
                config = validate_script_execution_config(
                    {"execution_operation": operation, "target_config_file": "fsbl.elf", "tck_frequency": frequency},
                    script,
                    artifact_name=artifact,
                )
                plan = build_execution_plan(build_task(), config, None, burner, script, used_file_path=artifact)
                self.assertEqual(plan.runtime_env["AL321_JTAG_FREQUENCY_HZ"], expected)

    def test_al321_verified_flash_uses_a_longer_timeout_only_when_unspecified(self):
        name = "al321_fpga_mcu_flash"
        defaults = next(item["default_config"] for item in SYSTEM_SCRIPT_CATALOG if item["name"] == name)
        script = build_script(defaults, name=name)
        burner = build_burner(sn="210512180081", burner_type="AL321")
        for verify, timeout, expected in ((True, None, 3600), (False, None, 1200), (True, 5400, 5400), (True, 1200, 1200)):
            with self.subTest(verify=verify, timeout=timeout):
                config = {"execution_operation": "Flash固化", "write_verify": verify, "timeout_seconds": timeout}
                plan = build_execution_plan(build_task(), config, None, burner, script, used_file_path="BOOT.bin")
                self.assertEqual(plan.timeout_seconds, expected)
                self.assertEqual(plan.runtime_env["TIMEOUT_SECONDS"], str(expected))

    def test_build_execution_plan_rejects_al321_flash_without_stable_serial(self):
        script = build_script({}, name="al321_fpga_mcu_flash")

        with self.assertRaises(HTTPException) as context:
            build_execution_plan(
                build_task(),
                {"execution_operation": "Flash固化"},
                None,
                build_burner(
                    sn="",
                    burner_type="AL321",
                    location=r"USB\VID_0403&PID_6014\7&16B090BC&0&2",
                ),
                script,
                used_file_path="firmware.bin",
            )

        self.assertEqual(context.exception.status_code, 400)
        self.assertIn("AL321 Flash 固化必须绑定稳定的 BURNER_SN", context.exception.detail)

    def test_build_execution_plan_infers_al321_flash_serial_from_usb_binding_pnp_device_id(self):
        script = build_script({}, name="al321_fpga_mcu_flash")

        plan = build_execution_plan(
            build_task(),
            {"execution_operation": "Flash固化"},
            None,
            build_burner(
                sn="",
                burner_type="AL321",
                location="",
                config_json=json.dumps(
                    {
                        "usb_binding": {
                            "pnp_device_id": r"USB\VID_0403&PID_6014\210512180081",
                            "location_info": "Port_#0011.Hub_#0001",
                        }
                    },
                    ensure_ascii=False,
                ),
            ),
            script,
            used_file_path="firmware.bin",
        )

        self.assertEqual(plan.runtime_env["BURNER_SN"], "210512180081")
        self.assertEqual(plan.runtime_env["BURNER_LOCATION"], r"USB\VID_0403&PID_6014\210512180081")


if __name__ == "__main__":
    unittest.main()
