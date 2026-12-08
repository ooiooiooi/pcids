"""Report the occupied addresses and SHA-256 of each firmware block."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.utils.flash_readback import firmware_ranges
from backend.utils.firmware_policy import MAX_PROFILE_LENGTH, FirmwarePolicyError, inspect_firmware_file, parse_firmware_policy


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--address", help="Base address for a raw BIN file")
    parser.add_argument("--block-size", type=int, default=4096)
    parser.add_argument("--policy", type=Path, help="Apply a board's firmware address rules from a JSON file")
    args = parser.parse_args()
    if not 256 <= args.block_size <= 1024 * 1024:
        parser.error("block size must be between 256 and 1048576")
    try:
        if args.policy is not None:
            with args.policy.open(encoding="utf-8-sig") as source:
                policy = parse_firmware_policy(source.read(MAX_PROFILE_LENGTH + 1))
            if policy is None:
                raise FirmwarePolicyError("固件地址规则文件为空")
            inspection = inspect_firmware_file(args.image, args.address, policy)
            print(json.dumps({
                "image": args.image.name,
                "firmware_check": inspection.summary(),
                "segments": [
                    {"start": hex(item.start), "end_exclusive": hex(item.end), "size": item.end - item.start}
                    for item in inspection.ranges
                ],
            }, indent=2))
            return
        ranges = firmware_ranges(args.image, args.address)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    segments = []
    for address, data in ranges:
        blocks = []
        for offset in range(0, len(data), args.block_size):
            block = data[offset:offset + args.block_size]
            blocks.append({
                "address": hex(address + offset),
                "size": len(block),
                "sha256": hashlib.sha256(block).hexdigest(),
            })
        segments.append({
            "start": hex(address),
            "end_exclusive": hex(address + len(data)),
            "size": len(data),
            "blocks": blocks,
        })
    print(json.dumps({"image": args.image.name, "segments": segments}, indent=2))


if __name__ == "__main__":
    main()
