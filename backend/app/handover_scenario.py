"""交班分段领取演练的确定性口径数据。

本次交班（SHIFT_ID）范围固定 450 件，与工作台「对话源管理」的 450 条对话来源
按序号一一对应（source_id == seq）。450 件切成两个可领取的数据窗口：

* W-FRONT 前窗：号段 0001–0200，共 200 件，恰好等于单台设备的本地保留上限；
* W-BACK  后窗：号段 0201–0450，共 250 件，超过设备保留上限，需要滚动领取，
  超出 200 件保留额度的行只能计入中心总量，不能成为可离线办理的行。

两个窗口都预置紧急件；一轮联机只允许绑定并领取一个窗口（见 handover_store）。
"""
from __future__ import annotations

from dataclasses import dataclass

SHIFT_DATE = "2026-12-08"
SHIFT_ID = f"JB-{SHIFT_DATE.replace('-', '')}"
SCOPE_TOTAL = 450
DEVICE_RETENTION_CAP = 200
CHUNK_SIZE = 25
ROUND_WINDOW_LIMIT = 1

# 两个窗口各自的紧急件序号（含号段边界，保证每窗都有紧急件）。
FRONT_URGENT_SEQS = (1, 6, 17, 33, 48, 64, 81, 97, 113, 129, 145, 161, 177, 193, 200)
BACK_URGENT_SEQS = (201, 214, 230, 246, 262, 278, 294, 310, 326, 342, 358, 374, 390, 406, 450)
URGENT_SEQS = set(FRONT_URGENT_SEQS) | set(BACK_URGENT_SEQS)

CHANNELS = ["门店柜台", "热线电话", "在线客服", "微信小程序", "APP", "短信通知"]
CATEGORIES = ["查询订单", "投诉建议", "账户问题", "退款申请", "功能咨询"]
OWNERS = ["王敏", "李强", "陈静", "赵磊", "周婷", "孙浩"]
CONCLUSIONS = ["已当场办结", "已登记并转后台", "已预约复联", "需补充材料"]


@dataclass(frozen=True)
class WindowSpec:
    window_id: str
    name: str
    seq_start: int
    seq_end: int
    blurb: str

    @property
    def total(self) -> int:
        return self.seq_end - self.seq_start + 1

    @property
    def urgent_count(self) -> int:
        return sum(self.seq_start <= s <= self.seq_end for s in URGENT_SEQS)


WINDOWS: list[WindowSpec] = [
    WindowSpec(
        "W-FRONT",
        "前窗",
        1,
        200,
        "前段号段 HB20261208-0001 ～ 0200，共 200 件，与设备本地保留上限持平，整窗可落盘后按原号登记。",
    ),
    WindowSpec(
        "W-BACK",
        "后窗",
        201,
        450,
        "后段号段 HB20261208-0201 ～ 0450，共 250 件；超出设备 200 件保留额度的行仍在中心，不得变成离线可办行。",
    ),
]
WINDOW_BY_ID = {w.window_id: w for w in WINDOWS}


def orig_no(seq: int) -> str:
    """交班清单上的原号：现场登记必须沿用该号，不得重新编号。"""
    return f"HB{SHIFT_DATE.replace('-', '')}-{seq:04d}"


def window_of_seq(seq: int) -> WindowSpec:
    for spec in WINDOWS:
        if spec.seq_start <= seq <= spec.seq_end:
            return spec
    raise ValueError(f"序号 {seq} 不在交班范围 1..{SCOPE_TOTAL} 内")


def _import_date(seq: int) -> str:
    day = 1 + (seq * 7) % 8
    return f"2026-12-0{day}" if day <= 9 else f"2026-12-{day:02d}"


def build_handover_items() -> list[dict]:
    """构造 450 条交班件（纯确定性，重复重置结果一致）。"""
    items: list[dict] = []
    for seq in range(1, SCOPE_TOTAL + 1):
        spec = window_of_seq(seq)
        urgent = seq in URGENT_SEQS
        category = CATEGORIES[seq % len(CATEGORIES)]
        channel = CHANNELS[seq % len(CHANNELS)]
        owner = OWNERS[seq % len(OWNERS)]
        no = orig_no(seq)
        if urgent:
            summary = f"【紧急】{category}升级件：{channel}渠道第 {seq} 号对话，要求当班给出处理口径"
            reason = "紧急件：客诉升级/有时限，需当班优先领取办理"
        else:
            summary = f"{category}常规件：{channel}渠道第 {seq} 号对话来源，等待门店坐席按原号办理"
            reason = ""
        items.append(
            {
                "orig_no": no,
                "seq": seq,
                "source_id": seq,
                "window_id": spec.window_id,
                "window_name": spec.name,
                "urgent": 1 if urgent else 0,
                "urgent_reason": reason,
                "category": category,
                "channel": channel,
                "owner": owner,
                "title": f"交班件 {no} · {category}",
                "summary": summary,
                "source_name": f"对话来源 {no}",
                "import_date": _import_date(seq),
                # 运行期状态（由 HandoverStore 维护，种子里全部在中心）。
                "state": "center",
                "seat_id": None,
                "round_id": None,
                "delivered_at": None,
                "registered_at": None,
                "register_payload": None,
                "archive_at": None,
                "archive_note": None,
                "conflict": 0,
                "follow_up_party": None,
                "follow_up_reason": None,
                "updated_at": None,
            }
        )
    return items


def conversation_source_rows() -> list[dict]:
    """把 450 个交班来源装成 conversation_source 模块的 450 条数据行。

    保持与通用资源接口一致的字段形状（id/status/pending/abnormal + LIST_FIELDS）。
    """
    rows: list[dict] = []
    for item in build_handover_items():
        seq = item["seq"]
        # 确定性状态分布：绝大多数已接入，少量暂停/已归档（不影响交班演练的初始口径）。
        if seq % 37 == 0:
            status, access = "已归档", "已归档"
            pending = False
        elif seq % 23 == 0:
            status, access = "暂停", "暂停接入"
            pending = True
        else:
            status, access = "已接入", "正常接入"
            pending = True
        rows.append(
            {
                "id": seq,
                "status": status,
                "pending": pending,
                "abnormal": bool(item["urgent"] and seq % 5 == 0),
                "来源名称": item["source_name"],
                "接入渠道": item["channel"],
                "数据格式": ["JSON", "CSV", "文本对话", "结构化日志"][seq % 4],
                "接入状态": access,
                "数据量": f"{1200 + (seq * 37) % 9000} 条",
                "最后导入": item["import_date"],
                "负责人": item["owner"],
                "创建时间": f"2026-09-{1 + seq % 28:02d}",
                # 额外的交班口径字段会随 JSON 记录保留，页面不展示也无妨。
                "交班原号": item["orig_no"],
                "所属窗口": item["window_name"],
                "紧急": "是" if item["urgent"] else "否",
            }
        )
    return rows
