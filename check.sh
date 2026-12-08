#!/bin/bash
# 一键自检：安装依赖 → 编译 Mac 截屏程序 → 编译 iPad App（不签名，只查编译错误）
#          → Python 自测 → 检测 iPad / GoodNotes PDF → 试调一次 Claude（含图片）
# 全部输出写到 workspace/check.log，Claude 会直接读这个文件来修问题。
cd "$(dirname "$0")"
mkdir -p workspace
LOG=workspace/check.log
PY=.venv/bin/python

{
echo "=== GoodNotes 讲解助手自检 $(date '+%F %T') ==="
sw_vers 2>&1 | tr '\n' ' '; echo; uname -m
echo; echo "--- [1] Xcode"
xcode-select -p 2>&1
xcodebuild -version 2>&1 | head -2

echo; echo "--- [2] setup.sh"
./setup.sh 2>&1 || echo "!!! setup.sh 失败（退出码 $?）"

echo; echo "--- [3] Python 自测"
[ -x "$PY" ] && "$PY" tests/test_core_parts.py 2>&1 | grep -v FutureWarning | grep -v "warnings.warn"

echo; echo "--- [4] iPad App 编译（不签名）"
if [ -d ipad-app/GNTutor.xcodeproj ]; then
  xcodebuild -project ipad-app/GNTutor.xcodeproj -target GNTutor -sdk iphoneos -configuration Debug \
    SYMROOT="$PWD/workspace/xcbuild" CODE_SIGNING_ALLOWED=NO build 2>&1 \
    | grep -E "error:|BUILD SUCCEEDED|BUILD FAILED|\*\* BUILD" | head -80
else
  echo "没有生成 Xcode 工程（XcodeGen 没装上？）"
fi

echo; echo "--- [5] USB 上的 iPad"
[ -x "$PY" ] && "$PY" -c "
import asyncio
from tutor.ipad_link import list_devices
try:
    ds = asyncio.run(list_devices())
    print([ (d['DeviceID'], d.get('Properties', {}).get('ConnectionType')) for d in ds ] or '没有检测到 iPad')
except Exception as e:
    print('usbmuxd 访问失败:', e)
" 2>&1
if [ -x mac-capture/ipadcap ]; then
  echo "ipadcap（首次会弹「终端想使用摄像头」，请允许）："
  (sleep 4; echo status; echo quit) | ./mac-capture/ipadcap 2>&1 | head -6
fi

echo; echo "--- [6] 课件 PDF（首次会弹「终端想访问…」的权限框，请允许）"
[ -x "$PY" ] && "$PY" -c "
from tutor.config import load
from tutor.pdf_index import PdfIndex, goodnotes_roots
cfg = load()
roots = (goodnotes_roots() if cfg['pdf']['scan_goodnotes'] else []) + cfg['pdf']['extra_roots']
print('扫描目录:', [str(r) for r in roots])
idx = PdfIndex(roots, cfg['workspace'] / 'index', print)
idx.build()
print('被 macOS 拒绝的目录数:', len(idx.denied), idx.denied[:5])
for d in list(idx.docs.values())[:20]:
    print('  -', d['title'][:60], f\"({len(d['pages'])} 页)\", '←', d['path'][-70:])
" 2>&1 | tail -30

echo; echo "--- [7] Claude Code"
CLAUDE_BIN=$(command -v claude || ls ~/.local/bin/claude 2>/dev/null)
if [ -n "$CLAUDE_BIN" ]; then
  "$CLAUDE_BIN" --version 2>&1
  echo "试调一次（App 实际用的参数 + 一张纯红色小图）："
  [ -x "$PY" ] && "$PY" tests/claude_smoke.py 2>&1 | tail -12
else
  echo "没找到 claude 命令（安装：curl -fsSL https://claude.ai/install.sh | bash，然后运行 claude 登录）"
fi

echo; echo "=== 自检结束 ==="
} 2>&1 | tee "$LOG"
echo
echo "日志已保存到 $LOG —— 回到对话里告诉 Claude「跑完了」即可。"
