"""用 App 实际使用的参数试调一次 Claude Code CLI：stream-json 输入里带一张图，看能否正常返回。
为了省额度，这里把 effort 临时设成 low（只验证参数和图片输入能不能用）。"""

from __future__ import annotations

import base64
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image  # noqa: E402

from tutor.claude_session import ClaudeProcess, resolve_bin  # noqa: E402
from tutor.config import load  # noqa: E402

if not resolve_bin("claude"):
    print("没找到 claude 命令（安装：curl -fsSL https://claude.ai/install.sh | bash）")
    sys.exit(0)

cfg = load()
ccfg = dict(cfg["claude"], effort="low")
proc = ClaudeProcess(ccfg, cfg["workspace"] / "claude", "你是测试助手，只用一个词回答。", print)
cmd = proc._cmd()
print("命令参数:", " ".join(a if a else '""' for a in cmd[1:] if a != proc.system_prompt))

buf = io.BytesIO()
Image.new("RGB", (64, 64), (220, 30, 30)).save(buf, "PNG")
msg = {"type": "user", "message": {"role": "user", "content": [
    {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                  "data": base64.b64encode(buf.getvalue()).decode()}},
    {"type": "text", "text": "这张图是什么颜色？"}]}}

env = os.environ.copy()
env.pop("ANTHROPIC_API_KEY", None)
(cfg["workspace"] / "claude").mkdir(parents=True, exist_ok=True)
try:
    p = subprocess.run(cmd, input=json.dumps(msg, ensure_ascii=False) + "\n", capture_output=True,
                       text=True, cwd=cfg["workspace"] / "claude", env=env, timeout=240)
except subprocess.TimeoutExpired:
    print("超时（240 秒没有返回）")
    sys.exit(0)

got = False
deltas = 0
for line in p.stdout.splitlines():
    try:
        ev = json.loads(line)
    except json.JSONDecodeError:
        print("非 JSON 输出:", line[:300])
        continue
    if ev.get("type") == "stream_event":
        deltas += 1
    if ev.get("type") == "result":
        got = True
        print("result:", ev.get("subtype"), "| is_error:", ev.get("is_error"),
              "| 回答:", str(ev.get("result"))[:200])
        print("usage:", ev.get("usage"), "| 流式事件数:", deltas)
if not got:
    print("没有拿到 result。退出码:", p.returncode)
    print("stderr:", p.stderr[-1500:])
