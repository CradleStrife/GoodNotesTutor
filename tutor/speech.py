"""流式朗读：Claude 边输出 → 按句切分 → 预先合成语音 → 在 Mac 上逐句播放。

每句开始播放时回调 on_sentence（用来把这句推到 iPad 字幕条和聊天框高亮），
所以字幕和声音按句同步。暂停/继续用 SIGSTOP/SIGCONT 作用在播放进程上。
"""

from __future__ import annotations

import asyncio
import re
import signal
import uuid
from pathlib import Path
from typing import Callable

SUMMARY_MARK = "⟦要点⟧"

_HARD_END = set("。！？；!?;\n")


class SentenceSplitter:
    def __init__(self, soft_limit: int = 70):
        self.buf = ""
        self.soft_limit = soft_limit

    def feed(self, text: str) -> list[str]:
        self.buf += text
        out: list[str] = []
        i = 0
        start = 0
        while i < len(self.buf):
            ch = self.buf[i]
            cut = False
            if ch in _HARD_END:
                cut = True
            elif ch == "." and i + 1 < len(self.buf) and self.buf[i + 1] in " \n" \
                    and i > 0 and not self.buf[i - 1].isdigit():
                cut = True
            elif i - start >= self.soft_limit and ch in "，,、：:":
                cut = True
            if cut:
                s = self.buf[start:i + 1].strip()
                if s:
                    out.append(s)
                start = i + 1
            i += 1
        self.buf = self.buf[start:]
        return out

    def flush(self) -> list[str]:
        s = self.buf.strip()
        self.buf = ""
        return [s] if s else []


def clean_for_tts(s: str) -> str:
    s = re.sub(r"```.*?```", " ", s, flags=re.S)
    s = re.sub(r"`([^`]*)`", r"\1", s)
    s = re.sub(r"\*\*|__|\*|#+\s*|^\s*[-•]\s+|^\s*\d+\.\s+", "", s, flags=re.M)
    s = re.sub(r"\$+([^$]*)\$+", r"\1", s)
    s = s.replace("→", "到").replace("≈", "约等于").replace("≠", "不等于")
    return s.strip()


class Utterance:
    """一次讲解（一个回答）的朗读任务。播放过的每句及其音频记在 items 里，供「重播」使用。"""

    def __init__(self, speaker: "Speaker", preloaded: list[tuple[str, Path | None]] | None = None):
        self.sp = speaker
        self.splitter = SentenceSplitter()
        self.text_q: asyncio.Queue = asyncio.Queue()
        self.audio_q: asyncio.Queue = asyncio.Queue(maxsize=3)  # 预合成最多领先 3 句
        self.muted_rest = False
        self.stopped = False
        self.done = asyncio.Event()
        self.items: list[tuple[str, Path | None]] = []
        if preloaded is not None:
            self._tasks = [asyncio.create_task(self._replay(list(preloaded)))]
        else:
            self._tasks = [asyncio.create_task(self._producer()), asyncio.create_task(self._consumer())]

    def feed(self, text: str) -> None:
        if self.stopped:
            return
        for s in self.splitter.feed(text):
            self._push(s)

    def end(self) -> None:
        if self.stopped:
            return
        for s in self.splitter.flush():
            self._push(s)
        self.text_q.put_nowait(None)

    def _push(self, s: str) -> None:
        if self.muted_rest:
            return
        if SUMMARY_MARK in s:  # 末尾的要点行不朗读
            before = s.split(SUMMARY_MARK, 1)[0].strip()
            self.muted_rest = True
            if before:
                self.text_q.put_nowait(before)
            return
        self.text_q.put_nowait(s)

    async def _producer(self) -> None:
        while True:
            s = await self.text_q.get()
            if s is None:
                await self.audio_q.put(None)
                return
            spoken = clean_for_tts(s)
            if not spoken:
                continue
            await self.audio_q.put((s, asyncio.create_task(self.sp.synth(spoken))))

    async def _consumer(self) -> None:
        try:
            while True:
                item = await self.audio_q.get()
                if item is None:
                    return
                display, task = item
                path = await task
                self.items.append((display, path))
                await self.sp.play(display, path, keep=True)
        finally:
            self.done.set()

    async def _replay(self, items: list[tuple[str, Path | None]]) -> None:
        try:
            for display, path in items:
                if path is None or not path.exists():  # 缓存的音频没了就重新合成
                    spoken = clean_for_tts(display)
                    path = await self.sp.synth(spoken) if spoken else None
                self.items.append((display, path))
                await self.sp.play(display, path, keep=True)
        finally:
            self.done.set()

    def stop(self) -> None:
        self.stopped = True
        for t in self._tasks:
            t.cancel()
        while not self.audio_q.empty():
            item = self.audio_q.get_nowait()
            if item:
                item[1].cancel()
        self.sp.kill_player()
        self.done.set()

    async def wait(self) -> None:
        await self.done.wait()


class Speaker:
    def __init__(self, cfg: dict, tmpdir: Path, log: Callable[[str], None],
                 on_sentence: Callable[[str], None]):
        self.cfg = cfg
        self.tmpdir = tmpdir
        self.log = log
        self.on_sentence = on_sentence
        self.proc: asyncio.subprocess.Process | None = None
        self.paused = False
        self.current: Utterance | None = None
        self._edge_ok = cfg.get("engine", "edge") == "edge"

    def utterance(self) -> Utterance:
        self.stop()
        self.current = Utterance(self)
        return self.current

    def replay(self, items: list[tuple[str, Path | None]]) -> Utterance:
        """按原样重播一段已经合成过的讲解（不再调用 Claude）。"""
        self.stop()
        self.current = Utterance(self, preloaded=items)
        return self.current

    def speak_text(self, text: str) -> Utterance:
        u = self.utterance()
        u.feed(text)
        u.end()
        return u

    async def synth(self, text: str) -> Path | None:
        self.tmpdir.mkdir(parents=True, exist_ok=True)
        if self._edge_ok:
            try:
                import edge_tts
                path = self.tmpdir / f"tts-{uuid.uuid4().hex}.mp3"
                comm = edge_tts.Communicate(text, self.cfg["voice"], rate=self.cfg.get("rate", "+0%"))
                await asyncio.wait_for(comm.save(str(path)), 20)
                return path
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self.log(f"edge-tts 失败，改用 macOS say：{e!r}")
        path = self.tmpdir / f"tts-{uuid.uuid4().hex}.aiff"
        args = ["say", "-o", str(path)]
        if self.cfg.get("say_voice"):
            args += ["-v", self.cfg["say_voice"]]
        proc = await asyncio.create_subprocess_exec(*args, text)
        await proc.wait()
        return path if proc.returncode == 0 and path.exists() else None

    async def play(self, display: str, path: Path | None, keep: bool = False) -> None:
        self.on_sentence(display)
        if path is None:
            await asyncio.sleep(min(6.0, 0.18 * len(display)))  # 合成失败也让字幕停留一会儿
            return
        try:
            self.proc = await asyncio.create_subprocess_exec("afplay", str(path))
            if self.paused:
                self.proc.send_signal(signal.SIGSTOP)
            await self.proc.wait()
        finally:
            self.proc = None
            if not keep:
                path.unlink(missing_ok=True)

    # ---- 控制 ----
    def pause(self) -> None:
        self.paused = True
        if self.proc and self.proc.returncode is None:
            self.proc.send_signal(signal.SIGSTOP)

    def resume(self) -> None:
        self.paused = False
        if self.proc and self.proc.returncode is None:
            self.proc.send_signal(signal.SIGCONT)

    def kill_player(self) -> None:
        if self.proc and self.proc.returncode is None:
            try:
                self.proc.send_signal(signal.SIGCONT)
                self.proc.kill()
            except ProcessLookupError:
                pass
        self.paused = False

    def stop(self) -> None:
        if self.current:
            self.current.stop()
            self.current = None
        self.kill_player()
