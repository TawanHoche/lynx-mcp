"""Rendu hors ligne d'un projet enregistré, par la ligne de commande de LYNX (`LYNX.exe --export`)."""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from lynx_mcp.errors import LynxError

FORMATS = (".wav", ".flac", ".ogg", ".mp3")
RENDER_TIMEOUT = 900


def export_audio(project_path: str, output_path: str) -> dict[str, Any]:
    project, output = Path(project_path), Path(output_path)
    if not project.is_absolute() or not output.is_absolute():
        raise LynxError("Give absolute paths.", "invalid")
    if project.suffix.lower() != ".lynx" or not project.is_file():
        raise LynxError(f".lynx project not found: {project}", "invalid")
    if output.suffix.lower() not in FORMATS:
        raise LynxError(f"Unsupported format; choose one of {', '.join(FORMATS)}.", "invalid")
    # LYNX écrit aussi un compte rendu « <sortie>.txt » à côté du fichier audio.
    report = output.with_name(output.name + ".txt")
    for path in (output, report):
        if path.exists():
            raise LynxError(f"The file already exists, nothing was overwritten: {path}", "invalid")
    if not output.parent.is_dir():
        raise LynxError(f"Destination folder not found: {output.parent}", "invalid")
    executable = shutil.which("LYNX")
    if executable is None:
        raise LynxError("LYNX command not found in PATH.", "not_running")

    started = time.monotonic()
    try:
        process = subprocess.run(
            [executable, "--export", str(project), str(output)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=RENDER_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise LynxError(f"Render stopped after {RENDER_TIMEOUT} s.", "failed") from None
    if process.returncode != 0 or not output.is_file() or output.stat().st_size == 0:
        raise LynxError(f"LYNX did not produce the file (exit code {process.returncode}).", "failed")
    return {
        "output": str(output),
        "report": str(report) if report.is_file() else None,
        "bytes": output.stat().st_size,
        "seconds": round(time.monotonic() - started, 1),
    }
