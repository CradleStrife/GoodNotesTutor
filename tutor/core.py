"""主流程：iPad 按钮 → USB 截屏 → 匹配 PDF 页 → Claude 讲解 → Mac 朗读 + iPad 字幕 + Mac 聊天框。"""

from __future__ import annotations

import asyncio
import base64
import re
import sys
import json
import time
from collections import OrderedDict, deque
from pathlib import Path

from PIL import Image

from . import prompts
from .capture import Capture
from .claude_session import ClaudeProcess, SessionManager, SessionReset
from .ipad_link import Bonjour, IPadLink, wireless_snap
from .pdf_index import PdfIndex, goodnotes_roots
from .speech import Speaker

IDLE_TEXT = "轻点小窗，再按 ▶︎ 讲解当前页"
LOOKING_TEXT = "正在看这一页…"

CAPTURE_ERRORS = {
    "no_ipad": "没抓到 iPad 画面：请确认 iPad 已用 USB 连接、已解锁并信任这台 Mac",
    "no_broadcast": ("没抓到 iPad 画面：USB 没连上；无线方式需要先在 iPad 上开启「讲解助手」屏幕广播"
                     "（App 里的 ⏺ 按钮，或控制中心长按「屏幕录制」选讲解助手）"),
    "no_frame": "iPad 已连接但还没收到画面，滑动一下屏幕再试",
    "timeout": "截屏超时，请重试",
    "ipadcap_exited": "截屏程序退出了（看看终端里的日志；首次运行需要允许「摄像头」权限）",
}


def thumb(path: Path) -> bytes:
    with Image.open(path) as im:
        return im.convert("L").resize((48, 36)).tobytes()


def thumb_diff(a: bytes | None, b: bytes | None) -> float:
    if not a or not b or len(a) != len(b):
        return 255.0
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


class Tutor:
    def __init__(self, cfg: dict, ui):
        self.cfg = cfg
        self.ui = ui
        self.ws: Path = cfg["workspace"]
        self.tmp = self.ws / "tmp"
        self.ws.mkdir(parents=True, exist_ok=True)
        self._logf = (self.ws / "tutor.log").open("a", buffering=1)
        lang = cfg["ui"]["language"]
        self.capture = Capture(cfg["capture"]["binary"], self.tmp, self.log)
        self.index = PdfIndex([], self.ws / "index", self.log)
        self.sessions = SessionManager(cfg["claude"], self.ws, prompts.system_prompt(lang), self.log)
        self.speaker = Speaker(cfg["speech"], self.tmp, self.log, self._on_sentence)
        self.bonjour = Bonjour(self.log) if cfg["ipad"].get("wireless", True) else None
        self.ipad = IPadLink(cfg["ipad"]["port"], self._on_ipad_message, self._on_ipad_status, self.log,
                             bonjour=self.bonjour)
        self.state = "idle"
        self.sub_text = IDLE_TEXT
        self.busy = False
        self.muted = False
        self.claude_lock = asyncio.Lock()
        self.recent_subs: deque[str] = deque(maxlen=80)
        self.last_ctx: dict | None = None
        self._last_rebuild = 0.0
        self.turn_seq = 0
        self.history: OrderedDict[int, dict] = OrderedDict()  # 最近的回答：文字 + 已合成的音频（供重播）
        self.last_explain_id: int | None = None
        self.side_proc: ClaudeProcess | None = None
        self.usage_day = time.strftime("%F")
        self.usage_today = {"turns": 0, "in": 0, "cache_read": 0, "cache_write": 0, "out": 0, "cost": 0.0}
        for old in self.tmp.glob("tts-*"):  # 上次运行留下的音频
            old.unlink(missing_ok=True)

    # ---------- 基础 ----------
    def log(self, s: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {s}"
        print(line, file=sys.stderr)
        self._logf.write(line + "\n")

    def emit(self, evt: dict) -> None:
        if self.ui:
            self.ui.emit(evt)

    def set_state(self, state: str, text: str | None = None) -> None:
        self.state = state
        if text is not None:
            self.sub_text = text
        self.push_state()

    def push_state(self) -> None:
        self.ipad.send({"t": "state", "state": self.state, "text": self.sub_text})
        self.emit({"type": "state", "state": self.state, "text": self.sub_text})

    def status(self) -> dict:
        s = {"type": "status", "ipad": self.ipad.connected, "ipad_text": self.ipad.status_text,
             "index": self.index.status, "session": ""}
        if self.last_ctx:
            m = self.sessions.state.get(self.last_ctx["key"], {})
            c = self.cfg["claude"]
            s["session"] = (f"{self.last_ctx['title'][:28]} · 第 {m.get('generation', 1)} 个会话 · "
                            f"{m.get('turns', 0)}/{c['max_turns_per_session']} 轮 · "
                            f"上下文 {m.get('ctx_tokens', 0) / 1000:.0f}k/{c['max_context_tokens'] / 1000:.0f}k")
        u = self.usage_today
        if u["turns"]:
            s["usage"] = (f"今天 {u['turns']} 次 · 新输入 {(u['in'] + u['cache_write']) / 1000:.1f}k · "
                          f"缓存读 {u['cache_read'] / 1000:.1f}k · 输出 {u['out'] / 1000:.1f}k · ≈${u['cost']:.2f}")
        return s

    def emit_status(self) -> None:
        self.emit(self.status())

    # ---------- 生命周期 ----------
    async def run(self) -> None:
        asyncio.create_task(self.ipad.run())
        asyncio.create_task(self._start_capture())
        asyncio.create_task(self._build_index())
        self.push_state()
        self.emit_status()
        await asyncio.Event().wait()

    async def _start_capture(self) -> None:
        try:
            await self.capture.start()
        except Exception as e:  # noqa: BLE001
            self.emit({"type": "error", "text": f"截屏程序启动失败：{e}"})

    async def _build_index(self) -> None:
        def work() -> list[Path]:
            roots = (goodnotes_roots() if self.cfg["pdf"]["scan_goodnotes"] else []) + self.cfg["pdf"]["extra_roots"]
            self.index.roots = roots
            self.index.build()
            return roots
        self._last_rebuild = time.time()
        self.index.status = "正在扫描 PDF…"
        self.emit_status()
        try:
            roots = await asyncio.to_thread(work)
            self.log("PDF 扫描目录：" + ", ".join(str(r) for r in roots))
            if not roots:
                self.emit({"type": "info", "text": "没找到 GoodNotes 的数据目录。可以在 config.toml 的 pdf.extra_roots 里指定课件文件夹。"})
        except Exception as e:  # noqa: BLE001
            self.index.status = f"索引失败：{e}"
            self.log(f"index error: {e!r}")
        self.emit_status()

    async def close(self) -> None:
        self.speaker.stop()
        await self.side_close()
        await self.sessions.close()
        await self.capture.close()
        if self.bonjour:
            self.bonjour.close()

    # ---------- iPad 事件 ----------
    def _on_ipad_status(self, connected: bool, text: str) -> None:
        self.emit_status()
        if connected:
            self.push_state()

    def _on_ipad_message(self, msg: dict) -> None:
        t = msg.get("t")
        if t == "play":            # PiP 小窗里的 ▶︎
            if self.state == "paused":
                self.resume()
            elif self.state == "idle":
                asyncio.create_task(self.explain())
            else:
                self.push_state()
        elif t == "pause":         # PiP 小窗里的 ⏸
            if self.state == "speaking":
                self.pause()
            elif self.state == "thinking":
                self.stop()
            else:
                self.push_state()
        elif t == "explain":
            asyncio.create_task(self.explain())
        elif t == "stop":
            self.stop()
        elif t == "hello":
            self.push_state()

    def _on_sentence(self, s: str) -> None:
        self.recent_subs.append(s)
        self.sub_text = s
        if self.state != "paused":
            self.state = "speaking"
        self.push_state()
        self.emit({"type": "subtitle", "text": s})

    # ---------- 控制 ----------
    def pause(self) -> None:
        if self.state == "speaking":
            self.speaker.pause()
            self.set_state("paused")

    def resume(self) -> None:
        if self.state == "paused":
            self.speaker.resume()
            self.set_state("speaking")

    def toggle(self) -> None:
        if self.state == "speaking":
            self.pause()
        elif self.state == "paused":
            self.resume()
        elif self.state == "idle":
            asyncio.create_task(self.explain())

    def stop(self) -> None:
        self.muted = True
        self.speaker.stop()
        self.set_state("idle", "已停止 · ▶︎ 重新讲解")

    async def new_session(self) -> None:
        if not self.last_ctx:
            self.emit({"type": "info", "text": "还没有正在进行的会话"})
            return
        async with self.claude_lock:
            await self.sessions.reset(self.last_ctx["key"], self.last_ctx["title"])
        self.emit({"type": "info", "text": f"已为「{self.last_ctx['title']}」开新会话（之前讲过的要点会自动带上）"})
        self.emit_status()

    # ---------- 截屏与定位 ----------
    def _is_overlay(self, text: str) -> bool:
        t = text.strip()
        if LOOKING_TEXT[:4] in t or "讲解当前页" in t or "思考中" in t:
            return True
        return len(t) >= 4 and any(t in s or s in t for s in self.recent_subs)

    async def _snapshot(self, quiet: bool = False) -> dict | None:
        max_dim = self.cfg["capture"]["max_dim"]
        res = await self.capture.snap(max_dim)  # 1) USB 抓屏（默认）
        if not res.get("ok") and res.get("error") != "timeout":
            # 2) USB 不可用 → 向 iPad 上的屏幕广播扩展要截图（同一热点 / Wi‑Fi），再在 Mac 上 OCR
            usb_err = res.get("error")
            path = self.tmp / f"snap-{time.time_ns()}.jpg"
            w = await wireless_snap(self.bonjour, max_dim, path)
            if w.get("ok"):
                o = await self.capture.ocr(path)
                res = {"ok": True, "path": str(path), "lines": o.get("lines", []), "via": w.get("via")}
            elif usb_err == "no_ipad":
                res = {"ok": False, "error": "no_broadcast", "detail": w.get("error")}
        if not res.get("ok"):
            err = CAPTURE_ERRORS.get(res.get("error", ""), str(res.get("error")))
            if not quiet:
                self.emit({"type": "error", "text": err})
                self.set_state("idle", err)
            self.log(f"snap failed: {res}")
            return None
        path = Path(res["path"])
        return {"b64": base64.b64encode(path.read_bytes()).decode(), "thumb": thumb(path),
                "lines": res.get("lines", [])}

    def _locate(self, shot: dict | None) -> dict:
        if shot is None:
            return self.last_ctx or {"key": "screen-only", "title": "未识别的文档", "page": None,
                                     "page_count": None, "score": None, "doc_id": None}
        pcfg = self.cfg["pdf"]
        m = self.index.match(shot["lines"], ignore=self._is_overlay, min_score=pcfg["min_match_score"])
        if m:
            ctx = {"key": m.doc_id, "title": m.title, "page": m.page, "page_count": m.page_count,
                   "score": m.score, "doc_id": m.doc_id}
        else:
            # 没匹配上 PDF：用标签页上的文件名区分会话
            tab = next((ln["t"] for ln in shot["lines"]
                        if ln["y"] < 0.1 and re.search(r"\.pdf\b", ln["t"], re.I)), None)
            ctx = {"key": "tab:" + tab if tab else "screen-only", "title": tab or "未识别的文档",
                   "page": None, "page_count": None, "score": None, "doc_id": None}
            if self.index.ready and time.time() - self._last_rebuild > 300:
                asyncio.create_task(self._build_index())  # 也许是新导入的 PDF，后台重扫
        self.last_ctx = ctx
        return ctx

    def _page_texts(self, ctx: dict) -> dict[int, str]:
        if ctx["page"] is None:
            return {}
        n = self.cfg["pdf"]["neighbor_pages"]
        lim = self.cfg["pdf"]["page_char_limit"]
        pages = range(max(0, ctx["page"] - n), min(ctx["page_count"], ctx["page"] + n + 1))
        out = {}
        for p in pages:
            t = self.index.page_text(ctx["doc_id"], p, lim if p == ctx["page"] else lim // 2)
            if t:
                out[p] = t
        return out

    # ---------- 讲解 ----------
    def _replayable(self, ctx: dict, shot: dict) -> dict | None:
        """同一页、画面没变，且上次讲解已完整播完 → 可以直接重播，不再调用 Claude。"""
        e = self.history.get(self.last_explain_id) if self.last_explain_id is not None else None
        if not e or not e.get("complete") or not e.get("items"):
            return None
        if e["key"] != ctx["key"] or e["page"] != ctx["page"]:
            return None
        if thumb_diff(shot["thumb"], e["thumb"]) >= (2.5 if ctx["page"] is None else 4.0):
            return None
        return e

    async def explain(self, deeper: bool = False) -> None:
        if self.busy:
            if self.state == "paused":
                self.resume()
            elif self.muted:
                self.set_state("idle", "上一段还在收尾，稍等几秒再按 ▶︎")
            else:
                self.push_state()
            return
        self.busy = True
        self.muted = False
        utt = None
        try:
            self.set_state("thinking", LOOKING_TEXT)
            if self.ui:
                self.ui.show()
            await asyncio.sleep(0.35)  # 等字幕条换成固定文字，避免把旧字幕截进去
            shot = await self._snapshot()
            if shot is None:
                return
            ctx = self._locate(shot)

            if not deeper:
                prev = self._replayable(ctx, shot)
                if prev:
                    self.emit({"type": "info", "text": "同一页、画面没变：直接重播上次的讲解（不消耗 token）。"
                                                       "想换个角度讲，点那条讲解下面的「再讲深一点」。"})
                    utt = self.speaker.replay(prev["items"])
                    await utt.wait()
                    return

            label = (f"{ctx['title'][:30]} · 第 {ctx['page'] + 1} 页" if ctx["page"] is not None
                     else ctx["title"])
            if deeper:
                label = "再讲深一点 · " + label
            async with self.claude_lock:
                for attempt in (0, 1):
                    proc, meta, is_new = await self.sessions.get(ctx["key"], ctx["title"], force_new=attempt == 1)
                    strict = ctx["page"] is None
                    image_same = (not is_new and meta.get("last_page") == ctx["page"]
                                  and thumb_diff(shot["thumb"], bytes.fromhex(meta["last_hash"]) if meta.get("last_hash") else None)
                                  < (2.5 if strict else 4.0))
                    texts = self._page_texts(ctx)
                    content = prompts.build_explain(
                        title=ctx["title"] if ctx["page"] is not None else None,
                        page=ctx["page"], page_count=ctx["page_count"], score=ctx["score"],
                        page_texts=texts, already_sent=set(meta.get("sent_pages", [])),
                        notes=self.sessions.notes_text(ctx["key"]) if is_new else "",
                        image_b64=None if image_same else shot["b64"],
                        same_page_again=deeper, image_same=image_same)
                    try:
                        text, result, utt, tid = await self._stream(proc, content, speak=True, label=label,
                                                                    kind="explain")
                        break
                    except SessionReset as e:
                        self.log(f"旧会话无法恢复（{e}），改开新会话")
                        self.emit({"type": "info", "text": "上次的会话无法继续，已自动开新会话"})
                meta["sent_pages"] = sorted(set(meta.get("sent_pages", [])) | set(texts))
                meta["last_page"] = ctx["page"]
                meta["last_hash"] = shot["thumb"].hex()
                self.sessions.record(ctx["key"], result, proc)
                _body, summary = prompts.extract_summary(text)
                if summary:
                    self.sessions.add_note(ctx["key"], ctx["page"], summary)
            entry = self._remember(tid, "explain", text, utt, ctx, shot)
            self.last_explain_id = tid
            self._turn_end(result, "explain", "main")
            if utt and not self.muted:
                await utt.wait()
                entry["complete"] = not self.muted
        except Exception as e:  # noqa: BLE001
            self.log(f"explain error: {e!r}")
            self.emit({"type": "error", "text": f"出错了：{e}"})
            self.set_state("idle", f"出错了：{str(e)[:40]}")
        finally:
            self.busy = False
            if self.state != "idle":
                self.set_state("idle", IDLE_TEXT)

    def _remember(self, tid: int, kind: str, text: str, utt, ctx: dict | None, shot: dict | None) -> dict:
        entry = {"kind": kind, "text": text, "items": utt.items if utt else [], "complete": False,
                 "key": ctx["key"] if ctx else None, "page": ctx["page"] if ctx else None,
                 "thumb": shot["thumb"] if shot else None}
        self.history[tid] = entry
        # 只保留最近 8 条的音频文件，30 条的文字
        with_audio = [k for k, v in self.history.items() if v["items"]]
        for k in with_audio[:-8]:
            for _s, path in self.history[k]["items"]:
                if path:
                    path.unlink(missing_ok=True)
            self.history[k]["items"] = []
            self.history[k]["complete"] = False
        while len(self.history) > 30:
            self.history.popitem(last=False)
        return entry

    async def replay(self, tid: int) -> None:
        """重播某条回答：有缓存音频就直接播，没有就用文字重新合成（都不调用 Claude）。"""
        e = self.history.get(tid)
        if not e:
            self.emit({"type": "info", "text": "这条回答太早了，已经没有缓存"})
            return
        if self.busy:
            self.emit({"type": "info", "text": "正在讲解中，先按 ⏹ 停止再重播"})
            return
        self.busy = True
        self.muted = False
        try:
            if e["complete"] and e["items"]:
                utt = self.speaker.replay(e["items"])
            else:
                utt = self.speaker.speak_text(prompts.extract_summary(e["text"])[0])
            await utt.wait()
            if utt.items and not self.muted:
                e["items"], e["complete"] = utt.items, True
        finally:
            self.busy = False
            if self.state != "idle":
                self.set_state("idle", IDLE_TEXT)

    async def ask_text(self, question: str) -> None:
        question = question.strip()
        if not question:
            return
        self.emit({"type": "turn_start", "role": "user", "text": question})
        utt = None
        try:
            shot = await self._snapshot(quiet=True)
            ctx = self._locate(shot) if shot else self._locate(None)
            async with self.claude_lock:
                proc, meta, is_new = await self.sessions.get(ctx["key"], ctx["title"])
                changed = shot is not None and not (
                    meta.get("last_page") == ctx["page"]
                    and thumb_diff(shot["thumb"], bytes.fromhex(meta["last_hash"]) if meta.get("last_hash") else None) < 4.0)
                content = prompts.build_question(
                    question=question, title=ctx["title"], page=ctx["page"],
                    notes=self.sessions.notes_text(ctx["key"]) if is_new else "",
                    image_b64=shot["b64"] if changed else None)
                speak = bool(self.cfg["speech"].get("speak_chat_answers"))
                try:
                    text, result, utt, tid = await self._stream(proc, content, speak=speak, label="回答")
                except SessionReset:
                    proc, meta, _ = await self.sessions.reset(ctx["key"], ctx["title"])
                    content = prompts.build_question(
                        question=question, title=ctx["title"], page=ctx["page"],
                        notes=self.sessions.notes_text(ctx["key"]),
                        image_b64=shot["b64"] if shot else None)
                    text, result, utt, tid = await self._stream(proc, content, speak=speak, label="回答")
                if changed and shot:
                    meta["last_page"] = ctx["page"]
                    meta["last_hash"] = shot["thumb"].hex()
                self.sessions.record(ctx["key"], result, proc)
            entry = self._remember(tid, "answer", text, utt, None, None)
            self._turn_end(result, "answer", "main")
            if utt:
                await utt.wait()
                entry["complete"] = not self.muted
                if self.state in ("speaking", "paused"):
                    self.set_state("idle", IDLE_TEXT)
        except Exception as e:  # noqa: BLE001
            self.log(f"ask error: {e!r}")
            self.emit({"type": "error", "text": f"出错了：{e}"})

    # ---------- 侧边提问（从主会话分叉，不影响主线上下文）----------
    async def _side_start(self, fresh: bool = False) -> None:
        await self.side_close()
        main = self.sessions.current
        sid = None if fresh else (main.session_id if main else None)
        self.side_proc = ClaudeProcess(self.cfg["claude"], self.sessions.cwd, self.sessions.system_prompt,
                                       self.log, resume_id=sid, fork=bool(sid))
        await self.side_proc.start()

    async def side_ask(self, question: str, quote: str = "", new: bool = False) -> None:
        question = question.strip()
        if not question:
            return
        self.emit({"type": "turn_start", "pane": "side", "role": "user", "text": question})
        try:
            if new or not (self.side_proc and self.side_proc.alive):
                await self._side_start()
            content = prompts.build_side(question, quote)
            try:
                _text, result, _utt, _tid = await self._stream(self.side_proc, content, speak=False,
                                                               label="侧边回答", pane="side", kind="side")
            except SessionReset:
                await self._side_start(fresh=True)
                _text, result, _utt, _tid = await self._stream(self.side_proc, content, speak=False,
                                                               label="侧边回答", pane="side", kind="side")
            self._turn_end(result, "side", "side")
        except Exception as e:  # noqa: BLE001
            self.log(f"side error: {e!r}")
            self.emit({"type": "error", "pane": "side", "text": f"出错了：{e}"})

    async def side_close(self) -> None:
        if self.side_proc:
            await self.side_proc.close()
            self.side_proc = None

    # ---------- 公共 ----------
    async def _stream(self, proc, content: list[dict], *, speak: bool, label: str,
                      pane: str = "main", kind: str = "answer"):
        self.turn_seq += 1
        tid = self.turn_seq
        self.emit({"type": "turn_start", "role": "assistant", "label": label, "id": tid, "kind": kind, "pane": pane})
        utt = self.speaker.utterance() if speak else None
        parts: list[str] = []
        result: dict = {}
        thinking_shown = False
        async for k, val in proc.ask(content):
            if k == "text":
                parts.append(val)  # type: ignore[arg-type]
                self.emit({"type": "delta", "text": val, "pane": pane})
                if utt and not self.muted:
                    utt.feed(val)  # type: ignore[arg-type]
            elif k == "thinking" and not thinking_shown:
                thinking_shown = True
                self.emit({"type": "thinking", "pane": pane})
                if speak and self.state == "thinking":
                    self.set_state("thinking", "思考中…")
            elif k == "result":
                result = val  # type: ignore[assignment]
        if utt:
            utt.end()
        return "".join(parts), result, utt, tid

    def _turn_end(self, result: dict, kind: str, pane: str) -> None:
        u = result.get("usage") or {}
        rec = {"in": int(u.get("input_tokens", 0)), "cache_read": int(u.get("cache_read_input_tokens", 0)),
               "cache_write": int(u.get("cache_creation_input_tokens", 0)), "out": int(u.get("output_tokens", 0)),
               "thinking": int((u.get("output_tokens_details") or {}).get("thinking_tokens") or 0)}
        cost = result.get("total_cost_usd")
        today = time.strftime("%F")
        if today != self.usage_day:
            self.usage_day = today
            self.usage_today = {k: 0 for k in self.usage_today} | {"cost": 0.0}
        self.usage_today["turns"] += 1
        for k in ("in", "cache_read", "cache_write", "out"):
            self.usage_today[k] += rec[k]
        self.usage_today["cost"] += float(cost or 0)
        try:
            with (self.ws / "usage.jsonl").open("a") as f:
                f.write(json.dumps({"t": time.strftime("%F %T"), "kind": kind, "model": self.cfg["claude"]["model"],
                                    "effort": self.cfg["claude"]["effort"], **rec, "cost_usd": cost},
                                   ensure_ascii=False) + "\n")
        except OSError:
            pass
        self.log(f"用量[{kind}] 新输入 {rec['in'] + rec['cache_write']} · 缓存读 {rec['cache_read']} · "
                 f"输出 {rec['out']}（其中思考 {rec['thinking']}） · ≈${float(cost or 0):.3f}")
        self.emit({"type": "turn_end", "pane": pane, "usage": rec, "cost": cost})
        self.emit_status()
