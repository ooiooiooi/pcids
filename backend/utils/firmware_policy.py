"""Validate the occupied addresses of a firmware image against its board profile."""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
from typing import Iterable

from backend.utils.flash_readback import firmware_ranges_from_stream


MAX_PROFILE_LENGTH = 8192
MAX_FIRMWARE_FILE_BYTES = 16 * 1024 * 1024
MAX_INTERVALS = 64
MAX_FIRMWARE_PARTS = 131072
ADDRESS_LIMIT = 1 << 64
SUPPORTED_SUFFIXES = frozenset({".bin", ".hex", ".ihex", ".elf", ".axf"})
ADDRESS_PATTERN = re.compile(r"(?:0[xX][a-fA-F0-9]{1,17}|[0-9]{1,20})\Z")


class FirmwarePolicyError(ValueError):
    """A board profile or firmware image failed validation."""


@dataclass(frozen=True, order=True)
class AddressRange:
    start: int
    end: int

    def serialize(self) -> dict[str, str]:
        return {"start": hex(self.start), "end": hex(self.end)}


@dataclass(frozen=True)
class FirmwarePolicy:
    allowed: tuple[AddressRange, ...]
    reserved: tuple[AddressRange, ...]
    alignment: int
    max_program_bytes: int | None

    def serialize(self) -> str:
        return json.dumps({
            "allowed": [item.serialize() for item in self.allowed],
            "reserved": [item.serialize() for item in self.reserved],
            "alignment": self.alignment,
            "max_program_bytes": self.max_program_bytes,
        }, separators=(",", ":"))


@dataclass(frozen=True)
class FirmwareInspection:
    md5: str
    sha256: str
    file_bytes: int
    programmed_bytes: int
    ranges: tuple[AddressRange, ...]
    policy_sha256: str

    def summary(self) -> dict:
        return {
            "file_bytes": self.file_bytes,
            "programmed_bytes": self.programmed_bytes,
            "range_count": len(self.ranges),
            "first_address": hex(self.ranges[0].start),
            "end_exclusive": hex(self.ranges[-1].end),
            "sha256": self.sha256,
            "policy_sha256": self.policy_sha256,
        }


def parse_address(raw: object, field: str, maximum: int = ADDRESS_LIMIT - 1) -> int:
    if type(raw) is int:
        value = raw
    elif isinstance(raw, str) and ADDRESS_PATTERN.fullmatch(raw.strip()):
        text = raw.strip()
        value = int(text, 16 if text.lower().startswith("0x") else 10)
    else:
        raise FirmwarePolicyError(f"{field} 必须为十六进制或十进制整数地址")
    if not 0 <= value <= maximum:
        raise FirmwarePolicyError(f"{field} 超出地址范围")
    return value


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise FirmwarePolicyError(f"固件地址规则包含重复字段 {key}")
        result[key] = value
    return result


def _read_intervals(raw: object, field: str) -> tuple[AddressRange, ...]:
    if not isinstance(raw, list) or len(raw) > MAX_INTERVALS:
        raise FirmwarePolicyError(f"{field} 必须为数组，最多包含 {MAX_INTERVALS} 个地址区间")
    intervals = []
    for index, record in enumerate(raw, 1):
        label = f"{field} 第 {index} 项"
        if not isinstance(record, dict) or set(record) != {"start", "end"}:
            raise FirmwarePolicyError(f"{label} 需要 start 和 end 两个字段")
        start = parse_address(record["start"], f"{label}起始地址")
        end = parse_address(record["end"], f"{label}结束地址", ADDRESS_LIMIT)
        if end <= start:
            raise FirmwarePolicyError(f"{label}结束地址必须大于起始地址")
        intervals.append(AddressRange(start, end))

    merged: list[AddressRange] = []
    for interval in sorted(intervals):
        if merged and interval.start <= merged[-1].end:
            previous = merged[-1]
            merged[-1] = AddressRange(previous.start, max(previous.end, interval.end))
        else:
            merged.append(interval)
    return tuple(merged)


def parse_firmware_policy(raw: str | None) -> FirmwarePolicy | None:
    if raw is None or not raw.strip():
        return None
    if len(raw) > MAX_PROFILE_LENGTH:
        raise FirmwarePolicyError("固件地址规则超出长度限制")
    try:
        data = json.loads(raw, object_pairs_hook=_unique_object)
    except FirmwarePolicyError:
        raise
    except (ValueError, RecursionError) as exc:
        raise FirmwarePolicyError("固件地址规则须为有效的 JSON 对象") from exc
    if not isinstance(data, dict) or set(data) - {"allowed", "reserved", "alignment", "max_program_bytes"}:
        raise FirmwarePolicyError("固件地址规则仅支持 allowed、reserved、alignment 和 max_program_bytes")

    allowed = _read_intervals(data.get("allowed"), "allowed")
    if not allowed:
        raise FirmwarePolicyError("至少配置一个固件可写地址区间")
    reserved = _read_intervals(data.get("reserved", []), "reserved")
    allowed_starts = [item.start for item in allowed]
    for interval in reserved:
        index = bisect_right(allowed_starts, interval.start) - 1
        if index < 0 or interval.end > allowed[index].end:
            raise FirmwarePolicyError("保留区间必须完全位于可写地址区间内")
    if reserved == allowed:
        raise FirmwarePolicyError("保留区间占用了全部可写地址")

    alignment = data.get("alignment", 1)
    if type(alignment) is not int or not 1 <= alignment <= 65536 or alignment & (alignment - 1):
        raise FirmwarePolicyError("起始对齐字节数必须为 1 至 65536 之间的 2 的幂")
    maximum = data.get("max_program_bytes")
    if maximum is not None and (type(maximum) is not int or not 1 <= maximum <= MAX_FIRMWARE_FILE_BYTES):
        raise FirmwarePolicyError(f"最大写入字节数须在 1 至 {MAX_FIRMWARE_FILE_BYTES} 之间")
    return FirmwarePolicy(allowed, reserved, alignment, maximum)


def _check_ranges(policy: FirmwarePolicy, ranges: tuple[AddressRange, ...]) -> None:
    allowed_starts = [item.start for item in policy.allowed]
    reserved_ends = [item.end for item in policy.reserved]
    for interval in ranges:
        label = f"{interval.start:#x} 至 {interval.end:#x}（不含结束地址）"
        if interval.start % policy.alignment:
            raise FirmwarePolicyError(f"固件区间 {label} 未按 {policy.alignment} 字节对齐")
        allowed_index = bisect_right(allowed_starts, interval.start) - 1
        if allowed_index < 0 or interval.end > policy.allowed[allowed_index].end:
            raise FirmwarePolicyError(f"固件区间 {label} 超出板卡可写地址")
        reserved_index = bisect_right(reserved_ends, interval.start)
        if reserved_index < len(policy.reserved) and policy.reserved[reserved_index].start < interval.end:
            raise FirmwarePolicyError(f"固件区间 {label} 与板卡保留区间重叠")


def inspect_firmware(chunks: Iterable[bytes], suffix: str, address: object, policy: FirmwarePolicy) -> FirmwareInspection:
    suffix = suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise FirmwarePolicyError("固件地址检查支持 BIN、HEX、IHEX、ELF 和 AXF 格式")
    bin_address = parse_address(address, "BIN 起始地址") if suffix == ".bin" else None
    md5 = hashlib.md5()
    sha256 = hashlib.sha256()
    with BytesIO() as image:
        for chunk in chunks:
            if image.tell() + len(chunk) > MAX_FIRMWARE_FILE_BYTES:
                raise FirmwarePolicyError(f"固件文件超过 {MAX_FIRMWARE_FILE_BYTES} 字节的地址检查上限")
            image.write(chunk)
            md5.update(chunk)
            sha256.update(chunk)
        size = image.tell()
        image.seek(0)
        try:
            parsed = firmware_ranges_from_stream(
                image, suffix, bin_address, max_parts=MAX_FIRMWARE_PARTS, max_bytes=MAX_FIRMWARE_FILE_BYTES,
            )
        except ValueError as exc:
            raise FirmwarePolicyError(f"固件格式解析失败（{suffix[1:].upper()}）：{exc}") from exc

    ranges = tuple(AddressRange(start, start + len(data)) for start, data in parsed)
    _check_ranges(policy, ranges)
    programmed_bytes = sum(item.end - item.start for item in ranges)
    if policy.max_program_bytes is not None and programmed_bytes > policy.max_program_bytes:
        raise FirmwarePolicyError(f"固件写入量 {programmed_bytes} 字节超过板卡限制 {policy.max_program_bytes} 字节")
    return FirmwareInspection(
        md5.hexdigest(), sha256.hexdigest(), size, programmed_bytes, ranges,
        hashlib.sha256(policy.serialize().encode("utf-8")).hexdigest(),
    )


def inspect_firmware_file(path: str | Path, address: object, policy: FirmwarePolicy) -> FirmwareInspection:
    path = Path(path)
    with path.open("rb") as stream:
        return inspect_firmware(iter(lambda: stream.read(1024 * 1024), b""), path.suffix, address, policy)
