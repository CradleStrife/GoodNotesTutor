"""驱动 mac-capture/ipadcap：通过 USB 抓 iPad 屏幕 + OCR。"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Callable


class Capture:
    def __init__(self, binary: Path, tmpdir: Path, log: Callable[[str], None]):
        self.binary = binary
        self.tmpdir = tmpdir
        self.log = log
        self.proc: asyncio.subprocess.Process | None = None
        self.lock = asyncio.Lock()

    async def _ensure(self) -> None:
        if self.proc and self.proc.returncode is None:
            return
        if not self.binary.exists():
            raise FileNotFoundError(f"找不到 {self.binary}，请先运行 ./setup.sh 编译")
        self.proc = await asyncio.create_subprocess_exec(
            str(self.binary),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=16 * 1024 * 1024,
        )
        asyncio.create_task(self._drain_stderr(self.proc))

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr
        async for line in proc.stderr:
            self.log(line.decode(errors="replace").rstrip())

    async def start(self) -> None:
        async with self.lock:
            await self._ensure()

    async def cmd(self, line: str, timeout: float = 25) -> dict:
        async with self.lock:
            try:
                await self._ensure()
                assert self.proc and self.proc.stdin and self.proc.stdout
                self.proc.stdin.write((line + "\n").encode())
                await self.proc.stdin.drain()
                raw = await asyncio.wait_for(self.proc.stdout.readline(), timeout)
            except asyncio.TimeoutError:
                self._kill()
                return {"ok": False, "error": "timeout"}
            except FileNotFoundError as e:
                return {"ok": False, "error": str(e)}
            if not raw:
                self._kill()
                return {"ok": False, "error": "ipadcap_exited"}
            return json.loads(raw)

    def _kill(self) -> None:
        if self.proc and self.proc.returncode is None:
            self.proc.kill()
        self.proc = None

    async def status(self) -> dict:
        return await self.cmd("status", timeout=5)

    async def snap(self, max_dim: int) -> dict:
        self.tmpdir.mkdir(parents=True, exist_ok=True)
        path = self.tmpdir / f"snap-{time.time_ns()}.jpg"
        res = await self.cmd(f"snap {int(max_dim)} {path}")
        self._cleanup()
        return res

    async def ocr(self, path: Path) -> dict:
        return await self.cmd(f"ocr {path}")

    def _cleanup(self, keep: int = 20) -> None:
        snaps = sorted(self.tmpdir.glob("snap-*.jpg"))
        for p in snaps[:-keep]:
            p.unlink(missing_ok=True)

    async def close(self) -> None:
        if self.proc and self.proc.returncode is None and self.proc.stdin:
            try:
                self.proc.stdin.write(b"quit\n")
                await asyncio.wait_for(self.proc.wait(), 2)
            except Exception:  # noqa: BLE001
                self._kill()
