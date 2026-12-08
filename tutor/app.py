"""入口：主线程跑 pywebview 聊天窗，后台线程跑 asyncio 主流程。"""

from __future__ import annotations

import asyncio
import json
import os
import queue
import signal
import threading
import time

import webview

from .config import ROOT, load
from .core import Tutor


class UIBridge:
    """后台线程 → 聊天窗的事件通道（批量刷新，避免每个 token 都调用一次 JS）。"""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.window: webview.Window | None = None
        self.q: queue.Queue = queue.Queue()
        self.ready = threading.Event()
        self.quitting = False

    def emit(self, evt: dict) -> None:
        self.q.put(evt)

    def flusher(self) -> None:
        self.ready.wait()
        while True:
            batch = [self.q.get()]
            time.sleep(0.04)
            while not self.q.empty():
                batch.append(self.q.get_nowait())
            if self.window:
                try:
                    self.window.evaluate_js(
                        f"window.ui && ui.onEvents({json.dumps(batch, ensure_ascii=False)})")
                except Exception:  # noqa: BLE001
                    pass

    def show(self) -> None:
        if not self.window:
            return
        self.window.show()
        if self.cfg["ui"]["focus_on_popup"]:
            _mac(lambda NSApp: NSApp.activateIgnoringOtherApps_(True))

    def set_side(self, open_: bool) -> None:
        """打开侧边提问时把窗口向左加宽，关闭时还原（右边缘保持不动）。"""
        w = self.window
        if not w:
            return
        base = self.cfg["ui"]["width"]
        target = base * 2 + 40 if open_ else base
        try:
            cur_w, h, x, y = w.width, w.height, w.x, w.y
            if cur_w == target:
                return
            w.resize(target, h)
            w.move(max(0, x - (target - cur_w)), y)
        except Exception:  # noqa: BLE001
            pass

    def apply_window_style(self) -> None:
        on_top = self.cfg["ui"]["chat_on_top"]

        def style(NSApp):
            from AppKit import NSFloatingWindowLevel
            for w in NSApp.windows():
                # 出现在所有桌面空间里，也能浮在全屏 App 上面
                w.setCollectionBehavior_((1 << 0) | (1 << 8))
                if on_top:
                    w.setLevel_(NSFloatingWindowLevel)
        _mac(style)


def _mac(fn) -> None:
    try:
        from AppKit import NSApp
        from PyObjCTools import AppHelper
        AppHelper.callAfter(lambda: fn(NSApp))
    except Exception:  # noqa: BLE001
        pass


class Api:
    """聊天窗里的 JS 通过 pywebview.api.xxx() 调用这些方法。"""

    def __init__(self, tutor: Tutor, loop: asyncio.AbstractEventLoop, bridge: UIBridge):
        self._t, self._loop, self._b = tutor, loop, bridge

    def _run(self, coro) -> None:
        asyncio.run_coroutine_threadsafe(coro, self._loop)

    def send(self, text: str) -> bool:
        self._run(self._t.ask_text(text))
        return True

    def explain(self) -> None:
        self._run(self._t.explain())

    def toggle(self) -> None:
        self._loop.call_soon_threadsafe(self._t.toggle)

    def stop(self) -> None:
        self._loop.call_soon_threadsafe(self._t.stop)

    def new_session(self) -> None:
        self._run(self._t.new_session())

    def replay(self, turn_id) -> None:  # noqa: ANN001
        self._run(self._t.replay(int(turn_id)))

    def deeper(self) -> None:
        self._run(self._t.explain(deeper=True))

    def side_open(self) -> None:
        self._b.set_side(True)

    def side_close(self) -> None:
        self._b.set_side(False)
        self._run(self._t.side_close())

    def side_send(self, text: str, quote: str = "", new: bool = False) -> bool:
        self._run(self._t.side_ask(text, quote or "", bool(new)))
        return True

    def snapshot(self) -> list:
        return [self._t.status(), {"type": "state", "state": self._t.state, "text": self._t.sub_text}]

    def hide(self) -> None:
        if self._b.window:
            self._b.window.hide()

    def quit(self) -> None:
        self._b.quitting = True
        fut = asyncio.run_coroutine_threadsafe(self._t.close(), self._loop)
        try:
            fut.result(timeout=4)
        except Exception:  # noqa: BLE001
            pass
        os._exit(0)


def main() -> None:
    # 终端里 Ctrl+C 直接结束（子进程同一进程组，会一起退出）
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    cfg = load()
    bridge = UIBridge(cfg)
    tutor = Tutor(cfg, bridge)

    loop = asyncio.new_event_loop()

    def run_loop() -> None:
        asyncio.set_event_loop(loop)
        loop.run_until_complete(tutor.run())

    threading.Thread(target=run_loop, daemon=True).start()

    w, h = cfg["ui"]["width"], cfg["ui"]["height"]
    try:
        scr = webview.screens[0]
        x, y = max(0, scr.width - w - 24), 60
    except Exception:  # noqa: BLE001
        x, y = None, None
    window = webview.create_window(
        "讲解助手", url=str(ROOT / "tutor" / "ui" / "chat.html"), js_api=Api(tutor, loop, bridge),
        width=w, height=h, x=x, y=y, on_top=cfg["ui"]["chat_on_top"], min_size=(340, 420),
        text_select=True)
    bridge.window = window

    def on_loaded() -> None:
        bridge.ready.set()
        bridge.apply_window_style()

    def on_closing():
        if bridge.quitting:
            return True
        window.hide()  # 点关闭只是隐藏；下次讲解会自动弹出
        return False

    window.events.loaded += on_loaded
    window.events.closing += on_closing
    webview.start(bridge.flusher, debug=False)


if __name__ == "__main__":
    main()
