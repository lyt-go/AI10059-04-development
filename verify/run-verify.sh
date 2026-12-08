#!/usr/bin/env bash
# 运行交班分段领取的真实浏览器核验（Playwright + Chromium）。
# 前置：后端 127.0.0.1:8000 与前端 127.0.0.1:5173 已启动（见 /workspace/README.md）。
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# 本容器是 arm64 Debian 12 且无 root，Chromium 缺少的系统库已用 apt 下载
# 并解包到 verify/libs/root；存在时通过 LD_LIBRARY_PATH 注入。
LIB_DIR="$SCRIPT_DIR/libs/root/usr/lib/aarch64-linux-gnu"
if [[ -d "$LIB_DIR" ]]; then
  export LD_LIBRARY_PATH="$LIB_DIR:$SCRIPT_DIR/libs/root/lib/aarch64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi

# 若尚未安装 Playwright 浏览器，尝试安装（需要网络）。
if ! node -e "require.resolve('playwright')" >/dev/null 2>&1; then
  npm install --no-audit --no-fund
fi
npx playwright install chromium >/dev/null 2>&1 || true

node observe.mjs
