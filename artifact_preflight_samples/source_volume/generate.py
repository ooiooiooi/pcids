"""Write a reproducible synthetic corpus with an exact nonblank source budget."""
from __future__ import annotations

import argparse
from math import gcd
from pathlib import Path


BATCHES = 192
PROFILES_PER_BATCH = 4
PROFILE_COUNT = BATCHES * PROFILES_PER_BATCH

FAMILIES = (
    ("M05", "artifact", "制品与项目管理", ("build_number", "archive_size", "repository_mode", "release_lock", "project_title", "artifact_key", "sha256")),
    ("M06", "product", "产品管理", ("product_revision", "memory_alignment", "chip_family", "has_bootloader", "board_note", "board_key", "profile_digest")),
    ("M07", "burner", "烧录器管理", ("probe_limit", "transfer_alignment", "interface_kind", "enabled", "device_label", "probe_key", "catalog_digest")),
    ("M08", "script", "脚本管理", ("script_revision", "buffer_alignment", "interpreter", "system_script", "script_label", "script_key", "script_digest")),
    ("M09", "flash", "板卡烧录", ("image_size", "program_alignment", "write_mode", "verify_write", "firmware_label", "image_key", "image_digest")),
    ("M10", "install", "系统应用安装", ("timeout_seconds", "package_alignment", "system_family", "retain_package", "deployment_label", "deployment_key", "package_digest")),
    ("M11", "hybrid", "混合协同", ("serial_timeout", "frame_alignment", "transfer_mode", "retain_output", "channel_label", "channel_key", "session_digest")),
    ("M12", "history", "执行履历", ("attempt_count", "duration_bucket", "result_category", "archived", "report_label", "record_key", "evidence_digest")),
    ("M13", "recovery", "异常与恢复记录", ("recovery_timeout", "event_alignment", "recovery_state", "pending_review", "event_label", "event_key", "record_digest")),
    ("M14", "protocol", "协议结果验证", ("payload_size", "payload_alignment", "channel_type", "allow_empty", "packet_label", "packet_key", "payload_digest")),
    ("M21", "runtime", "执行适配与基础服务", ("runtime_version", "work_alignment", "runtime_kind", "offline", "runtime_label", "runtime_key", "runtime_digest")),
)

_BATCH_HEADER = '"""Generated synthetic source profiles."""\nfrom ..core import Criterion, RuleProfile\n'


def profile_class_name(number: int) -> str:
    return f"Profile{number:04}"


def batch_name(number: int) -> str:
    start = number * PROFILES_PER_BATCH
    tags = (FAMILIES[index % len(FAMILIES)][1] for index in range(start, start + PROFILES_PER_BATCH))
    cycle_length = len(FAMILIES) // gcd(len(FAMILIES), PROFILES_PER_BATCH)
    part = number // cycle_length + 1
    return f"{'_'.join(tags)}_rules_part_{part:02}"


def criterion_source(number: int, slot: int, fields: tuple[str, ...]) -> str:
    kind = slot % len(fields)
    name = f"{fields[kind]}_{number:04}_{slot:04}"
    required = slot % 13 != 0
    flag = "" if required else ", required=False"
    seed = number * 4099 + slot * 19
    if kind == 0:
        lower = 1 + seed % 8192
        args = f"'integer_range', low={lower}, high={lower + 4 + seed % 6144}"
    elif kind == 1:
        args = f"'aligned_integer', low={seed % 65536}, high={2 ** (1 + seed % 8)}"
    elif kind == 2:
        choices = tuple(f"{fields[kind]}_{seed + offset}" for offset in (0, 7, 29))
        args = f"'one_of', choices={choices!r}"
    elif kind == 3:
        args = "'flag'"
    elif kind in (4, 5):
        operation = "text_length" if kind == 4 else "identifier"
        lower = 1 + seed % 12
        args = f"'{operation}', low={lower}, high={lower + 5 + seed % 48}"
    else:
        args = f"'hex_digest', low={(32, 40, 64, 96)[seed % 4]}"
    return f"        Criterion({name!r}, {args}{flag}),"


def render_profile(number: int, criterion_count: int) -> list[str]:
    code, _, label, fields = FAMILIES[(number - 1) % len(FAMILIES)]
    return [
        "",
        "",
        f"class {profile_class_name(number)}(RuleProfile):",
        f"    identifier = '{code}-{number:04}'",
        f"    module_code = '{code}'",
        f"    label = {label!r}",
        "    validations = (",
        *(criterion_source(number, slot, fields) for slot in range(1, criterion_count + 1)),
        "    )",
    ]


def render_registry() -> str:
    rows = ['"""Static references from the corpus entry to every generated profile class."""']
    for batch in range(BATCHES):
        start = batch * PROFILES_PER_BATCH + 1
        names = ", ".join(profile_class_name(number) for number in range(start, start + PROFILES_PER_BATCH))
        rows.append(f"from .{batch_name(batch)} import {names}")
    rows.extend(["", "PROFILE_CLASSES = ("])
    for number in range(1, PROFILE_COUNT + 1):
        rows.append(f"    {profile_class_name(number)},")
    rows.extend([")", "PROFILES_BY_NAME = {profile.identifier: profile for profile in PROFILE_CLASSES}"])
    return "\n".join(rows) + "\n"


def count_nonblank(content: str) -> int:
    return sum(bool(line.strip()) for line in content.splitlines())


def static_line_count(registry: str, initializer: str) -> int:
    profile_lines = sum(count_nonblank("\n".join(render_profile(number, 0))) for number in range(1, PROFILE_COUNT + 1))
    return profile_lines + count_nonblank(_BATCH_HEADER) * BATCHES + count_nonblank(registry) + count_nonblank(initializer)


def render_corpus(line_budget: int) -> dict[str, str]:
    registry = render_registry()
    initializer = '"""Machine-generated corpus with explicit static imports in registry.py."""\n'
    available = line_budget - static_line_count(registry, initializer)
    if available < PROFILE_COUNT * min(len(family[3]) for family in FAMILIES):
        raise ValueError("The requested source budget is too small for the selected corpus size")
    base_count, remainder = divmod(available, PROFILE_COUNT)
    files = {"__init__.py": initializer, "registry.py": registry}
    for batch in range(BATCHES):
        start = batch * PROFILES_PER_BATCH + 1
        rows = []
        for number in range(start, start + PROFILES_PER_BATCH):
            rows.extend(render_profile(number, base_count + int(number <= remainder)))
        files[batch_name(batch) + ".py"] = _BATCH_HEADER + "\n".join(rows) + "\n"
    return files


def write_corpus(source_directory: Path, files: dict[str, str]) -> None:
    source_directory.mkdir(exist_ok=True)
    encoded = {name: content.encode("utf-8") for name, content in files.items()}
    for child in source_directory.glob("*.py"):
        if child.name not in encoded or child.read_bytes() != encoded[child.name]:
            raise FileExistsError(f"Existing source differs from the generated corpus: {child.name}")
    for name, body in encoded.items():
        target = source_directory / name
        if not target.exists():
            with target.open("xb") as stream:
                stream.write(body)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nonblank-lines", required=True, type=int, help="Size of the generated directory, counting nonblank Python lines")
    args = parser.parse_args()
    try:
        files = render_corpus(args.nonblank_lines)
        actual = sum(count_nonblank(body) for body in files.values())
        if actual != args.nonblank_lines:
            raise ValueError(f"Requested {args.nonblank_lines} lines, but the source layout produces {actual}")
        write_corpus(Path(__file__).with_name("generated"), files)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"{len(files)} Python files, {PROFILE_COUNT} profile classes, {actual} nonblank lines")


if __name__ == "__main__":
    main()
