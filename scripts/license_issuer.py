#!/usr/bin/env python3
"""Run the issuer from its former command-line path."""

from pathlib import Path
from runpy import run_path


if __name__ == "__main__":
    run_path(str(Path(__file__).resolve().parents[1] / "license_tool" / "license_issuer.py"), run_name="__main__")
