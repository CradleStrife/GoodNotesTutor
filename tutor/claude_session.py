"""通过 Claude Code CLI（你的订阅）和 Claude 对话，并负责「什么时候开新会话」。

省 token 的做法：
- 每个会话是一个常驻的 `claude -p --input-format stream-json` 进程，多轮对话复用同一进程，
  历史由 Claude Code 自动做 prompt caching（重复部分按缓存读取计）。
- 用 --system-prompt 替换掉 Claude Code 默认的编程助手提示词，并用 --tools "" 关掉所有工具，
  每轮少发上万 token 的工具定义。
- 一份课件 = 一个会话；上下文超过阈值或轮数到上限就开新会话，把「已讲要点」带过去，
  而不是让一个对话无限变长（每页都带图，越往后每轮越贵）。
- 所有会话都在同一个工作区目录下运行，所以都归在 Claude Code 的同一个 project 里，
  会话 id 记录在 workspace/sessions.json，重启后可以 --resume 接着用。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import AsyncIterator, Callable

_SUPPORTED_FLAGS: set[str] | None = None


def resolve_bin(name: str) -> str | None:
    """找到 claude 可执行文件：先查 PATH，再查原生安装器的默认位置（新装后旧终端的 PATH 还没刷新）。"""
    found = shutil.which(name)
    if found:
        return found
    for cand in (Path.home() / ".local/bin/claude", Path("/opt/homebrew/bin/claude"), Path("/usr/local/bin/claude")):
        if cand.exists():
            return str(cand)
    return None


def detect_flags(bin_: str) -> set[str]:
    """看看本机 claude 版本支持哪些参数，不支持的就不传，避免老版本直接报错退出。"""
    global _SUPPORTED_FLAGS
    if _SUPPORTED_FLAGS is None:
        try:
            out = subprocess.run([bin_, "--help"], capture_output=True, text=True, timeout=20).stdout
        except Exception:  # noqa: BLE001
            out = ""
        _SUPPORTED_FLAGS = set(re.findall(r"--[a-z][a-z\-]+", out))
    return _SUPPORTED_FLAGS


class StrayTagFilter:
    """流式过滤模型偶尔混进正文的内部标签（如 </thinking_mode>），避免被显示和朗读。"""

    PAT = re.compile(r"</?[A-Za-z_]*(?:thinking|reasoning)[A-Za-z_]*>")

    def __init__(self) -> None:
        self.buf = ""
        self.started = False

    def feed(self, text: str) -> str:
        self.buf += text
        out = ""
        while self.buf:
            i = self.buf.find("<")
            if i == -1:
                out += self.buf
                self.buf = ""
                break
            out += self.buf[:i]
            self.buf = self.buf[i:]
            j = self.buf.find(">")
            if j == -1:
                if len(self.buf) > 40:      # 不像标签，放行这个 "<"
                    out += self.buf[0]
                    self.buf = self.buf[1:]
                    continue
                break                       # 等更多文字
            if self.PAT.fullmatch(self.buf[:j + 1]):
                self.buf = self.buf[j + 1:]  # 丢掉标签
            else:
                out += self.buf[0]
                self.buf = self.buf[1:]
        if not self.started:
            out = out.lstrip()
            self.started = bool(out)
        return out

    def flush(self) -> str:
        rest, self.buf = self.buf, ""
        return rest if self.started else rest.lstrip()


class SessionReset(Exception):
    """--resume 的旧会话无法继续，需要用新会话重来。"""


class ClaudeProcess:
    def __init__(self, cfg: dict, cwd: Path, system_prompt: str, log: Callable[[str], None],
                 resume_id: str | None = None, fork: bool = False):
        self.cfg = cfg
        self.cwd = cwd
        self.system_prompt = system_prompt
        self.log = log
        self.resume_id = resume_id
        self.fork = fork  # 侧边提问：从主会话分叉出一个新会话，不影响主线
        self.session_id: str | None = None if fork else resume_id
        self.proc: asyncio.subprocess.Process | None = None
        self._turn_q: asyncio.Queue | None = None
        self._lock = asyncio.Lock()
        self.turns_here = 0

    def _cmd(self) -> list[str]:
        bin_ = resolve_bin(self.cfg["bin"]) or self.cfg["bin"]
        flags = detect_flags(bin_)

        def ok(flag: str) -> bool:
            return not flags or flag in flags

        cmd = [bin_, "-p", "--verbose", "--input-format", "stream-json",
               "--output-format", "stream-json"]
        if ok("--include-partial-messages"):
            cmd.append("--include-partial-messages")
        cmd += ["--model", self.cfg["model"]]
        if self.cfg.get("effort") and ok("--effort"):
            cmd += ["--effort", self.cfg["effort"]]
        if ok("--system-prompt"):
            cmd += ["--system-prompt", self.system_prompt]
        if ok("--tools"):
            cmd += ["--tools", ""]
        if ok("--strict-mcp-config"):
            cmd.append("--strict-mcp-config")
        if self.resume_id:
            cmd += ["--resume", self.resume_id]
            if self.fork and ok("--fork-session"):
                cmd.append("--fork-session")
        cmd += list(self.cfg.get("extra_args", []))
        return cmd

    async def start(self) -> None:
        env = os.environ.copy()
        if self.cfg.get("effort"):
            env["CLAUDE_CODE_EFFORT_LEVEL"] = self.cfg["effort"]
        if self.cfg.get("use_subscription", True):
            env.pop("ANTHROPIC_API_KEY", None)  # 有这个变量时 Claude Code 会改走 API 计费
        self.cwd.mkdir(parents=True, exist_ok=True)
        self.proc = await asyncio.create_subprocess_exec(
            *self._cmd(), cwd=str(self.cwd), env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=64 * 1024 * 1024)
        asyncio.create_task(self._reader())
        asyncio.create_task(self._stderr())
        how = ("分叉自 " if self.fork else "resume ") + self.resume_id[:8] if self.resume_id else "新会话"
        self.log(f"claude 会话启动（{how}）")

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def _stderr(self) -> None:
        assert self.proc and self.proc.stderr
        async for line in self.proc.stderr:
            self.log("claude: " + line.decode(errors="replace").rstrip())

    async def _reader(self) -> None:
        assert self.proc and self.proc.stdout
        async for raw in self.proc.stdout:
            try:
                ev = json.loads(raw)
            except json.JSONDecodeError:
                continue
            t = ev.get("type")
            if ev.get("session_id"):
                self.session_id = ev["session_id"]
            q = self._turn_q
            if q is None:
                continue
            if t == "stream_event":
                e = ev.get("event", {})
                et = e.get("type")
                if et == "content_block_delta":
                    d = e.get("delta", {})
                    if d.get("type") == "text_delta":
                        q.put_nowait(("text", d.get("text", "")))
                    elif d.get("type") == "thinking_delta":
                        q.put_nowait(("thinking", ""))
                elif et == "content_block_start" and e.get("content_block", {}).get("type") == "thinking":
                    q.put_nowait(("thinking", ""))
            elif t == "assistant":
                blocks = ev.get("message", {}).get("content", [])
                text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
                if text:
                    q.put_nowait(("assistant_full", text))
            elif t == "result":
                q.put_nowait(("result", ev))
        rc = await self.proc.wait()
        if self._turn_q is not None:
            self._turn_q.put_nowait(("error", f"claude 进程退出（code {rc}）"))

    async def ask(self, content: list[dict]) -> AsyncIterator[tuple[str, object]]:
        async with self._lock:
            if not self.alive:
                raise RuntimeError("claude 进程未运行")
            q: asyncio.Queue = asyncio.Queue()
            self._turn_q = q
            msg = {"type": "user", "message": {"role": "user", "content": content}}
            assert self.proc and self.proc.stdin
            self.proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode())
            await self.proc.stdin.drain()
            got_delta = False
            tags = StrayTagFilter()
            try:
                while True:
                    kind, val = await q.get()
                    if kind == "text":
                        got_delta = True
                        clean = tags.feed(val)  # type: ignore[arg-type]
                        if clean:
                            yield "text", clean
                    elif kind == "thinking":
                        yield "thinking", ""
                    elif kind == "assistant_full":
                        if not got_delta:
                            clean = tags.feed(val) + tags.flush()  # type: ignore[operator]
                            if clean:
                                yield "text", clean
                    elif kind == "result":
                        rest = tags.flush()
                        if rest:
                            yield "text", rest
                        self.turns_here += 1
                        if val.get("is_error"):
                            err = str(val.get("result") or val.get("subtype"))
                            if self.resume_id and self.turns_here == 1:
                                raise SessionReset(err)
                            raise RuntimeError(err)
                        yield "result", val
                        return
                    elif kind == "error":
                        if self.resume_id and self.turns_here == 0:
                            raise SessionReset(str(val))
                        raise RuntimeError(str(val))
            finally:
                self._turn_q = None

    async def close(self) -> None:
        if self.alive and self.proc and self.proc.stdin:
            self.proc.stdin.close()
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
            except asyncio.TimeoutError:
                self.proc.kill()


class SessionManager:
    def __init__(self, cfg: dict, workspace: Path, system_prompt: str, log: Callable[[str], None]):
        self.cfg = cfg
        self.workspace = workspace
        self.system_prompt = system_prompt
        self.log = log
        self.state_path = workspace / "sessions.json"
        self.notes_dir = workspace / "notes"
        self.cwd = workspace / "claude"   # Claude Code 的工作区：所有会话都在这里
        try:
            self.state: dict = json.loads(self.state_path.read_text())
        except (OSError, json.JSONDecodeError):
            self.state = {}
        self.current: ClaudeProcess | None = None
        self.current_key: str | None = None

    # ---- 状态 ----
    def _save(self) -> None:
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(self.state, ensure_ascii=False, indent=1))

    def meta(self, key: str) -> dict:
        return self.state.setdefault(key, {})

    def _needs_rotation(self, m: dict) -> bool:
        return (m.get("turns", 0) >= self.cfg["max_turns_per_session"]
                or m.get("ctx_tokens", 0) >= self.cfg["max_context_tokens"])

    def _fresh_meta(self, key: str, title: str) -> dict:
        old = self.state.get(key, {})
        m = {"title": title, "session_id": None, "turns": 0, "ctx_tokens": 0,
             "sent_pages": [], "last_page": None, "last_hash": None,
             "generation": old.get("generation", 0) + 1, "created": time.time()}
        self.state[key] = m
        self._save()
        return m

    async def get(self, key: str, title: str, force_new: bool = False) -> tuple[ClaudeProcess, dict, bool]:
        """返回 (进程, 会话元数据, 是否新会话)。"""
        m = self.state.get(key)
        same = self.current_key == key and self.current and self.current.alive
        if same and m and not force_new and not self._needs_rotation(m):
            return self.current, m, m.get("turns", 0) == 0  # type: ignore[return-value]

        if self.current:
            await self.current.close()
            self.current = None

        resume = None
        if m and not force_new and not self._needs_rotation(m) and m.get("session_id"):
            resume = m["session_id"]
            is_new = False
        else:
            if m and self._needs_rotation(m):
                self.log(f"「{title}」上下文已到阈值，开新会话并带上要点摘要")
            m = self._fresh_meta(key, title)
            is_new = True
        proc = ClaudeProcess(self.cfg, self.cwd, self.system_prompt, self.log, resume_id=resume)
        await proc.start()
        self.current, self.current_key = proc, key
        return proc, m, is_new

    async def reset(self, key: str, title: str) -> tuple[ClaudeProcess, dict, bool]:
        return await self.get(key, title, force_new=True)

    def record(self, key: str, result: dict, proc: ClaudeProcess) -> dict:
        m = self.meta(key)
        u = result.get("usage") or {}
        m["ctx_tokens"] = int(u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0)
                              + u.get("cache_creation_input_tokens", 0) + u.get("output_tokens", 0))
        m["turns"] = m.get("turns", 0) + 1
        m["session_id"] = proc.session_id or result.get("session_id") or m.get("session_id")
        self._save()
        return m

    # ---- 要点摘要（跨会话的"记忆"）----
    def _notes_path(self, key: str) -> Path:
        return self.notes_dir / f"{re.sub(r'[^0-9A-Za-z_-]', '_', key)}.jsonl"

    def add_note(self, key: str, page: int | None, summary: str) -> None:
        self.notes_dir.mkdir(parents=True, exist_ok=True)
        with self._notes_path(key).open("a") as f:
            f.write(json.dumps({"page": page, "note": summary, "t": time.time()}, ensure_ascii=False) + "\n")

    def notes_text(self, key: str, limit: int = 40) -> str:
        p = self._notes_path(key)
        if not p.exists():
            return ""
        latest: dict = {}
        for line in p.read_text().splitlines():
            try:
                n = json.loads(line)
            except json.JSONDecodeError:
                continue
            latest[n.get("page")] = n["note"]  # 同一页只保留最新一条
        items = sorted(latest.items(), key=lambda kv: (kv[0] is None, kv[0] or 0))[-limit:]
        return "\n".join(f"- 第{p + 1}页：{s}" if p is not None else f"- {s}" for p, s in items)

    async def close(self) -> None:
        if self.current:
            await self.current.close()
