#!/usr/bin/env python3
"""PCIDS offline license issuer. Build and distribute separately from the app."""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import re
import secrets
import sqlite3
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, time as datetime_time, timezone
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from typing import Any, Dict, Optional

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.utils.app_paths import get_app_data_root  # noqa: E402
from backend.utils.license_manager import (  # noqa: E402
    LICENSE_FILE_NAME,
    LICENSE_PRODUCT_CODE,
    LICENSE_SCHEMA_VERSION,
    canonical_json,
    encode_signature,
    format_machine_code,
    format_utc,
    get_license_dir,
    get_machine_identity,
    utc_now,
)


ISSUER_PRIVATE_KEY_NAME = "issuer_private_key.pem"
ISSUER_PUBLIC_KEY_NAME = "license_public_key.pem"
ISSUER_PASSWORD_FILE_NAME = "issuer_password.txt"
ISSUER_LEDGER_NAME = "issuer_ledger.db"
WINDOWS_PRIVATE_KEY_NAME = "issuer_private_key.pcissuer"
WINDOWS_LEDGER_NAME = "issuer_ledger.json"
WINDOWS_KEY_CONTEXT = b"PCIDS-License-Issuer-v1"
WINDOWS_KEY_ITERATIONS = 300_000


def application_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def running_pcids_data_root() -> Optional[Path]:
    try:
        port = int(os.environ.get("PCIDS_BACKEND_PORT") or 8000)
        if not 1 <= port <= 65535:
            return None
        connection = HTTPConnection("127.0.0.1", port, timeout=0.75)
        try:
            connection.request("GET", "/api/license/status")
            response = connection.getresponse()
            if response.status != 200:
                return None
            payload = json.loads(response.read(16 * 1024))
        finally:
            connection.close()

        data = payload["data"]
        license_path = Path(data["license_path"])
        license_dir = license_path.parent
        if not license_path.is_absolute() or license_path.name != LICENSE_FILE_NAME or license_dir.name != "license":
            return None
        if not (license_dir / "installation_id").is_file():
            return None
        data_root = license_dir.parent
        if get_machine_identity(data_root)["machine_code"] == data["machine_code"]:
            return data_root
    except (OSError, HTTPException, ValueError, KeyError, TypeError):
        pass
    return None


def installed_pcids_data_root() -> Optional[Path]:
    if sys.platform == "win32":
        import winreg

        # InstallLocation keys from the NSIS app IDs com.pcids.app and com.pcids.win7.private-test.
        for guid in ("3691bb0b-efb9-50e3-bc52-8d869c3d12b9", "66c3b088-9697-56ab-8b58-3de69fe7c802"):
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                    try:
                        with winreg.OpenKey(hive, f"Software\\{guid}", 0, winreg.KEY_READ | view) as key:
                            location, _ = winreg.QueryValueEx(key, "InstallLocation")
                    except OSError:
                        continue
                    if location:
                        data_root = Path(location) / "data"
                        if data_root.is_dir():
                            return data_root
    return None


def default_license_data_root() -> Path:
    if not os.environ.get("PCIDS_DATA_DIR", "").strip():
        running_root = running_pcids_data_root()
        if running_root is not None:
            return running_root
        if getattr(sys, "frozen", False):
            installed_root = installed_pcids_data_root()
            if installed_root is not None:
                return installed_root
    return get_app_data_root()


def resolve_signing_target(machine_code: str, selected_root: Optional[Path]) -> tuple[str, Optional[Path]]:
    pasted = machine_code.strip().upper()
    if re.fullmatch(r"[0-9A-F]{64}", pasted):
        fingerprint = pasted.lower()
        display_code = format_machine_code(fingerprint)
    elif re.fullmatch(r"PCIDS(?:-[0-9A-F]{4}){6}", pasted):
        fingerprint = ""
        display_code = pasted
    else:
        raise ValueError("机器码格式不正确，请从 PCIDS 授权页面复制。")

    roots = (selected_root, installed_pcids_data_root(), get_app_data_root())
    for path in roots:
        if path is None or not (path / "license" / "installation_id").is_file():
            continue
        identity = get_machine_identity(path)
        if identity["machine_code"] == display_code and (not fingerprint or identity["fingerprint"] == fingerprint):
            return identity["fingerprint"], path
    if fingerprint:
        return fingerprint, None
    raise ValueError("本机找不到与短机器码匹配的安装。请从目标电脑的授权页面复制机器码（含完整指纹）。")


def parse_expiration(value: str) -> Optional[str]:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        if len(raw) == 10:
            parsed = datetime.combine(datetime.fromisoformat(raw).date(), datetime_time(23, 59, 59))
            parsed = parsed.replace(tzinfo=timezone.utc)
        else:
            normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
            parsed = datetime.fromisoformat(normalized)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
        if parsed.astimezone(timezone.utc) <= utc_now():
            raise ValueError("授权截止日期必须晚于当前时间")
        return format_utc(parsed)
    except ValueError as exc:
        if str(exc) == "授权截止日期必须晚于当前时间":
            raise
        raise ValueError("授权截止日期格式应为 YYYY-MM-DD") from exc


def read_password(password_file: Optional[Path], prompt: bool = True) -> bytes:
    if password_file and password_file.is_file():
        password = password_file.read_text(encoding="utf-8").strip()
    elif prompt:
        password = getpass.getpass("签发私钥密码: ").strip()
    else:
        raise FileNotFoundError(f"未找到签发密码文件: {password_file}")
    if len(password) < 16:
        raise ValueError("签发私钥密码至少需要 16 个字符")
    return password.encode("utf-8")


def _atomic_write(path: Path, content: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_bytes(content)
    try:
        os.chmod(temporary, mode)
    except OSError:
        pass
    os.replace(temporary, path)


def export_windows_private_key(
    issuer_dir: Path,
    output_path: Optional[Path] = None,
) -> Path:
    """Export the existing issuer key in the native Windows tool format."""
    issuer_dir = issuer_dir.expanduser().resolve(strict=False)
    password = read_password(issuer_dir / ISSUER_PASSWORD_FILE_NAME, prompt=False)
    private_key = load_private_key(issuer_dir / ISSUER_PRIVATE_KEY_NAME, password)
    seed = private_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    salt = os.urandom(16)
    nonce = os.urandom(12)
    derived_key = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=WINDOWS_KEY_ITERATIONS,
    ).derive(password)
    ciphertext = AESGCM(derived_key).encrypt(nonce, seed, WINDOWS_KEY_CONTEXT)
    container = {
        "version": 1,
        "product": LICENSE_PRODUCT_CODE,
        "kdf": "PBKDF2-HMAC-SHA256",
        "iterations": WINDOWS_KEY_ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
    }
    target = (output_path or issuer_dir / WINDOWS_PRIVATE_KEY_NAME).expanduser().resolve(strict=False)
    _atomic_write(
        target,
        (json.dumps(container, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
    )
    return target


def initialize_issuer(
    issuer_dir: Path,
    public_key_output: Path,
    force: bool = False,
) -> Dict[str, str]:
    issuer_dir = issuer_dir.expanduser().resolve(strict=False)
    issuer_dir.mkdir(parents=True, exist_ok=True)
    private_path = issuer_dir / ISSUER_PRIVATE_KEY_NAME
    password_path = issuer_dir / ISSUER_PASSWORD_FILE_NAME
    ledger_path = issuer_dir / ISSUER_LEDGER_NAME
    windows_private_path = issuer_dir / WINDOWS_PRIVATE_KEY_NAME
    windows_ledger_path = issuer_dir / WINDOWS_LEDGER_NAME
    public_key_output = public_key_output.expanduser().resolve(strict=False)

    protected_paths = (private_path, password_path, windows_private_path, public_key_output)
    if not force and any(path.exists() for path in protected_paths):
        raise FileExistsError("签发密钥已存在；如需重建请显式使用 --force")

    password_text = secrets.token_urlsafe(36)
    password = password_text.encode("ascii")
    private_key = Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.BestAvailableEncryption(password),
    )
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )

    private_path.write_bytes(private_pem)
    password_path.write_text(password_text, encoding="utf-8")
    public_key_output.parent.mkdir(parents=True, exist_ok=True)
    public_key_output.write_bytes(public_pem)
    try:
        os.chmod(private_path, 0o600)
        os.chmod(password_path, 0o600)
    except OSError:
        pass
    initialize_ledger(ledger_path)
    export_windows_private_key(issuer_dir, windows_private_path)
    if force or not windows_ledger_path.exists():
        _atomic_write(windows_ledger_path, b'{\n  "version": 1,\n  "issues": []\n}\n')
    return {
        "issuer_dir": str(issuer_dir),
        "private_key": str(private_path),
        "password_file": str(password_path),
        "ledger": str(ledger_path),
        "windows_private_key": str(windows_private_path),
        "windows_ledger": str(windows_ledger_path),
        "public_key": str(public_key_output),
    }


def initialize_ledger(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(path))) as connection, connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS license_issues (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                customer_id TEXT NOT NULL,
                customer_name TEXT NOT NULL,
                machine_fingerprint TEXT NOT NULL,
                machine_code TEXT NOT NULL,
                installation_no INTEGER NOT NULL,
                installation_limit INTEGER NOT NULL,
                license_id TEXT NOT NULL,
                issued_at TEXT NOT NULL,
                expires_at TEXT,
                license_path TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                UNIQUE(customer_id, machine_fingerprint)
            )
            """
        )
        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS uq_license_issues_customer_slot
            ON license_issues(customer_id, installation_no)
            """
        )


def load_private_key(private_path: Path, password: bytes) -> Ed25519PrivateKey:
    if not private_path.is_file():
        raise FileNotFoundError(f"未找到签发私钥: {private_path}")
    try:
        loaded = serialization.load_pem_private_key(private_path.read_bytes(), password=password)
    except Exception as exc:
        raise ValueError("签发私钥或密码不正确") from exc
    if not isinstance(loaded, Ed25519PrivateKey):
        raise ValueError("签发私钥类型不是 Ed25519")
    return loaded


def reserve_installation_number(
    ledger_path: Path,
    customer_id: str,
    customer_name: str,
    machine_fingerprint: str,
    machine_code: str,
    installation_limit: int,
) -> int:
    if installation_limit < 1:
        raise ValueError("授权机器总数必须大于 0")
    initialize_ledger(ledger_path)
    with closing(sqlite3.connect(str(ledger_path), timeout=15)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute(
            """
            SELECT installation_no
            FROM license_issues
            WHERE customer_id = ? AND machine_fingerprint = ?
            """,
            (customer_id, machine_fingerprint),
        ).fetchone()
        if existing:
            installation_no = int(existing[0])
            if installation_limit < installation_no:
                raise ValueError(f"授权机器总数不能小于当前机器序号 {installation_no}")
            return installation_no

        issued_count = int(
            connection.execute(
                "SELECT COUNT(*) FROM license_issues WHERE customer_id = ?",
                (customer_id,),
            ).fetchone()[0]
        )
        if issued_count >= installation_limit:
            raise ValueError(f"客户 {customer_name} 已达到 {installation_limit} 台机器的授权上限")
        maximum = connection.execute(
            "SELECT COALESCE(MAX(installation_no), 0) FROM license_issues WHERE customer_id = ?",
            (customer_id,),
        ).fetchone()[0]
        return int(maximum) + 1


def save_issue(ledger_path: Path, payload: Dict[str, Any], license_path: Path) -> None:
    with closing(sqlite3.connect(str(ledger_path), timeout=15)) as connection, connection:
        connection.execute(
            """
            INSERT INTO license_issues (
                customer_id, customer_name, machine_fingerprint, machine_code,
                installation_no, installation_limit, license_id, issued_at,
                expires_at, license_path, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(customer_id, machine_fingerprint) DO UPDATE SET
                customer_name = excluded.customer_name,
                installation_limit = excluded.installation_limit,
                license_id = excluded.license_id,
                issued_at = excluded.issued_at,
                expires_at = excluded.expires_at,
                license_path = excluded.license_path,
                payload_json = excluded.payload_json
            """,
            (
                payload["customer_id"],
                payload["customer_name"],
                payload["machine_fingerprint"],
                payload["machine_code"],
                payload["installation_no"],
                payload["installation_limit"],
                payload["license_id"],
                payload["issued_at"],
                payload["expires_at"],
                str(license_path),
                json.dumps(payload, ensure_ascii=False, sort_keys=True),
            ),
        )


def issue_license(
    issuer_dir: Path,
    data_root: Optional[Path],
    customer_id: str,
    customer_name: str,
    installation_limit: int,
    expires_at: str = "",
    features: Optional[list[str]] = None,
    password: Optional[bytes] = None,
    *,
    prompt_for_password: bool = True,
    target_fingerprint: Optional[str] = None,
    output_path: Optional[Path] = None,
) -> Dict[str, Any]:
    issuer_dir = issuer_dir.expanduser().resolve(strict=False)
    customer_id = customer_id.strip()
    customer_name = customer_name.strip()
    if not customer_id or not customer_name:
        raise ValueError("客户编号和客户名称不能为空")

    key_path = issuer_dir / ISSUER_PRIVATE_KEY_NAME
    if not key_path.is_file():
        raise FileNotFoundError(f"未找到签发私钥: {key_path}")
    password = password or read_password(issuer_dir / ISSUER_PASSWORD_FILE_NAME, prompt=prompt_for_password)
    private_key = load_private_key(key_path, password)
    if data_root is not None:
        data_root = data_root.expanduser().resolve(strict=False)
        fingerprint = get_machine_identity(data_root)["fingerprint"]
        if target_fingerprint is not None and target_fingerprint != fingerprint:
            raise ValueError("机器码与所选数据目录不匹配。")
    elif target_fingerprint and re.fullmatch(r"[0-9a-f]{64}", target_fingerprint) and output_path is not None:
        fingerprint = target_fingerprint
    else:
        raise ValueError("导出 License 需要目标机器的完整指纹和保存位置。")
    machine_code = format_machine_code(fingerprint)
    ledger_path = issuer_dir / ISSUER_LEDGER_NAME
    installation_no = reserve_installation_number(
        ledger_path,
        customer_id,
        customer_name,
        fingerprint,
        machine_code,
        installation_limit,
    )
    issued_at = format_utc(utc_now())
    parsed_expiration = parse_expiration(expires_at)
    payload: Dict[str, Any] = {
        "license_id": f"LIC-{utc_now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:12].upper()}",
        "customer_id": customer_id,
        "customer_name": customer_name,
        "product": LICENSE_PRODUCT_CODE,
        "machine_fingerprint": fingerprint,
        "machine_code": machine_code,
        "installation_no": installation_no,
        "installation_limit": int(installation_limit),
        "issued_at": issued_at,
        "not_before": issued_at,
        "expires_at": parsed_expiration,
        "features": features or ["core", "business_sync", "hardware_test"],
    }
    envelope = {
        "schema_version": LICENSE_SCHEMA_VERSION,
        "signature_algorithm": "Ed25519",
        "payload": payload,
    }
    document = {
        **envelope,
        "signature": encode_signature(private_key.sign(canonical_json(envelope))),
    }
    license_path = output_path.resolve() if output_path is not None else get_license_dir(data_root) / LICENSE_FILE_NAME
    temporary = license_path.with_name(f".{license_path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        save_issue(ledger_path, payload, license_path)
        os.replace(temporary, license_path)
    finally:
        if temporary.exists():
            temporary.unlink()
    return {"license_path": str(license_path), "payload": payload}


def launch_gui() -> None:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    root = tk.Tk()
    root.title("PCIDS 离线授权签发工具")
    root.geometry("720x560")
    root.minsize(680, 520)

    default_dir = application_dir()
    issuer_dir = default_dir if getattr(sys, "frozen", False) else default_dir / "local"
    variables = {
        "issuer_dir": tk.StringVar(value=str(issuer_dir)),
        "data_root": tk.StringVar(),
        "customer_id": tk.StringVar(),
        "customer_name": tk.StringVar(),
        "limit": tk.StringVar(value="1"),
        "expires": tk.StringVar(),
        "machine_code": tk.StringVar(),
    }

    frame = ttk.Frame(root, padding=24)
    frame.pack(fill="both", expand=True)
    frame.columnconfigure(1, weight=1)

    ttk.Label(frame, text="PCIDS 离线授权", font=("Microsoft YaHei UI", 18, "bold")).grid(
        row=0, column=0, columnspan=3, sticky="w", pady=(0, 8)
    )
    ttk.Label(frame, text="从 PCIDS 授权页复制机器码，也可以读取所选数据目录的机器码。", foreground="#667085").grid(
        row=1, column=0, columnspan=3, sticky="w", pady=(0, 20)
    )

    def directory_row(row: int, label: str, key: str):
        ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=8)
        entry = ttk.Entry(frame, textvariable=variables[key])
        entry.grid(row=row, column=1, sticky="ew", pady=8)
        browse = ttk.Button(
            frame,
            text="选择",
            command=lambda: variables[key].set(filedialog.askdirectory(initialdir=variables[key].get()) or variables[key].get()),
        )
        browse.grid(row=row, column=2, padx=(10, 0), pady=8)
        return entry, browse

    directory_row(2, "签发资料目录", "issuer_dir")
    data_entry, data_browse = directory_row(3, "软件 data 目录", "data_root")

    field_rows = (
        (4, "客户编号", "customer_id"),
        (5, "客户名称", "customer_name"),
        (6, "授权机器总数", "limit"),
        (7, "授权截止日期", "expires"),
    )
    for row, label, key in field_rows:
        ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=8)
        ttk.Entry(frame, textvariable=variables[key]).grid(row=row, column=1, columnspan=2, sticky="ew", pady=8)
    ttk.Label(frame, text="留空表示长期有效；填写格式 YYYY-MM-DD", foreground="#667085").grid(
        row=8, column=1, columnspan=2, sticky="w"
    )

    ttk.Label(frame, text="目标机器码").grid(row=9, column=0, sticky="w", padx=(0, 12), pady=(20, 8))
    machine_entry = ttk.Entry(frame, textvariable=variables["machine_code"])
    machine_entry.grid(row=9, column=1, sticky="ew", pady=(20, 8))

    result_text = tk.Text(frame, height=6, wrap="word", state="disabled", background="#f7f8fa")
    result_text.grid(row=10, column=0, columnspan=3, sticky="nsew", pady=(16, 16))
    frame.rowconfigure(10, weight=1)

    def set_result(value: str) -> None:
        result_text.configure(state="normal")
        result_text.delete("1.0", "end")
        result_text.insert("1.0", value)
        result_text.configure(state="disabled")

    executor = ThreadPoolExecutor(max_workers=1)

    def run_task(operation, on_success, pending, error_title, **kwargs) -> None:
        controls = (data_entry, data_browse, machine_entry, read_button, generate_button)
        for control in controls:
            control.state(["disabled"])
        set_result(pending)
        future = executor.submit(operation, **kwargs)

        def check_result() -> None:
            if not future.done():
                root.after(50, check_result)
                return
            for control in (data_entry, data_browse, machine_entry, read_button):
                control.state(["!disabled"])
            if variables["machine_code"].get().strip():
                generate_button.state(["!disabled"])
            try:
                on_success(future.result())
            except Exception as exc:
                set_result(str(exc))
                messagebox.showerror(error_title, str(exc), parent=root)

        root.after(50, check_result)

    def show_machine_code(identity) -> None:
        variables["machine_code"].set(identity["machine_code"])
        set_result("")

    def refresh_machine_code() -> None:
        data_path = variables["data_root"].get().strip()
        if not data_path:
            set_result("请先选择软件 data 目录。")
            return
        variables["machine_code"].set("")
        run_task(
            get_machine_identity, show_machine_code, "正在读取机器码…", "读取失败",
            data_root=Path(data_path),
        )

    def read_default_target():
        data_root = default_license_data_root()
        return data_root, get_machine_identity(data_root)

    def show_default_target(target) -> None:
        data_root, identity = target
        variables["data_root"].set(str(data_root))
        show_machine_code(identity)

    def clear_machine_code(*_args) -> None:
        variables["machine_code"].set("")
        generate_button.state(["disabled"])
        set_result("数据目录已更改。请点击「读取」并核对机器码。")

    def show_license_result(result, installed: bool) -> None:
        payload = result["payload"]
        set_result(
            f"License 已生成并写入：\n{result['license_path']}\n\n"
            f"授权编号：{payload['license_id']}\n"
            f"机器序号：{payload['installation_no']} / {payload['installation_limit']}"
        )
        feedback = "License 已写入目标数据目录" if installed else "请在目标电脑的 PCIDS 授权页面导入生成的 License"
        messagebox.showinfo("签发成功", feedback, parent=root)

    def generate() -> None:
        try:
            installation_limit = int(variables["limit"].get())
        except ValueError:
            messagebox.showerror("签发失败", "授权机器总数必须是整数", parent=root)
            return
        issue_args = {
            "issuer_dir": Path(variables["issuer_dir"].get()),
            "customer_id": variables["customer_id"].get(),
            "customer_name": variables["customer_name"].get(),
            "installation_limit": installation_limit,
            "expires_at": variables["expires"].get(),
            "prompt_for_password": False,
        }
        selected = variables["data_root"].get().strip()

        def sign_target(target) -> None:
            fingerprint, data_root = target
            output = None
            if data_root is None:
                output = filedialog.asksaveasfilename(
                    parent=root, title="保存供目标电脑导入的 License", defaultextension=".lic",
                    initialfile=f"{format_machine_code(fingerprint)}.lic", filetypes=[("License", "*.lic")],
                )
                if not output:
                    set_result("已取消保存。")
                    return
            else:
                variables["data_root"].set(str(data_root))
                variables["machine_code"].set(format_machine_code(fingerprint))

            run_task(
                issue_license, lambda result: show_license_result(result, data_root is not None),
                "正在生成 License…", "签发失败", data_root=data_root,
                target_fingerprint=fingerprint, output_path=Path(output) if output else None, **issue_args,
            )

        run_task(
            resolve_signing_target, sign_target, "正在核对目标机器码…", "签发失败",
            machine_code=variables["machine_code"].get(), selected_root=Path(selected) if selected else None,
        )

    read_button = ttk.Button(frame, text="读取", command=refresh_machine_code)
    read_button.grid(row=9, column=2, padx=(10, 0), pady=(20, 8))
    generate_button = ttk.Button(frame, text="生成 License", command=generate, state="disabled")
    generate_button.grid(row=11, column=1, columnspan=2, sticky="e", pady=(0, 4))
    variables["data_root"].trace_add("write", clear_machine_code)
    variables["machine_code"].trace_add("write", lambda *_: generate_button.state(
        ["!disabled"] if variables["machine_code"].get().strip() else ["disabled"]
    ))
    root.after(0, lambda: run_task(read_default_target, show_default_target, "正在识别 PCIDS 数据目录…", "读取失败"))
    try:
        root.mainloop()
    finally:
        executor.shutdown(wait=False)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="PCIDS 离线机器授权签发工具")
    subparsers = parser.add_subparsers(dest="command")

    init_parser = subparsers.add_parser("init", help="初始化签发密钥与台账")
    init_parser.add_argument("--issuer-dir", type=Path, required=True)
    init_parser.add_argument("--public-key", type=Path, required=True)
    init_parser.add_argument("--force", action="store_true")

    issue_parser = subparsers.add_parser("issue", help="为本机签发 License")
    issue_parser.add_argument("--issuer-dir", type=Path, required=True)
    issue_parser.add_argument("--data-dir", type=Path, required=True)
    issue_parser.add_argument("--customer-id", required=True)
    issue_parser.add_argument("--customer-name", required=True)
    issue_parser.add_argument("--limit", type=int, required=True)
    issue_parser.add_argument("--expires", default="")

    machine_parser = subparsers.add_parser("machine-code", help="读取本机机器码")
    machine_parser.add_argument("--data-dir", type=Path, required=True)

    export_parser = subparsers.add_parser("export-windows-key", help="导出 Windows 原生工具加密私钥")
    export_parser.add_argument("--issuer-dir", type=Path, required=True)
    export_parser.add_argument("--output", type=Path)
    subparsers.add_parser("gui", help="打开图形界面")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        if args.command in (None, "gui"):
            launch_gui()
            return 0
        if args.command == "init":
            result = initialize_issuer(args.issuer_dir, args.public_key, force=args.force)
        elif args.command == "machine-code":
            result = get_machine_identity(args.data_dir)
        elif args.command == "export-windows-key":
            result = {"windows_private_key": str(export_windows_private_key(args.issuer_dir, args.output))}
        elif args.command == "issue":
            result = issue_license(
                issuer_dir=args.issuer_dir,
                data_root=args.data_dir,
                customer_id=args.customer_id,
                customer_name=args.customer_name,
                installation_limit=args.limit,
                expires_at=args.expires,
            )
        else:
            raise ValueError("未知命令")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
