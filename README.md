# 智能客服意图分类训练系统

对客服对话进行意图标注和分类模型训练，标注员标注用户意图和槽位信息，训练模型后上线实时意图分类服务，经运营复核后持续优化模型效果。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 对话源管理 | `conversation_source` | 对话来源 | 来源名称、接入渠道、数据格式 |
| 意图分类 | `intent_taxonomy` | 意图类别 | 类别编码、意图名称、父级类别 |
| 槽位定义 | `slot_define` | 槽位模板 | 槽位名称、槽位类型、取值约束 |
| 标注任务 | `annotation_task` | 标注批次 | 批次名称、对话数量、标注指南 |
| 标注审核 | `annotation_audit` | 审核复核记录 | 审核对象、审核人、合格率 |
| 训练语料 | `training_corpus` | 训练样本 | 样本ID、对话摘要、意图标签 |
| 模型注册 | `model_registry` | 模型版本 | 版本号、模型架构、训练数据量 |
| 训练管道 | `training_pipeline` | 训练任务 | 任务名称、模型类型、训练样本量 |
| 模型评估 | `model_evaluation` | 评估报告 | 评估模型、测试集、准确率 |
| 意图服务 | `intent_service` | 识别请求 | 请求编号、原始对话、识别结果 |
| 服务复核 | `service_review` | 复核复核记录 | 复核编号、关联请求、机识结果 |
| 反馈闭环 | `feedback_loop` | 反馈记录 | 请求编号、原始识别、用户反馈 |
| 意图看板 | `intent_dashboard` | 监控面板 | 看板名称、意图分类、识别量 |
| 规则配置 | `rule_config` | 业务规则 | 规则名称、适用意图、触发条件 |
| 告警通知 | `alert_notify` | 告警记录 | 告警级别、关联意图、告警内容 |
| 数据报告 | `data_report` | 分析报告 | 报告名称、覆盖周期、意图分布 |
| AB测试 | `model_ab_test` | 测试方案 | 方案名称、对照组模型、实验组模型 |
| 语料导出 | `corpus_export` | 导出任务 | 任务名称、导出范围、数据格式 |
| 系统设置 | `system_settings` | 系统参数 | 参数名称、参数值、参数说明 |
| 数据清理 | `data_cleanup` | 清理任务 | 任务名称、清理类型、数据范围 |

## 交班分段领取（断网后继续办理）

工作台新增独立路由 **`/handover`**（左侧导航「交班分段领取」），把本次交班的 450 件对话来源
组织成可领取的数据窗口，支持分段滚动领取、设备本地保留（上限 200 件）、按原号离线登记与
联网回写、冲突跟进方判定和主管导出对账。实现落在：

- 后端口径与状态机：`backend/app/handover_scenario.py`（确定性 450 件/两窗口数据）、
  `backend/app/handover_store.py`（SQLite：轮次、分块确认、交付租赁、登记回写、迟到归档冲突）、
  `backend/app/routers/handover.py`（`/api/handover/*`）。
- 前端：`frontend/src/views/HandoverView.vue`、`frontend/src/api/handover.ts`、
  `frontend/src/handover/device-db.ts`（IndexedDB 保留区 + 待回写 outbox + 领取断点）。
- `backend/app/seed.py` 已把 `conversation_source` 种子扩充为 **450 条**确定性对话来源，
  与交班件按序号一一对应（原号 `HB20261208-0001` … `HB20261208-0450`）。

本次交班口径（`SHIFT_ID=JB-20261208`）：

| 口径 | 数值 | 说明 |
| --- | --- | --- |
| 交班范围 | 450 件 | 中心总量始终 450，含未到设备的行 |
| 设备保留上限 | 200 件/席位 | IndexedDB `items` 硬上限，超额行不得成为离线可办行 |
| 前窗 `W-FRONT` | 0001–0200，200 件，紧急 15 件 | 8 个分块 × 25，恰好装满设备 |
| 后窗 `W-BACK` | 0201–0450，250 件，紧急 15 件 | 10 个分块；超出 200 的 50 件留在中心 |
| 联机轮次 | 一轮只绑一个窗口 | 同席位有未结束轮次时领取另一窗口返回 409 `ONE_WINDOW_PER_ROUND` |

关键协议与业务规则：

1. `POST /api/handover/rounds` 开轮（绑定唯一窗口）→ `GET /api/handover/windows/{wid}/chunks?round_id=&chunk_index=`
   逐块取数 → 前端写入 IndexedDB 后 `POST /api/handover/ack` 逐块确认；**只有被持久化的原号**
   才把件状态从 `center` 推进到 `delivered`，请求发出不等于整窗到达。
2. 中断后凭轮次/断点从首个未确认块恢复（分块与确认均幂等）；页面刷新也能从 IndexedDB checkpoint 恢复。
3. 首批分块落盘后即可在「现场席位办理台」输入交班原号登记；断网时登记进 IndexedDB outbox，
   恢复联机（或点「立即回写」）后 `POST /api/handover/writeback` 回写交班清单。
4. 资格判定：仍在中心 → `center`；已交付 → `seat:<席位>`（仅租赁席位可登记）；
   现场已登记/中心归档后的下一步处置权在中心。
5. 现场已登记后中心收到迟到归档（`POST /api/handover/items/{orig_no}/late-archive`），
   或归档先于回写到达，回写都会把件置为 `conflict` 并给出 `follow_up_party=center`
   （「需中心跟进」）；主管可在 `/conflicts/{orig_no}/resolve` 裁定以哪一方为准。
6. `GET /api/handover/reconcile` 给主管对账：`center_total=export_rows=page_rows=450`、
   每席位保留 ≤200、未到设备行 `offline_processable=false`；`GET /api/handover/export`
   导出 450 行 CSV（含状态、资格方、交付席位、登记/归档时间、冲突与跟进方）。
7. `POST /api/handover/reset` 可把演练口径重置为初始 450 件。

真实浏览器核验（Playwright Chromium，46 项断言全过，含首行可见时间、分块传输时序、
中断恢复、IndexedDB 保留范围、断网 outbox、冲突与 CSV 对账）见
[`verify/artifacts/浏览器观察报告.md`](verify/artifacts/浏览器观察报告.md)，
复现方式见 [`verify/README.md`](verify/README.md)。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 工作台使用

分类器在本机用带标签的反馈样本构建 TF-IDF 向量，按余弦相似度寻找邻近样本。样本不足或类别分数接近时转人工复核，复核记录会进入后续预测。无需模型密钥。
