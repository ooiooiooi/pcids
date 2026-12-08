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
    action.add_argument("--scan-catalog", action="store_true", help="Describe the synthetic source corpus")
    action.add_argument("--scan-profile", help="Select a synthetic validation profile by identifier")
    parser.add_argument("--address")
    parser.add_argument("--sha256")
    parser.add_argument("--scan-input", type=Path, help="A JSON object to inspect with the selected profile")
    args = parser.parse_args()
    if args.scan_input is not None and args.scan_profile is None:
        parser.error("--scan-input requires --scan-profile")
    if args.scan_catalog:
        from .source_volume.core import describe_corpus
        print(json.dumps(describe_corpus(), ensure_ascii=False, indent=2))
    elif args.scan_profile:
        from .source_volume.core import get_profile
        try:
            profile = get_profile(args.scan_profile)
            if args.scan_input is None:
                result = {"profile": profile.identifier, "input": profile.example()}
            else:
                with args.scan_input.open(encoding="utf-8-sig") as source:
                    document = json.load(source)
                if not isinstance(document, dict):
                    raise ValueError("The source corpus input must be a JSON object")
                result = profile.evaluate(document)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.verify:
        print(json.dumps({"checks_passed": verify_vectors(Path(__file__).resolve().parent)}))
    else:
        print(json.dumps(inspect_firmware(args.image, args.address, args.sha256), indent=2))


if __name__ == "__main__":
    main()
