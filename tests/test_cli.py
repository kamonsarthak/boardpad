"""`boardpad start` shows a QR with a short expiring code under it."""

import os
import re
import subprocess
import sys
import threading
import time

from conftest import free_port


def run_cli(home, args, wait_for, timeout=25):
    env = dict(os.environ, BOARDPAD_HOME=str(home), NO_COLOR="1", PYTHONIOENCODING="utf-8")
    proc = subprocess.Popen([sys.executable, "-m", "boardpad", *args], env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
    out = []

    def reader():
        for line in proc.stdout:
            out.append(line)

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    end = time.time() + timeout
    while time.time() < end and not any(wait_for in line for line in out):
        time.sleep(0.1)
    proc.kill()
    proc.wait(5)
    t.join(2)
    return "".join(out)


def test_start_shows_qr_and_short_code_under_it(tmp_path):
    from boardpad.config import DeviceStore

    DeviceStore(tmp_path).add("phone", b"\x01" * 32, "iPhone")
    port = free_port()
    out = run_cli(tmp_path, ["start", "--dry-run", "--bind", "127.0.0.1", "--port", str(port)], "Ready.")
    lines = out.splitlines()
    qr_rows = [i for i, l in enumerate(lines) if re.fullmatch(r"\s+[█▀▄ ]{20,}", l)]
    code_line = next(i for i, l in enumerate(lines) if "Code:" in l)
    assert qr_rows and code_line == qr_rows[-1] + 1, out  # directly under the QR
    m = re.search(r"Code: ([2-9A-HJ-NP-Z]{4}-[2-9A-HJ-NP-Z]{4})", lines[code_line])
    assert m and "expires" in lines[code_line] and "5 wrong tries" in lines[code_line], lines[code_line]
    assert "Enter code" in out

    out = run_cli(tmp_path, ["start", "--no-code", "--dry-run", "--bind", "127.0.0.1", "--port", str(port)], "Ready.")
    assert "Code:" not in out and "Ready." in out
