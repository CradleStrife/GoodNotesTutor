"""配置加载：默认值 + 项目根目录下的 config.toml（可选）覆盖。"""

from __future__ import annotations

import copy
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DEFAULTS: dict = {
    "claude": {
        "bin": "claude",                 # Claude Code CLI，走你的订阅额度
        "model": "claude-opus-5-5",
        "effort": "xhigh",               # low | medium | high | xhigh | max（Claude Code 里的 "Extra" = xhigh）
        "use_subscription": True,        # True 时从子进程环境里去掉 ANTHROPIC_API_KEY，确保走订阅而不是 API 计费
        "max_context_tokens": 80_000,    # 单个会话上下文超过这个就自动开新会话（带摘要过去）
        "max_turns_per_session": 16,     # 单个会话轮数上限
        "extra_args": [],                # 额外传给 claude 的参数
    },
    "speech": {
        "engine": "edge",                # edge（微软神经网络语音，免费，需联网）| say（macOS 自带，离线）
        "voice": "zh-CN-XiaoxiaoNeural", # 也可以试 zh-CN-YunxiNeural / zh-CN-XiaoyiNeural
        "rate": "+8%",
        "say_voice": "Tingting",         # engine=say 或 edge 失败时用
        "speak_chat_answers": False,     # 打字追问的回答是否也朗读
    },
    "pdf": {
        "scan_goodnotes": True,          # 自动扫描 Mac 上 GoodNotes 的数据目录找原始 PDF
        # GoodNotes 的数据目录受 macOS 保护，常常读不到，所以默认也扫描这几个常见位置；可改成具体的课件文件夹
        "extra_roots": ["~/Downloads", "~/Documents", "~/Desktop"],
        "min_match_score": 0.18,
        "neighbor_pages": 2,             # 前后各带几页文字
        "page_char_limit": 1500,
    },
    "capture": {
        "max_dim": 1568,                 # 截图长边像素（再大 Claude 也会缩放，白花 token）
        "binary": "mac-capture/ipadcap",
    },
    "ipad": {
        "port": 7341,
        "wireless": True,                # USB 断开时自动改走同一热点 / Wi‑Fi（Bonjour）
    },
    "ui": {
        "language": "zh",                # zh | en
        "chat_on_top": True,
        "focus_on_popup": True,          # 讲解开始时把聊天框切到前台并获得键盘焦点
        "width": 440,
        "height": 680,
    },
    "workspace": "workspace",            # 所有会话/摘要都放在这个工作区里（相对项目根目录）
}


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load() -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    path = ROOT / "config.toml"
    if path.exists():
        with path.open("rb") as f:
            cfg = _merge(cfg, tomllib.load(f))
    ws = Path(cfg["workspace"]).expanduser()
    cfg["workspace"] = ws if ws.is_absolute() else ROOT / ws
    binary = Path(cfg["capture"]["binary"]).expanduser()
    cfg["capture"]["binary"] = binary if binary.is_absolute() else ROOT / binary
    cfg["pdf"]["extra_roots"] = [Path(p).expanduser() for p in cfg["pdf"]["extra_roots"]]
    return cfg
