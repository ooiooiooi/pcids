"""Read-only checks for proposed firmware address ranges and artifact identity."""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from backend.utils.flash_readback import firmware_ranges


@dataclass(frozen=True)
class AddressProfile:
    start: int
    end: int
    protected_start: int
    protected_end: int
    alignment: int = 4
    max_bytes: int = 0x8000


FLASH = AddressProfile(0x08000000, 0x08020000, 0x08010000, 0x08011000)
SUPPORTED_FORMATS = frozenset({"bin", "hex", "ihex", "elf", "axf"})


def check_segment(profile, address, length, maximum=None):
    if length <= 0:
        return "empty"
    if address < profile.start:
        return "below_flash"
    end = address + length
    if end > profile.end:
        return "beyond_flash"
    if address % profile.alignment:
        return "unaligned"
    if address < profile.protected_end and end > profile.protected_start:
        return "protected"
    if length > (profile.max_bytes if maximum is None else maximum):
        return "too_large"
    return "ready"


def check_artifact(format_name, expected_hash, actual_hash):
    if format_name not in SUPPORTED_FORMATS:
        return "unsupported_format"
    if expected_hash is not None and actual_hash != expected_hash:
        return "checksum_mismatch"
    return "ready"


def inspect_firmware(path, raw_address=None, expected_sha256=None):
    path = Path(path)
    digest = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    actual_sha256 = digest.hexdigest()
    state = check_artifact(path.suffix.lower().removeprefix("."), expected_sha256, actual_sha256)
    result = {"artifact": path.name, "sha256": actual_sha256, "status": state, "segments": []}
    if state != "ready":
        return result
    for start, data in firmware_ranges(path, raw_address):
        status = check_segment(FLASH, start, len(data))
        result["segments"].append({"start": hex(start), "length": len(data), "status": status})
    if any(segment["status"] != "ready" for segment in result["segments"]):
        result["status"] = "range_rejected"
    return result
