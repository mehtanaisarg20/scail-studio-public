"""Wait for the current companion to release its port and lock, then relaunch it."""
from __future__ import annotations

import msvcrt
import os
from pathlib import Path
import socket
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
PORT_FILE = ROOT / "companion-port.txt"
LOCK_FILE = ROOT / "companion.lock"
RUN_BAT = ROOT / "run.bat"


def companion_stopped(port: int) -> bool:
    probe = socket.socket()
    probe.settimeout(0.25)
    try:
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            return False
    finally:
        probe.close()
    try:
        with LOCK_FILE.open("a+b") as lock:
            lock.seek(0, os.SEEK_END)
            if lock.tell() == 0:
                lock.write(b"0")
                lock.flush()
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return False
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        return True
    except OSError:
        return False


def main() -> int:
    try:
        port = int(PORT_FILE.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        port = 8766
    if not RUN_BAT.is_file():
        return 2
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if companion_stopped(port):
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            subprocess.Popen(["cmd.exe", "/c", str(RUN_BAT)], cwd=str(ROOT),
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=flags, close_fds=True)
            return 0
        time.sleep(0.5)
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
