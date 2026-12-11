import argparse

from backend.utils.burner_automation import (
    PWLINK_SCRIPT_NAME,
    WINDOWS_BURNER_NAMES,
    build_system_script_content,
    bundled_burner_script_path,
    prepare_windows_burner_batch,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Refresh checked-in Windows burner scripts from their system definitions.")
    parser.add_argument("--check", action="store_true", help="Verify files without writing them.")
    args = parser.parse_args()
    stale = []
    for name, burner in WINDOWS_BURNER_NAMES.items():
        if name == PWLINK_SCRIPT_NAME:
            continue  # PWLINK2 already has a dedicated batch entry and helpers.
        path = bundled_burner_script_path(name)
        content = prepare_windows_burner_batch(name, build_system_script_content(name, burner))
        # Match cmd.exe's existing Chinese Windows path. Workflows that need ASCII
        # for nested commands are already normalized by prepare_windows_burner_batch.
        batch = content.replace("\n", "\r\n").encode("gb18030")
        if args.check:
            if not path.is_file() or path.read_bytes().splitlines() != batch.splitlines():
                stale.append(str(path.name))
        else:
            path.write_bytes(batch)
    if stale:
        parser.exit(1, "Refresh the following burner scripts with python -m tools.generate_burner_scripts:\n" + "\n".join(stale) + "\n")


if __name__ == "__main__":
    main()
