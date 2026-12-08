"""Print the protocol report with a local Chromium renderer."""
import os
from pathlib import Path
from shutil import which
import subprocess
from tempfile import TemporaryDirectory


class ReportPdfError(RuntimeError):
    pass


def _find_chromium():
    candidates = [os.environ.get("PCIDS_BROWSER_EXECUTABLE")]
    for variable in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        root = os.environ.get(variable)
        if root:
            candidates.extend((
                Path(root) / "Google/Chrome/Application/chrome.exe",
                Path(root) / "Microsoft/Edge/Application/msedge.exe",
            ))
    candidates.extend((
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "chromium", "chromium-browser", "google-chrome", "msedge",
    ))
    for candidate in candidates:
        if candidate:
            executable = which(str(candidate))
            if executable:
                return executable
    raise ReportPdfError("PDF 导出需要本机 Chromium、Chrome 或 Edge 浏览器")


def render_report_pdf(html: str) -> bytes:
    with TemporaryDirectory(prefix="pcids-report-") as directory:
        workspace = Path(directory)
        source = workspace / "report.html"
        output = workspace / "report.pdf"
        source.write_text(html, encoding="utf-8")
        env = os.environ.copy()
        electron = env.get("PCIDS_PDF_ELECTRON")
        if electron:
            env.pop("ELECTRON_RUN_AS_NODE", None)
            command = [electron, "--pcids-report-pdf", str(source), str(output)]
        else:
            command = [
                _find_chromium(), "--headless", "--no-first-run",
                "--no-pdf-header-footer", "--print-to-pdf-no-header",
                f"--user-data-dir={workspace / 'profile'}",
                f"--print-to-pdf={output}", source.as_uri(),
            ]
        try:
            subprocess.run(
                command, env=env, timeout=60, check=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            pdf = output.read_bytes()
        except (OSError, subprocess.SubprocessError) as error:
            raise ReportPdfError("PDF 渲染失败，请重试") from error
        if not pdf.startswith(b"%PDF-") or not pdf.rstrip().endswith(b"%%EOF"):
            raise ReportPdfError("PDF 渲染结果不完整，请重试")
        return pdf
