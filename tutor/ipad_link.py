"""Mac ↔ iPad 通道：默认走 USB，断开后自动改走同一热点 / 同一 Wi‑Fi。

连接顺序（每次重连都按这个顺序试）：
1. USB：通过 macOS 自带的 usbmuxd（Finder/Xcode 和 iPad 通信用的就是它）直连 iPad 上的端口；
2. 同一网络：iPad App 用 Bonjour 广播自己的地址，Mac 发现后直连 TCP（手机热点下可用；
   校园网通常隔离设备，可能连不上）；
3. usbmuxd 的 Wi‑Fi 设备（需在 Finder 里勾选「在 Wi‑Fi 上显示此 iPad」）。

协议都是一行一个 JSON。端口 7341 是 iPad App（按钮/字幕），7342 是屏幕广播扩展（无线截屏）。
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import json
import plistlib
import socket
import struct
from pathlib import Path
from typing import Callable

USBMUXD_SOCKET = "/var/run/usbmuxd"
APP_PORT, CAP_PORT = 7341, 7342
APP_SERVICE, CAP_SERVICE = "_gntutor._tcp.local.", "_gntutorcap._tcp.local."
STREAM_LIMIT = 32 * 1024 * 1024  # 截图以 base64 放在一行里，行会很长

_BASE = {"ClientVersionString": "gntutor-1.0", "ProgName": "gntutor", "kLibUSBMuxVersion": 3}
_tag = 0


# ---------------- usbmuxd ----------------
async def _send_plist(writer: asyncio.StreamWriter, payload: dict) -> None:
    global _tag
    _tag += 1
    body = plistlib.dumps(payload)  # XML plist
    writer.write(struct.pack("<IIII", 16 + len(body), 1, 8, _tag) + body)
    await writer.drain()


async def _recv_plist(reader: asyncio.StreamReader) -> dict:
    hdr = await reader.readexactly(16)
    length, _version, _mtype, _tag_ = struct.unpack("<IIII", hdr)
    body = await reader.readexactly(length - 16)
    return plistlib.loads(body)


async def list_devices() -> list[dict]:
    reader, writer = await asyncio.open_unix_connection(USBMUXD_SOCKET)
    try:
        await _send_plist(writer, {**_BASE, "MessageType": "ListDevices"})
        resp = await asyncio.wait_for(_recv_plist(reader), 5)
        return list(resp.get("DeviceList", []))
    finally:
        writer.close()


async def connect(device_id: int, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_unix_connection(USBMUXD_SOCKET, limit=STREAM_LIMIT)
    await _send_plist(writer, {**_BASE, "MessageType": "Connect",
                               "DeviceID": device_id, "PortNumber": socket.htons(port)})
    resp = await asyncio.wait_for(_recv_plist(reader), 5)
    if resp.get("MessageType") != "Result" or resp.get("Number") != 0:
        writer.close()
        raise ConnectionRefusedError(f"usbmux connect result={resp.get('Number')}")
    return reader, writer  # 之后这个 socket 就是直通 iPad 端口的 TCP 流


def _conn_type(d: dict) -> str:
    return d.get("Properties", {}).get("ConnectionType", "")


# ---------------- Bonjour（同一热点 / Wi‑Fi）----------------
class Bonjour:
    """后台浏览 iPad App 和屏幕广播扩展发布的 Bonjour 服务。"""

    def __init__(self, log: Callable[[str], None]):
        self.log = log
        self.names: dict[str, set[str]] = {APP_SERVICE: set(), CAP_SERVICE: set()}
        self.zc = None
        try:
            from zeroconf import ServiceBrowser, ServiceStateChange, Zeroconf
        except ImportError:
            log("未安装 zeroconf，无线连接不可用（pip install zeroconf）")
            return
        self._Added = (ServiceStateChange.Added, ServiceStateChange.Updated)
        self._Removed = ServiceStateChange.Removed
        try:
            self.zc = Zeroconf()
            self._browsers = [ServiceBrowser(self.zc, t, handlers=[self._on_change]) for t in self.names]
        except Exception as e:  # noqa: BLE001
            log(f"Bonjour 启动失败：{e!r}")
            self.zc = None

    def _on_change(self, zeroconf, service_type, name, state_change) -> None:  # noqa: ANN001
        if state_change in self._Added:
            self.names[service_type].add(name)
        elif state_change == self._Removed:
            self.names[service_type].discard(name)

    def resolve(self, service_type: str, timeout_ms: int = 1500) -> list[tuple[str, int]]:
        if not self.zc:
            return []
        out: list[tuple[str, int]] = []
        for name in list(self.names.get(service_type, ())):
            info = self.zc.get_service_info(service_type, name, timeout_ms)
            if not info or not info.port:
                continue
            for addr in info.parsed_scoped_addresses():
                out.append((addr, info.port))

        def v4_first(item: tuple[str, int]) -> int:
            try:
                return 0 if ipaddress.ip_address(item[0].split("%")[0]).version == 4 else 1
            except ValueError:
                return 2
        return sorted(out, key=v4_first)

    def close(self) -> None:
        if self.zc:
            self.zc.close()


async def open_channel(port: int, service: str, bonjour: Bonjour | None
                       ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, str]:
    """按 USB → 同一网络（Bonjour）→ usbmuxd Wi‑Fi 的顺序连接，返回 (reader, writer, 方式)。"""
    try:
        devices = await list_devices()
    except Exception:  # noqa: BLE001
        devices = []
    for d in (d for d in devices if _conn_type(d) == "USB"):
        try:
            r, w = await connect(d["DeviceID"], port)
            return r, w, "USB"
        except Exception:  # noqa: BLE001
            pass
    if bonjour:
        for host, p in await asyncio.to_thread(bonjour.resolve, service):
            try:
                r, w = await asyncio.wait_for(asyncio.open_connection(host, p, limit=STREAM_LIMIT), 3)
                return r, w, "Wi‑Fi"
            except Exception:  # noqa: BLE001
                pass
    for d in (d for d in devices if _conn_type(d) != "USB"):
        try:
            r, w = await connect(d["DeviceID"], port)
            return r, w, "Wi‑Fi"
        except Exception:  # noqa: BLE001
            pass
    usb_present = any(_conn_type(d) == "USB" for d in devices)
    raise ConnectionError("usb_no_app" if usb_present else "not_found")


async def wireless_snap(bonjour: Bonjour | None, max_dim: int, path: Path) -> dict:
    """向 iPad 上的屏幕广播扩展要一张截图（USB 抓屏不可用时使用）。"""
    try:
        r, w, via = await open_channel(CAP_PORT, CAP_SERVICE, bonjour)
    except ConnectionError:
        return {"ok": False, "error": "no_broadcast"}
    try:
        w.write(json.dumps({"t": "snap", "max": int(max_dim)}).encode() + b"\n")
        await w.drain()
        line = await asyncio.wait_for(r.readline(), 10)
        res = json.loads(line) if line else {"ok": False, "error": "no_reply"}
        if res.get("ok"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(base64.b64decode(res.pop("jpeg")))
            res.update(path=str(path), via=via)
        return res
    except (asyncio.TimeoutError, json.JSONDecodeError, OSError) as e:
        return {"ok": False, "error": f"wireless_snap: {e!r}"}
    finally:
        w.close()


# ---------------- 常驻控制通道（按钮 / 字幕）----------------
class IPadLink:
    def __init__(self, port: int, on_message: Callable[[dict], None],
                 on_status: Callable[[bool, str], None], log: Callable[[str], None],
                 bonjour: Bonjour | None = None):
        self.port = port
        self.on_message = on_message
        self.on_status = on_status
        self.log = log
        self.bonjour = bonjour
        self.writer: asyncio.StreamWriter | None = None
        self.connected = False
        self.via = ""
        self.status_text = "未找到 iPad"
        self._last_upgrade_check = 0.0

    def _set(self, connected: bool, text: str) -> None:
        if (connected, text) != (self.connected, self.status_text):
            self.connected, self.status_text = connected, text
            self.on_status(connected, text)

    def send(self, obj: dict) -> None:
        w = self.writer
        if w is None or w.is_closing():
            return
        try:
            w.write((json.dumps(obj, ensure_ascii=False) + "\n").encode())
        except Exception as e:  # noqa: BLE001
            self.log(f"ipad send failed: {e}")

    async def _pinger(self) -> None:
        while True:
            await asyncio.sleep(5)
            self.send({"t": "ping"})

    async def run(self) -> None:
        while True:
            writer = None
            ping_task = None
            try:
                try:
                    reader, writer, via = await open_channel(self.port, APP_SERVICE, self.bonjour)
                except ConnectionError as e:
                    self._set(False, "iPad 已用 USB 连接，但「讲解助手」App 没打开" if str(e) == "usb_no_app"
                              else "未找到 iPad（USB 或同一热点）")
                    await asyncio.sleep(2)
                    continue
                self.writer, self.via = writer, via
                self._set(True, f"iPad 已连接（{via}）")
                self.send({"t": "hello"})
                ping_task = asyncio.create_task(self._pinger())
                while True:
                    # iPad 每收到 ping 会回 pong；15 秒没任何消息视为断开（App 被挂起、离开热点等）
                    line = await asyncio.wait_for(reader.readline(), 15)
                    if not line:
                        break
                    try:
                        msg = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if msg.get("t") != "pong":
                        self.on_message(msg)
                    if via != "USB" and msg.get("t") == "pong":
                        await self._maybe_upgrade_to_usb()
            except _UpgradeToUSB:
                self.log("检测到 USB，切回 USB 连接")
            except (asyncio.TimeoutError, ConnectionError, asyncio.IncompleteReadError, OSError) as e:
                self.log(f"ipad link: {type(e).__name__} {e}")
            except Exception as e:  # noqa: BLE001
                self.log(f"ipad link error: {e!r}")
            finally:
                if ping_task:
                    ping_task.cancel()
                if writer is not None:
                    writer.close()
                self.writer = None
                if self.connected:
                    self._set(False, "iPad 连接断开，重连中…")
            await asyncio.sleep(1)

    async def _maybe_upgrade_to_usb(self) -> None:
        """无线连着时如果插上了 USB，就切回 USB（更稳、更快）。每 30 秒最多检查一次。"""
        loop = asyncio.get_running_loop()
        if loop.time() - self._last_upgrade_check < 30:
            return
        self._last_upgrade_check = loop.time()
        try:
            devices = await list_devices()
        except Exception:  # noqa: BLE001
            return
        if any(_conn_type(d) == "USB" for d in devices):
            raise _UpgradeToUSB()


class _UpgradeToUSB(Exception):
    pass
