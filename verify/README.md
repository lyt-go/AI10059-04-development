# 交班分段领取 · 浏览器核验脚本

`observe.mjs` 用 Playwright 驱动真实 Chromium，按题面场景做端到端核验并产出证据：

- `artifacts/observation-report.json`：全部断言与测量原始数据；
- `artifacts/浏览器观察报告.md`：人读报告（含首行可见时间、传输时序、保留范围、冲突对账）；
- `artifacts/01..09-*.png`：关键步骤截图；
- `artifacts/downloads/handover-jb-20261208.csv`：主管导出的 450 行交班清单。

## 运行

```bash
# 先启动后端与前端（两个终端）
cd /workspace/backend && ./run.sh
cd /workspace/frontend && npm ci && npm run dev

# 再运行核验
cd /workspace/verify
npm install            # 已安装可跳过
npx playwright install chromium
./run-verify.sh
```

脚本开头会调用 `POST http://127.0.0.1:8000/api/handover/reset` 把交班口径重置为
450 件初始状态；浏览器侧每次使用全新 Context，IndexedDB 互不污染。

## 本容器（arm64 / Debian 12 / 非 root）的浏览器依赖

Chromium 启动曾缺 `libnss3、libgbm1、libatk、libXcomposite` 等库。处理方式是
`apt-get download` 后 `dpkg-deb -x` 解包到 `verify/libs/root`，由 `run-verify.sh`
注入 `LD_LIBRARY_PATH`；中文截图字体用 `fonts-wqy-zenhei/microhei` 解包后复制到
`~/.fonts`（功能断言全部基于 DOM 文本，不依赖字体；无中文字体时截图里中文显示为方框，
不影响 46 项断言）。

## 后端状态机冒烟（不需要浏览器）

```bash
cd /workspace/backend && PYTHONPATH=/workspace/backend \
  .venv/bin/python /workspace/verify/api_smoke.py
```

直接调用 `HandoverStore` 验证：450/200/两窗口紧急件、一轮一窗、分块确认、
资格判定、两种顺序的迟到归档冲突、对账不变量与裁定。
