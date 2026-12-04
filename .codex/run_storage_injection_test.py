from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _app_data_root() -> Path:
    configured = str(os.environ.get("PCIDS_DATA_DIR") or "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path(os.environ["APPDATA"]) / "PCIDS"


def _admin_username(root: Path) -> str:
    db_path = root / "app_data.db"
    with sqlite3.connect(db_path) as connection:
        row = connection.execute(
            "SELECT username FROM users WHERE username = 'admin' AND status = 1 LIMIT 1"
        ).fetchone()
        if row:
            return str(row[0])
        row = connection.execute(
            "SELECT username FROM users WHERE status = 1 ORDER BY id LIMIT 1"
        ).fetchone()
    if not row:
        raise RuntimeError("No enabled PCIDS user is available for the test")
    return str(row[0])


def _token(root: Path, username: str) -> str:
    secret = (root / "secret.key").read_text(encoding="utf-8").strip().encode("utf-8")
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64url(
        json.dumps(
            {"sub": username, "exp": int(time.time()) + 3600},
            separators=(",", ":"),
        ).encode()
    )
    signature = _b64url(hmac.new(secret, f"{header}.{payload}".encode(), hashlib.sha256).digest())
    return f"{header}.{payload}.{signature}"


def _request(
    base_url: str,
    token: str,
    method: str,
    path: str,
    payload: dict | None = None,
) -> dict:
    raw = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}{path}",
        data=raw,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=50) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {body}") from exc


def _verify_cleanup(config: dict) -> dict:
    try:
        import paramiko

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        client.connect(
            hostname=config["target_ip"],
            port=config["ssh_port"],
            username=config["login_username"],
            password=config["login_password"],
            timeout=10,
            auth_timeout=10,
            banner_timeout=10,
            look_for_keys=False,
            allow_agent=False,
        )
        command = (
            "COUNT=$(find /tmp -maxdepth 1 -type f -name '.pcids_storage_full_*' "
            "| wc -l); FREE=$(df -Pk /tmp | awk 'NR==2 {print $4}'); "
            "printf '%s %s' \"$COUNT\" \"$FREE\""
        )
        _stdin, stdout, stderr = client.exec_command(command, timeout=15)
        output = stdout.read().decode("utf-8", errors="replace").strip()
        error = stderr.read().decode("utf-8", errors="replace").strip()
        client.close()
        if error:
            raise RuntimeError(error)
        parts = output.split()
        count = int(parts[0])
        free_kb = int(parts[1])
        return {
            "verified": count == 0,
            "temporary_files_remaining": count,
            "free_kb_after_recovery": free_kb,
        }
    except Exception as exc:
        return {"verified": False, "verification_error": str(exc)}


def main() -> None:
    base_url = str(os.environ.get("PCIDS_TEST_BASE_URL") or "http://127.0.0.1:8000")
    target_ip = str(os.environ.get("PCIDS_TEST_TARGET_IP") or "").strip()
    login_username = str(os.environ.get("PCIDS_TEST_LOGIN_USERNAME") or "").strip()
    login_password = str(os.environ.get("PCIDS_TEST_LOGIN_PASSWORD") or "")
    origin = str(os.environ.get("PCIDS_TEST_ORIGIN") or "PCIDS").strip()
    if not target_ip or not login_username or not login_password:
        raise RuntimeError("Missing test target credentials")

    root = _app_data_root()
    username = _admin_username(root)
    token = _token(root, username)
    connection_payload = {
        "target_ip": target_ip,
        "ssh_port": 22,
        "login_username": login_username,
        "auth_type": "password",
        "login_password": login_password,
        "ssh_private_key_path": "",
    }
    connection_response = _request(
        base_url,
        token,
        "POST",
        "/api/injections/storage-full/connection-test",
        connection_payload,
    )
    connection_data = connection_response.get("data") or {}
    if not connection_data.get("success"):
        raise RuntimeError(
            "Storage injection connection preflight failed: "
            + str(connection_data.get("message") or connection_data)
        )

    config = {
        "default_target": target_ip,
        "method": "single",
        "location": "/tmp",
        "size": 1,
        "strategy": "auto",
        **connection_payload,
    }
    created = _request(
        base_url,
        token,
        "POST",
        "/api/injections",
        {
            "type": "storage_full",
            "target": target_ip,
            "config": json.dumps(config, ensure_ascii=False),
            "status": 0,
        },
    )
    injection_id = int((created.get("data") or {}).get("id") or 0)
    if injection_id <= 0:
        raise RuntimeError(f"Injection scenario creation failed: {created}")

    started = _request(
        base_url,
        token,
        "POST",
        f"/api/injections/{injection_id}/execute",
    )
    run_id = int((started.get("data") or {}).get("run_id") or 0)
    if run_id <= 0:
        raise RuntimeError(f"Injection execution did not return run_id: {started}")

    detail = {}
    deadline = time.time() + 240
    while time.time() < deadline:
        response = _request(
            base_url,
            token,
            "GET",
            f"/api/injections/runs/{run_id}",
        )
        detail = response.get("data") or {}
        if int(detail.get("exec_status") or 0) != 1:
            break
        time.sleep(1)
    else:
        raise RuntimeError(f"Injection run {run_id} did not finish within 240 seconds")

    cleanup = _verify_cleanup(config)
    result_text = str(detail.get("result") or "")
    output = {
        "origin": origin,
        "connection_success": bool(connection_data.get("success")),
        "injection_id": injection_id,
        "run_id": run_id,
        "task_no": detail.get("task_no"),
        "exec_status": detail.get("exec_status"),
        "execution_success": int(detail.get("exec_status") or 0) == 2,
        "cleanup": cleanup,
        "result_tail": result_text[-1500:],
    }
    print(json.dumps(output, ensure_ascii=False))
    if not output["execution_success"] or not cleanup.get("verified"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
