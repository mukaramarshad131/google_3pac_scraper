"""Stop only this project's stale Flask servers on the configured port."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent


def _pids_listening_on(port: int) -> set[int]:
    try:
        output = subprocess.check_output(
            ["netstat", "-ano"],
            text=True,
            errors="replace",
        )
    except (OSError, subprocess.CalledProcessError):
        return set()

    pids: set[int] = set()
    needle = f":{port}"
    for line in output.splitlines():
        if needle not in line or "LISTENING" not in line.upper():
            continue
        parts = line.split()
        if not parts:
            continue
        try:
            pids.add(int(parts[-1]))
        except ValueError:
            continue
    return pids


def _command_line(pid: int) -> str:
    try:
        output = subprocess.check_output(
            [
                "wmic",
                "process",
                "where",
                f"ProcessId={pid}",
                "get",
                "CommandLine",
                "/format:list",
            ],
            text=True,
            errors="replace",
        )
    except (OSError, subprocess.CalledProcessError):
        return ""
    return output


def _is_project_server(pid: int) -> bool:
    cmd = _command_line(pid).lower()
    if "app.py" not in cmd:
        return False
    project = str(PROJECT_DIR).lower().replace("/", "\\")
    normalized = cmd.replace("/", "\\")
    return project in normalized


def main() -> int:
    port = int(os.getenv("PORT", "5000"))
    killed = 0
    for pid in sorted(_pids_listening_on(port)):
        if not _is_project_server(pid):
            continue
        subprocess.run(
            ["taskkill", "/F", "/PID", str(pid)],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        print(f"Stopped stale server PID {pid} on port {port}")
        killed += 1
    if killed == 0:
        print(f"No stale project servers on port {port}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
