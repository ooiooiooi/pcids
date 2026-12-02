"""Interpret verification output without matching command lines or filenames."""
import re
from typing import Optional


def parse_write_verification_result(log: str) -> Optional[bool]:
    passed = False
    for line in (log or "").splitlines():
        marker = re.fullmatch(r"\s*\[WRITE_VERIFY\]\s+(PASS|FAIL)(?:\s*:\s*.*)?\s*", line)
        if marker:
            if marker.group(1) == "FAIL":
                return False
            passed = True
        elif re.match(r"^\s*(?:ERROR:\s*|\[ERROR\]\s*)?(?:Verification|Verify)\s+(?:failed|failure|mismatch)\b(?:[.!:]|\s|$)", line, re.I):
            return False
    return True if passed else None
