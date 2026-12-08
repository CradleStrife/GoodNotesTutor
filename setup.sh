#!/bin/bash
# 一次性安装：Python 环境、编译截屏程序、检查 Claude Code、生成 iPad App 的 Xcode 工程
set -euo pipefail
cd "$(dirname "$0")"

echo "== 1/5 检查环境"
[[ "$(uname)" == "Darwin" ]] || { echo "需要在 macOS 上运行"; exit 1; }
PY=""
for c in python3.13 python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
    PY="$c"; break
  fi
done
[ -n "$PY" ] || { echo "需要 Python 3.11+：brew install python@3.12"; exit 1; }
echo "Python: $($PY --version)"
xcode-select -p >/dev/null 2>&1 || { echo "需要 Xcode 命令行工具：xcode-select --install"; exit 1; }

echo "== 2/5 Python 虚拟环境与依赖"
"$PY" -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

echo "== 3/5 编译 iPad USB 截屏程序"
swiftc -O -swift-version 5 -o mac-capture/ipadcap mac-capture/ipadcap.swift
echo "ok: mac-capture/ipadcap"

echo "== 4/5 检查 Claude Code CLI"
if command -v claude >/dev/null 2>&1; then
  echo "claude $(claude --version 2>/dev/null || true)"
  claude --help 2>/dev/null | grep -q -- "--effort" \
    || echo "提示：这个 claude 版本没有 --effort 参数，会改用环境变量 CLAUDE_CODE_EFFORT_LEVEL（建议运行 claude update）"
else
  echo "没找到 claude 命令。安装：curl -fsSL https://claude.ai/install.sh | bash"
  echo "安装后在终端运行一次 claude，按提示用你的 Claude 账号登录。"
fi

echo "== 5/5 生成 iPad App 的 Xcode 工程"
if ! command -v xcodegen >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then
    brew install xcodegen
  else
    echo "需要 XcodeGen（brew install xcodegen），或按 README 手动建工程"
  fi
fi
if command -v xcodegen >/dev/null 2>&1; then
  # 只在工程不存在或 project.yml 改过时才重新生成，避免冲掉你在 Xcode 里选好的 Team
  if [ ! -f ipad-app/GNTutor.xcodeproj/project.pbxproj ] || [ ipad-app/project.yml -nt ipad-app/GNTutor.xcodeproj/project.pbxproj ]; then
    (cd ipad-app && xcodegen generate)
  else
    echo "Xcode 工程已是最新，跳过生成（保留你在 Xcode 里选的 Team）"
  fi
fi

[ -f config.toml ] || cp config.example.toml config.toml
chmod +x run.sh
echo
echo "完成。下一步："
echo "  1) open ipad-app/GNTutor.xcodeproj  → 选 Team → 插上 iPad → ▶︎ 运行"
echo "  2) ./run.sh"
