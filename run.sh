#!/bin/bash
# 启动 Mac 端讲解助手（Ctrl+C 退出）
cd "$(dirname "$0")"
[ -x .venv/bin/python ] || { echo "请先运行 ./setup.sh"; exit 1; }
if [ ! -x mac-capture/ipadcap ] || [ mac-capture/ipadcap.swift -nt mac-capture/ipadcap ]; then
  swiftc -O -swift-version 5 -o mac-capture/ipadcap mac-capture/ipadcap.swift || exit 1
fi
exec .venv/bin/python -m tutor
