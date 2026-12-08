"""不需要 iPad / Mac 也能跑的自测：python3 -m pytest tests -q  （或直接 python3 tests/test_core_parts.py）"""

from __future__ import annotations

import asyncio
import json
import os
import plistlib
import socket
import stat
import struct
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tutor import ipad_link, prompts  # noqa: E402
from tutor.claude_session import SessionManager  # noqa: E402
from tutor.speech import SentenceSplitter, Speaker, clean_for_tts  # noqa: E402


def test_splitter():
    sp = SentenceSplitter()
    out = sp.feed("这一页讲的是感知机。它把输入加权求和，")
    out += sp.feed("再过一个激活函数! Weights can be 0.5 or more. Next")
    out += sp.flush()
    assert out == ["这一页讲的是感知机。", "它把输入加权求和，再过一个激活函数!",
                   "Weights can be 0.5 or more.", "Next"], out
    assert clean_for_tts("**Perceptron** 用 `w·x`") == "Perceptron 用 w·x"


def test_stray_tag_filter():
    from tutor.claude_session import StrayTagFilter
    f = StrayTagFilter()
    out = "".join(f.feed(x) for x in ["</think", "ing_mode>\n\n红色", "，w<3 且 x>2 <b>"]) + f.flush()
    assert out == "红色，w<3 且 x>2 <b>", out


def test_summary():
    body, s = prompts.extract_summary("讲解内容。\n⟦要点⟧ 感知机=加权和+阈值\n")
    assert body == "讲解内容。" and s == "感知机=加权和+阈值"


def test_utterance_mutes_summary():
    played: list[str] = []

    async def run():
        sp = Speaker({"engine": "say"}, Path(tempfile.mkdtemp()), lambda s: None, played.append)

        async def synth(text):
            return None

        async def play(display, path, keep=False):
            played.append(display)

        sp.synth = synth  # type: ignore[method-assign]
        sp.play = play    # type: ignore[method-assign]
        u = sp.utterance()
        for chunk in ["第一句。第二", "句！\n⟦要点⟧ 不要读。也不要读这句。"]:
            u.feed(chunk)
        u.end()
        await asyncio.wait_for(u.wait(), 3)

    asyncio.run(run())
    assert played == ["第一句。", "第二句！"], played


def test_pdf_match():
    import pymupdf as fitz
    from tutor.pdf_index import PdfIndex

    tmp = Path(tempfile.mkdtemp())
    pages_a = [
        "Biology Human brain is a densely interconnected network of neurons dendrites axons synaptic",
        "Artificial Neural Networks output y is 1 if at least two of the three inputs are equal to 1",
        "ANN Perceptron each input node is connected via a weighted link to the output node activation function",
    ]
    pages_b = ["Decision tree entropy information gain split attribute", "Support vector machine margin kernel"]
    for name, pages in (("a.bin", pages_a), ("b.bin", pages_b)):
        doc = fitz.open()
        for t in pages:
            doc.new_page().insert_text((72, 72), t, fontsize=9)
        doc.save(tmp / name)  # 故意不用 .pdf 后缀：GoodNotes 的附件就是这样
    idx = PdfIndex([tmp], tmp / "cache", lambda s: None)
    idx.min_size = 100
    idx.build()
    assert idx.ready and len(idx.docs) == 2
    ocr = [
        {"t": "SC4000_Lectures_6-12.pdf", "x": 0.1, "y": 0.02, "w": 0.2, "h": 0.012},
        {"t": "ANN: Perceptron", "x": 0.4, "y": 0.2, "w": 0.3, "h": 0.05},
        {"t": "Each input node is connected via a weighted link", "x": 0.4, "y": 0.6, "w": 0.5, "h": 0.025},
        {"t": "to the output node", "x": 0.4, "y": 0.63, "w": 0.3, "h": 0.025},
        {"t": "正在看这一页…", "x": 0.4, "y": 0.9, "w": 0.3, "h": 0.03},
    ]
    m = idx.match(ocr, ignore=lambda t: "正在看" in t)
    assert m is not None and m.page == 2 and m.page_count == 3, m
    # 同样内容的第二份文件：标签页文件名命中的那份优先
    import shutil
    shutil.copy(tmp / "a.bin", tmp / "SC4000_Lectures_6-12.bin")
    with (tmp / "SC4000_Lectures_6-12.bin").open("ab") as f:
        f.write(b"%% copy")  # 内容签名不同，不会被去重
    idx2 = PdfIndex([tmp], tmp / "cache2", lambda s: None)
    idx2.min_size = 100
    idx2.build()
    ocr2 = [{"t": "SC4000_Lectures_6-12.bin.pdf", "x": .1, "y": .02, "w": .2, "h": .012}] + ocr[1:]
    m2 = idx2.match(ocr2)
    assert m2 and m2.title == "SC4000_Lectures_6-12", m2
    assert "Perceptron" in idx.page_text(m.doc_id, 2)


FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, sys, uuid
args = sys.argv[1:]
if "--help" in args:
    print("--include-partial-messages --effort --system-prompt --tools --strict-mcp-config --resume"); sys.exit(0)
sid = args[args.index("--resume") + 1] if "--resume" in args else str(uuid.uuid4())
if sid == "dead":
    sys.exit(1)
for line in sys.stdin:
    msg = json.loads(line)
    content = msg["message"]["content"]
    has_img = any(b["type"] == "image" for b in content)
    print(json.dumps({"type": "system", "subtype": "init", "session_id": sid}), flush=True)
    for piece in ["好的，", "这页讲感知机。", "\n⟦要点⟧ 感知机"]:
        print(json.dumps({"type": "stream_event", "event": {"type": "content_block_delta",
              "delta": {"type": "text_delta", "text": piece}}}), flush=True)
    print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "好的，这页讲感知机。"}]}}), flush=True)
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": sid,
          "usage": {"input_tokens": 10, "cache_read_input_tokens": 30000 if has_img else 1000,
                    "cache_creation_input_tokens": 2000, "output_tokens": 300}, "total_cost_usd": 0.01}), flush=True)
'''


def test_sessions_with_fake_claude():
    tmp = Path(tempfile.mkdtemp())
    fake = tmp / "claude"
    fake.write_text(FAKE_CLAUDE)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    cfg = {"bin": str(fake), "model": "claude-opus-5-5", "effort": "xhigh", "use_subscription": True,
           "max_context_tokens": 60000, "max_turns_per_session": 3, "extra_args": []}

    async def run():
        sm = SessionManager(cfg, tmp / "ws", "sys", lambda s: None)
        proc, meta, is_new = await sm.get("docA", "Lecture A")
        assert is_new
        text = ""
        async for kind, val in proc.ask([{"type": "text", "text": "讲解"}]):
            if kind == "text":
                text += val
            elif kind == "result":
                sm.record("docA", val, proc)
        assert text.startswith("好的，这页讲感知机。"), text
        sid = sm.state["docA"]["session_id"]
        assert sid and sm.state["docA"]["turns"] == 1
        sm.add_note("docA", 4, "感知机")
        assert "第5页：感知机" in sm.notes_text("docA")
        # 同一文档复用同一进程
        p2, _, new2 = await sm.get("docA", "Lecture A")
        assert p2 is proc and not new2
        # 换文档再换回来：用 --resume 接上原会话
        await sm.get("docB", "Lecture B")
        p3, m3, new3 = await sm.get("docA", "Lecture A")
        assert not new3 and p3.resume_id == sid
        # 超过阈值 → 新会话
        sm.state["docA"]["ctx_tokens"] = 70000
        await sm.get("docB", "Lecture B")
        p4, m4, new4 = await sm.get("docA", "Lecture A")
        assert new4 and m4["generation"] == 2 and p4.resume_id is None
        await sm.close()

    asyncio.run(run())


def test_usbmux_handshake():
    sock_path = Path(tempfile.mkdtemp()) / "usbmuxd"

    async def handle(reader, writer):
        hdr = await reader.readexactly(16)
        length = struct.unpack("<IIII", hdr)[0]
        req = plistlib.loads(await reader.readexactly(length - 16))
        if req["MessageType"] == "ListDevices":
            resp = {"DeviceList": [{"DeviceID": 7, "Properties": {"ConnectionType": "USB"}}]}
        else:
            assert req["DeviceID"] == 7 and req["PortNumber"] == socket.htons(7341)
            resp = {"MessageType": "Result", "Number": 0}
        body = plistlib.dumps(resp)
        writer.write(struct.pack("<IIII", 16 + len(body), 1, 8, 1) + body)
        await writer.drain()
        if req["MessageType"] == "Connect":
            line = await reader.readline()
            writer.write(b'{"t":"echo","got":' + line.strip() + b"}\n")
            await writer.drain()
        writer.close()

    async def run():
        server = await asyncio.start_unix_server(handle, path=str(sock_path))
        ipad_link.USBMUXD_SOCKET = str(sock_path)
        devs = await ipad_link.list_devices()
        assert devs[0]["DeviceID"] == 7
        r, w = await ipad_link.connect(7, 7341)
        w.write(b'{"t":"play"}\n')
        await w.drain()
        echo = json.loads(await r.readline())
        assert echo == {"t": "echo", "got": {"t": "play"}}
        w.close()
        server.close()

    asyncio.run(run())


def test_wireless_fallback_and_snap():
    """没有 usbmuxd（模拟 USB 未连接）时，经 Bonjour 地址连上 iPad 广播扩展并取回截图。"""
    import base64

    jpeg = b"\xff\xd8fake-jpeg\xff\xd9"

    async def handle(reader, writer):
        req = json.loads(await reader.readline())
        assert req == {"t": "snap", "max": 1568}
        writer.write(json.dumps({"ok": True, "jpeg": base64.b64encode(jpeg * 50000).decode(),
                                 "w": 1568, "h": 1176}).encode() + b"\n")
        await writer.drain()
        writer.close()

    class FakeBonjour:
        def resolve(self, service, timeout_ms=1500):
            assert service == ipad_link.CAP_SERVICE
            return [("127.0.0.1", port)]

    async def run():
        nonlocal port
        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        ipad_link.USBMUXD_SOCKET = "/nonexistent/usbmuxd"
        out = Path(tempfile.mkdtemp()) / "snap.jpg"
        res = await ipad_link.wireless_snap(FakeBonjour(), 1568, out)
        assert res["ok"] and res["via"] == "Wi‑Fi" and out.read_bytes() == jpeg * 50000, res
        res2 = await ipad_link.wireless_snap(None, 1568, out)
        assert res2 == {"ok": False, "error": "no_broadcast"}
        server.close()

    port = 0
    asyncio.run(run())


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
