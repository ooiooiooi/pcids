from __future__ import annotations

import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from backend.utils.network_injection import (
    NetworkInjectionConfigError,
    normalize_network_error_config,
    quote_remote,
    run_remote_shell_command,
)


def build_remote_script(config: dict, run_marker: str) -> str:
    location = str(config.get("location") or "/tmp").strip()
    if location == "custom":
        location = str(config.get("custom_location") or "").strip()
    if not location.startswith("/"):
        raise ValueError("填充位置必须是目标服务器上的绝对路径")

    method = str(config.get("method") or "single").strip().lower()
    if method not in {"single", "multi"}:
        raise ValueError("填充方式仅支持 single 或 multi")

    size = config.get("size", 50)
    if size == "custom":
        size = config.get("custom_size")
    try:
        target_percent = int(str(size).strip().removesuffix("%"))
    except ValueError as exc:
        raise ValueError("目标占用率必须是整数百分比") from exc
    if not 1 <= target_percent <= 99:
        raise ValueError("目标占用率需在 1-99 之间")

    strategy = str(config.get("strategy") or "auto").strip().lower()
    if strategy not in {"auto", "manual"}:
        raise ValueError("清理策略仅支持 auto 或 manual")

    location_q = quote_remote(location)
    prefix_q = quote_remote(f".pcids_storage_full_{run_marker}")
    return f"""
set -e
LOCATION={location_q}
PREFIX={prefix_q}
METHOD={quote_remote(method)}
TARGET_PERCENT={target_percent}
STRATEGY={quote_remote(strategy)}

mkdir -p "$LOCATION"
if [ ! -d "$LOCATION" ] || [ ! -w "$LOCATION" ]; then
  echo "__PCIDS_STORAGE_ERROR__:目标路径不存在或当前用户不可写: $LOCATION"
  exit 21
fi

DISK_BLOCKS="$(LC_ALL=C df -Pk "$LOCATION" | awk 'NR==2 && $2 ~ /^[0-9]+$/ && $3 ~ /^[0-9]+$/ && $4 ~ /^[0-9]+$/ {{print $2, $3, $4}}')"
read -r TOTAL_KB USED_KB AVAILABLE_KB <<EOF
$DISK_BLOCKS
EOF
if [ -z "$DISK_BLOCKS" ] || [ "$TOTAL_KB" -le 0 ] || [ "$USED_KB" -gt "$TOTAL_KB" ]; then
  echo "__PCIDS_STORAGE_ERROR__:无法读取目标分区容量、已用空间和可用空间: $LOCATION"
  exit 22
fi

# df 的可用空间可能已扣除保留块，按实际已用量计算差额。
FILL_KB=$((TOTAL_KB * TARGET_PERCENT / 100 - USED_KB))
echo "[INFO] 目标服务器路径: $LOCATION"
echo "[INFO] 分区总容量: $TOTAL_KB KiB，已用: $USED_KB KiB，可用: $AVAILABLE_KB KiB，目标占用率: $TARGET_PERCENT%"
if [ "$FILL_KB" -le 0 ]; then
  echo "[SUCCESS] 当前占用率已达到或超过目标占用率，无需填充"
  exit 0
fi
if [ "$FILL_KB" -gt "$AVAILABLE_KB" ]; then
  echo "__PCIDS_STORAGE_ERROR__:达到目标占用率 $TARGET_PERCENT% 还需填充 $FILL_KB KiB，当前可用 $AVAILABLE_KB KiB，空间不足"
  exit 23
fi

cleanup_files() {{
  rm -f -- "$LOCATION/$PREFIX".*.bin
}}
trap 'if [ "$STRATEGY" = "auto" ]; then cleanup_files; fi' EXIT INT TERM

echo "[EXEC] 本次需填充 $FILL_KB KiB，正在创建存储占用文件..."

write_file() {{
  FILE_KB=$1
  FILE_PATH=$2
  dd if=/dev/zero of="$FILE_PATH" bs=1M count="$((FILE_KB / 1024))" status=none
  if [ "$((FILE_KB % 1024))" -gt 0 ]; then
    dd if=/dev/zero bs=1K count="$((FILE_KB % 1024))" status=none >> "$FILE_PATH"
  fi
}}

FILE_COUNT=1
if [ "$METHOD" = "multi" ]; then
  FILE_COUNT=5
  if [ "$FILL_KB" -lt "$FILE_COUNT" ]; then FILE_COUNT=$FILL_KB; fi
fi
INDEX=1
while [ "$INDEX" -le "$FILE_COUNT" ]; do
  FILE_SIZE=$((FILL_KB / FILE_COUNT))
  if [ "$INDEX" -le "$((FILL_KB % FILE_COUNT))" ]; then FILE_SIZE=$((FILE_SIZE + 1)); fi
  write_file "$FILE_SIZE" "$LOCATION/$PREFIX.$INDEX.bin"
  INDEX=$((INDEX + 1))
done

AFTER_KB="$(df -Pk "$LOCATION" | awk 'NR==2 {{print $4}}')"
AFTER_MB=$((AFTER_KB / 1024))
echo "[SUCCESS] 存储占用文件创建完成，注入后可用空间: $AFTER_MB MB"
if [ "$STRATEGY" = "auto" ]; then
  cleanup_files
  trap - EXIT INT TERM
  FINAL_KB="$(df -Pk "$LOCATION" | awk 'NR==2 {{print $4}}')"
  FINAL_MB=$((FINAL_KB / 1024))
  echo "[SUCCESS] 临时占用文件已自动清理，恢复后可用空间: $FINAL_MB MB"
else
  trap - EXIT INT TERM
  echo "[INFO] 手动清理模式：已保留 $LOCATION/$PREFIX.*.bin"
fi
""".strip()


def main() -> None:
    if len(sys.argv) < 3:
        print("用法: python storage_full.py <target> <config_json>")
        raise SystemExit(1)

    target = sys.argv[1]
    try:
        raw_config = json.loads(sys.argv[2])
    except json.JSONDecodeError:
        raw_config = {}

    try:
        ssh_config = normalize_network_error_config(
            raw_config,
            target=target,
            require_interface=False,
        )
        remote_script = build_remote_script(raw_config, str(raw_config.get("run_marker") or os.getpid()))
        return_code, output = run_remote_shell_command(
            ssh_config,
            remote_script,
            timeout_seconds=3600,
        )
    except (NetworkInjectionConfigError, ValueError) as exc:
        print(f"[ERROR] {exc}")
        raise SystemExit(1) from exc
    except Exception as exc:
        print(f"[ERROR] 存储注入执行异常: {exc}")
        raise SystemExit(1) from exc

    if output:
        print(output)
    raise SystemExit(return_code)


if __name__ == "__main__":
    main()
