"""Inventory and verify a staged delivery directory using SHA-256."""
import argparse
import hashlib
import json
import os
import stat
import zipfile
from pathlib import Path


def inventory(root):
    if not root.is_dir():
        raise ValueError("delivery root must be a directory")
    files = {}
    for directory, subdirs, names in os.walk(root, onerror=raise_walk_error):
        for name in sorted(subdirs + names):
            path = Path(directory) / name
            if path.is_symlink():
                raise ValueError(f"symbolic link in delivery: {path.relative_to(root)}")
            if name in subdirs:
                continue
            if not path.is_file():
                raise ValueError(f"unsupported file: {path.relative_to(root)}")
            with path.open("rb") as stream:
                files[path.relative_to(root).as_posix()] = fingerprint(stream)
    return files


def fingerprint(stream):
    digest = hashlib.sha256()
    size = 0
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(block)
        size += len(block)
    return {"size": size, "sha256": digest.hexdigest()}


def inventory_zip(path):
    files = {}
    seen = set()
    with zipfile.ZipFile(path) as archive:
        for entry in archive.infolist():
            name = entry.filename.removesuffix("/")
            if name in seen or "\\" in name or any(
                part in {"", ".", ".."} for part in name.split("/")
            ):
                raise ValueError(f"invalid or duplicate archive path: {name!r}")
            seen.add(name)
            mode = stat.S_IFMT(entry.external_attr >> 16)
            if entry.is_dir() and mode in (0, stat.S_IFDIR):
                continue
            if mode not in (0, stat.S_IFREG) or entry.is_dir():
                raise ValueError(f"unsupported archive entry: {name!r}")
            with archive.open(entry) as stream:
                files[name] = fingerprint(stream)
    return files


def raise_walk_error(error):
    raise error


def compare(expected, actual):
    return {
        "missing": sorted(expected.keys() - actual.keys()),
        "added": sorted(actual.keys() - expected.keys()),
        "changed": sorted(name for name in expected.keys() & actual.keys() if expected[name] != actual[name]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["create", "verify"])
    parser.add_argument("directory", type=Path)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    root = args.directory.resolve()
    if args.manifest.resolve().is_relative_to(root):
        parser.error("store the manifest outside the delivery directory")
    try:
        actual = inventory_zip(root) if root.is_file() else inventory(root)
        if args.action == "create":
            with args.manifest.open("x", encoding="utf-8") as stream:
                json.dump({"version": 1, "files": actual}, stream, sort_keys=True, indent=2)
                stream.write("\n")
            return
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or manifest.get("version") != 1 or not isinstance(manifest.get("files"), dict):
            raise ValueError("invalid delivery manifest")
        differences = compare(manifest["files"], actual)
        print(json.dumps(differences, ensure_ascii=False))
        if any(differences.values()):
            raise SystemExit(1)
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
