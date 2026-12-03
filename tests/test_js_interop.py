"""The browser protocol code (proto.js + tweetnacl) against the Python server, via Node."""

import asyncio
import json
import shutil
from pathlib import Path

import pytest

from conftest import Harness

NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_js_client_pairs_reconnects_and_sends(tmp_path, run):
    async def go():
        async with Harness(tmp_path) as h:
            proc = await asyncio.create_subprocess_exec(
                NODE, str(Path(__file__).with_name("node_client.cjs")), f"ws://127.0.0.1:{h.port}/ws", "ABCDEFGH",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            out, err = await asyncio.wait_for(proc.communicate(), 20)
            assert proc.returncode == 0, err.decode()
            res = json.loads(out.decode().strip().splitlines()[-1])
            assert res["pair"] == ["paired", "ok", "p"]
            assert res["conn"] == ["ok", "p"] and res["connName"] == "phone"
            assert res["pinning"] == "server-key-mismatch"
            assert h.backend.events == [
                ("move", 10, -4), ("text", "é"),
                ("key", "alt", True), ("key", "tab", True), ("key", "tab", False), ("key", "alt", False),
                ("click", "right", 1),
            ]
    run(go())
