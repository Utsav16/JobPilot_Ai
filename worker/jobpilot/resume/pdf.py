"""PDF through a headless Chromium browser (Edge or Chrome) if one is installed; otherwise skipped cleanly.

`msedge --headless=new --no-pdf-header-footer --print-to-pdf=<out> <file uri>`. A throwaway `--user-data-dir`
keeps the run separate from the owner's open browser (otherwise the command can hand off to the running browser
and exit without printing) and away from their profile; background networking is disabled, and the HTML's CSP
blocks any network load. `JOBPILOT_BROWSER` may point at a specific browser binary.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

log = logging.getLogger(__name__)

KNOWN_PATHS = (
    "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)
NAMES = ("msedge", "microsoft-edge", "microsoft-edge-stable", "google-chrome", "google-chrome-stable", "chromium",
         "chromium-browser", "chrome")
_run = subprocess.run          # patched in tests


def find_browser() -> str | None:
    """Path of a Chromium-based browser, or None."""
    env = os.environ.get("JOBPILOT_BROWSER")
    if env and Path(env).exists():
        return env
    for p in KNOWN_PATHS:
        if Path(p).exists():
            return p
    for name in NAMES:
        found = shutil.which(name)
        if found:
            return found
    return None


def pdf_command(browser: str, html_path: Path, pdf_path: Path, profile_dir: str) -> list[str]:
    return [browser, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", f"--print-to-pdf={pdf_path}",
            f"--user-data-dir={profile_dir}", "--no-first-run", "--no-default-browser-check", "--disable-extensions",
            "--disable-sync", "--disable-background-networking", "--disable-component-update",
            html_path.resolve().as_uri()]


def print_pdf(html_path: Path, pdf_path: Path, *, browser: str | None = None, timeout: float = 90.0) -> Path | None:
    """Print `html_path` to `pdf_path`; None when no browser is found or printing fails."""
    browser = browser or find_browser()
    if not browser:
        log.info("no Edge/Chrome found; skipping the PDF (the HTML resume is still written)")
        return None
    pdf_path = Path(pdf_path)
    pdf_path.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix="jobpilot-pdf-", ignore_cleanup_errors=True) as profile_dir:
        try:
            _run(pdf_command(browser, Path(html_path), pdf_path, profile_dir), capture_output=True, timeout=timeout,
                 check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            log.warning("PDF printing failed: %s", type(exc).__name__)
            return None
    if pdf_path.exists() and pdf_path.stat().st_size > 0:
        return pdf_path
    log.warning("the browser did not write a PDF")
    return None


def pdf_pages(path: str | Path | None) -> int | None:
    """Page count of a PDF printed by Chromium (its page tree is uncompressed); None when it cannot be read."""
    if not path or not Path(path).is_file():
        return None
    data = Path(path).read_bytes()
    if not data.startswith(b"%PDF-"):
        return None
    counts = [int(c) for c in re.findall(rb"/Type\s*/Pages\b[^>]*?/Count\s+(\d+)", data, re.S)]
    counts += [int(c) for c in re.findall(rb"/Count\s+(\d+)[^>]*?/Type\s*/Pages\b", data, re.S)]
    if counts:
        return max(counts)
    pages = len(re.findall(rb"/Type\s*/Page(?![s\w])", data))
    return pages or None
