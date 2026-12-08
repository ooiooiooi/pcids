import argparse
import importlib
import json
from pathlib import Path

from .validation import FLASH, check_artifact, check_segment, inspect_firmware


def verify_vectors(directory):
    total = 0
    for path in sorted(directory.glob("*_checks.py")):
        cases = importlib.import_module(f".{path.stem}", __package__).CASES
        for case in cases:
            check, first, second, third, expected = case
            if check == "range":
                actual = check_segment(FLASH, first, second, third)
            elif check == "artifact":
                actual = check_artifact(first, second, third)
            else:
                raise ValueError(f"Unknown case kind: {check}")
            if actual != expected:
                raise ValueError(f"{path.name} case {total}: expected {expected}, got {actual}")
            total += 1
    return total


def main():
    parser = argparse.ArgumentParser()
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--image", type=Path)
    action.add_argument("--verify", action="store_true")
    parser.add_argument("--address")
    parser.add_argument("--sha256")
    args = parser.parse_args()
    if args.verify:
        print(json.dumps({"checks_passed": verify_vectors(Path(__file__).resolve().parent)}))
    else:
        print(json.dumps(inspect_firmware(args.image, args.address, args.sha256), indent=2))


if __name__ == "__main__":
    main()
