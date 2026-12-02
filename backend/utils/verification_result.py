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


def execution_success_message(task_type: str, write_verification: Optional[bool] = None) -> str:
    if task_type == "board":
        return "数据写入完成，写入后校验通过。" if write_verification is True else "数据写入完成。"
    if task_type == "hybrid":
        return "混合协同任务完成。"
    return "安装完成。"
