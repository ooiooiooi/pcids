import argparse
import difflib
import json
import os
import re

from pyocd import __version__ as pyocd_version
from pyocd.core.exceptions import Error
from pyocd.core.helpers import ConnectHelper
from pyocd.target import TARGET, normalise_target_type_name
from pyocd.target.pack.pack_target import PackTargets

TARGET_ALIASES = {"LPC5526": "lpc5526", "LPC55S16": "lpc55s16", "LPC55S69": "lpc55s69", "NRF52832": "nrf52832", "NRF52833": "nrf52833", "NRF52840": "nrf52840", "RP2040": "rp2040"}
TARGET_REGEX_RULES = [["^STM32F051[A-Z0-9]+$", "stm32f051"], ["^STM32F103RC[A-Z0-9]*$", "stm32f103rc"], ["^STM32F412[A-Z]E[A-Z0-9]*$", "stm32f412xe"], ["^STM32F412[A-Z]G[A-Z0-9]*$", "stm32f412xg"], ["^STM32F429[A-Z]G[A-Z0-9]*$", "stm32f429xg"], ["^STM32F429[A-Z]I[A-Z0-9]*$", "stm32f429xi"], ["^STM32F439[A-Z]G[A-Z0-9]*$", "stm32f439xg"], ["^STM32F439[A-Z]I[A-Z0-9]*$", "stm32f439xi"], ["^STM32F767[A-Z0-9]+$", "stm32f767zi"], ["^STM32L031[A-Z]6[A-Z0-9]*$", "stm32l031x6"], ["^STM32L432[A-Z]C[A-Z0-9]*$", "stm32l432kc"], ["^STM32L475[A-Z]C[A-Z0-9]*$", "stm32l475xc"], ["^STM32L475[A-Z]E[A-Z0-9]*$", "stm32l475xe"], ["^STM32L475[A-Z]G[A-Z0-9]*$", "stm32l475xg"], ["^STM32H723[A-Z0-9]+$", "stm32h723xx"], ["^STM32H743[A-Z0-9]+$", "stm32h743xx"], ["^STM32H750[A-Z0-9]+$", "stm32h750xx"], ["^STM32H7B0[A-Z0-9]+$", "stm32h7b0xx"], ["^LPC55S69[A-Z0-9]*$", "lpc55s69"], ["^LPC5526[A-Z0-9]*$", "lpc5526"], ["^LPC55S16[A-Z0-9]*$", "lpc55s16"], ["^LPC55S36[A-Z0-9]*$", "lpc55s36"], ["^LPC54(114|XXX|[A-Z0-9]+)$", "lpc54114"], ["^LPC5460[0-9][A-Z0-9]*$", "lpc54608"], ["^LPC82[0-9][A-Z0-9]*$", "lpc824"], ["^LPC84[0-9][A-Z0-9]*$", "lpc845"], ["^LPC80[0-9][A-Z0-9]*$", "lpc800"], ["^NRF52832[A-Z0-9]*$", "nrf52832"], ["^NRF52833[A-Z0-9]*$", "nrf52833"], ["^NRF52840[A-Z0-9]*$", "nrf52840"], ["^NRF52[A-Z0-9]*$", "nrf52"], ["^NRF91[A-Z0-9]*$", "nrf91"], ["^RP2040([A-Z0-9_]+)?$", "rp2040"], ["^MIMXRT101[0-5][A-Z0-9_]*$", "mimxrt1010"], ["^MIMXRT102[0-9][A-Z0-9_]*$", "mimxrt1020"], ["^MIMXRT105[0-9][A-Z0-9_]*$", "mimxrt1050"], ["^MIMXRT106[0-9][A-Z0-9_]*$", "mimxrt1060"], ["^MIMXRT117[0-9][A-Z0-9_]*CM7$", "mimxrt1170_cm7"], ["^MIMXRT117[0-9][A-Z0-9_]*CM4$", "mimxrt1170_cm4"], ["^MIMXRT117[0-9][A-Z0-9_]*$", "mimxrt1170_cm7"], ["^HC32F003[A-Z0-9]*$", "hc32f003"], ["^HC32F005[A-Z0-9]*$", "hc32f005"], ["^HC32F030[A-Z0-9]*$", "hc32f030"], ["^HC32F072[A-Z0-9]*$", "hc32f072"], ["^HC32F115[A-Z0-9]*$", "hc32f115"], ["^HC32F120[A-Z0-9]*$", "hc32f120"], ["^HC32F155[A-Z0-9]*$", "hc32f155"], ["^HC32F160[A-Z0-9]*$", "hc32f160"], ["^HC32F190[A-Z0-9]*$", "hc32f190"], ["^HC32F196[A-Z0-9]*$", "hc32f196"], ["^HC32F334[A-Z0-9]*$", "hc32f334"], ["^HC32F448[A-Z0-9]*$", "hc32f448"], ["^HC32F451[A-Z0-9]*$", "hc32f451"], ["^HC32F452[A-Z0-9]*$", "hc32f452"], ["^HC32F460[A-Z0-9]*$", "hc32f460"], ["^HC32F467[A-Z0-9]*$", "hc32f467"], ["^HC32F472[A-Z0-9]*$", "hc32f472"], ["^HC32F4A0[A-Z0-9]*$", "hc32f4a0"], ["^HC32F4A2[A-Z0-9]*$", "hc32f4a2"], ["^HC32L072[A-Z0-9]*$", "hc32l072"], ["^HC32L073[A-Z0-9]*$", "hc32l073"], ["^HC32L110[A-Z0-9]*$", "hc32l110"], ["^HC32L130[A-Z0-9]*$", "hc32l130"], ["^HC32L136[A-Z0-9]*$", "hc32l136"], ["^HC32L190[A-Z0-9]*$", "hc32l190"], ["^HC32L196[A-Z0-9]*$", "hc32l196"], ["^HC32M120[A-Z0-9]*$", "hc32m120"], ["^HC32M423[A-Z0-9]*$", "hc32m423xa"]]
OFFLINE_TARGETS = (
    (r"stm32f103c8(?:[a-z][0-9])?", "stm32f103c8", "PCIDS_PYOCD_STM32F1_PACK"),
    (r"stm32f407vg(?:t[0-9x])?", "stm32f407vgtx", "PCIDS_PYOCD_STM32F4_PACK"),
)


def _resolve_target(target_chip):
    raw = str(target_chip or "").strip()
    normalized_input = normalise_target_type_name(raw) if raw else ""
    offline_target, pack_env = next(
        ((target, env) for pattern, target, env in OFFLINE_TARGETS if re.fullmatch(pattern, normalized_input)),
        ("", ""),
    )
    connectivity_target = re.fullmatch(r"(stm32f10[57][rv][8bc])(?:t[0-9])?", normalized_input)
    if connectivity_target:
        offline_target = connectivity_target.group(1)
        pack_env = "PCIDS_PYOCD_STM32F1_PACK"
    pack = os.environ.get(pack_env, "") if pack_env else ""
    use_pack = bool(pack and os.path.isfile(pack))
    if use_pack:
        PackTargets.populate_targets_from_pack(pack)
    candidates = []
    matched_by = ""
    target_keys = sorted(TARGET.keys())

    def _append_candidate(candidate):
        normalized_candidate = normalise_target_type_name(candidate) if candidate else ""
        if normalized_candidate and normalized_candidate not in candidates:
            candidates.append(normalized_candidate)
        return normalized_candidate

    exact_candidate = _append_candidate(normalized_input)
    if exact_candidate and exact_candidate in TARGET:
        matched_by = "exact"
        resolved = exact_candidate
    else:
        resolved = ""
    alias_target = offline_target or TARGET_ALIASES.get(raw.upper())
    if not resolved and alias_target:
        normalized_alias = _append_candidate(alias_target)
        if normalized_alias and normalized_alias in TARGET:
            matched_by = "alias"
            resolved = normalized_alias
    if not resolved:
        for pattern, regex_target in TARGET_REGEX_RULES:
            if raw and re.fullmatch(pattern, raw.upper()):
                normalized_regex_target = _append_candidate(regex_target)
                if normalized_regex_target and normalized_regex_target in TARGET:
                    matched_by = "regex"
                    resolved = normalized_regex_target
                break
    similarity_seed = candidates[-1] if candidates else (normalized_input or normalise_target_type_name(raw) or raw.lower())
    close_matches = difflib.get_close_matches(similarity_seed, target_keys, n=5) if similarity_seed else []
    return {
        "input": raw,
        "normalized_input": normalized_input,
        "candidates": candidates,
        "resolved_target": resolved,
        "target_supported": bool(resolved),
        "pack_env": pack_env if use_pack else "",
        "device_pack_missing": bool(pack_env and not use_pack and not resolved),
        "matched_by": matched_by,
        "resolution_reason": matched_by,
        "close_matches": close_matches,
    }


def _collect_probes(expected_unique_id, trim_probe_nul=False):
    def normalize_unique_id(value):
        # Some CMSIS-DAP firmwares (notably GDLinker_V3) expose a
        # fixed-width USB serial descriptor padded with NUL bytes.
        # Remove padding only; matching remains exact afterwards.
        normalized = str(value or "").strip()
        return normalized.rstrip("\x00").strip() if trim_probe_nul else normalized

    expected_unique_id = normalize_unique_id(expected_unique_id)
    probes = []
    for probe in ConnectHelper.get_all_connected_probes(blocking=False):
        probes.append(
            {
                "unique_id": normalize_unique_id(getattr(probe, "unique_id", "")),
                "description": str(getattr(probe, "description", "") or ""),
                "vendor_name": str(getattr(probe, "vendor_name", "") or ""),
                "product_name": str(getattr(probe, "product_name", "") or ""),
            }
        )
    matches = [probe for probe in probes if probe["unique_id"] == expected_unique_id]
    return probes, matches


def _stm32_device_mismatch(target, probe_id, interface):
    if target.startswith(("stm32f105", "stm32f107")):
        expected_id = 0x418
    elif target == "stm32f407vgtx":
        expected_id = 0x413
    else:
        return None

    try:
        session = ConnectHelper.session_with_chosen_probe(
            unique_id=probe_id, blocking=False, return_first=True,
            options={
                "target_override": "cortex_m",
                "connect_mode": "attach",
                "no_config": True,
                "resume_on_disconnect": False,
                "frequency": 100000,
                "dap_protocol": interface,
            },
        )
        if session is not None:
            with session:
                device_id = session.target.read32(0xE0042000) & 0xFFF
            if device_id not in (0, 0xFFF, expected_id):
                return device_id, expected_id
    except (Error, OSError):
        # The regular connection and under-reset retry still handle
        # targets whose device ID cannot be read in attach mode.
        pass
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["preflight"])
    parser.add_argument("--target-chip", required=True)
    parser.add_argument("--probe-unique-id", required=True)
    parser.add_argument("--trim-probe-nul", action="store_true")
    parser.add_argument("--check-stm32-id", choices=["swd", "jtag"])
    args = parser.parse_args()

    target_info = _resolve_target(args.target_chip)
    probes, matches = _collect_probes(
        str(args.probe_unique_id or ""),
        trim_probe_nul=bool(args.trim_probe_nul),
    )
    if args.check_stm32_id and target_info["target_supported"] and len(matches) == 1:
        mismatch = _stm32_device_mismatch(
            target_info["resolved_target"], args.probe_unique_id, args.check_stm32_id,
        )
        if mismatch:
            actual, expected = mismatch
            print(f"[ERROR] STM32 device ID mismatch for {args.target_chip}: "
                  f"detected 0x{actual:03X}, expected 0x{expected:03X}")
            return 2
    payload = {
        "pyocd_version": pyocd_version,
        "target": target_info,
        "resolved_target": target_info["resolved_target"],
        "target_supported": target_info["target_supported"],
        "probe_unique_id": str(args.probe_unique_id or ""),
        "exact_match_count": len(matches),
        "matched_probes": matches,
        "probes": probes,
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
