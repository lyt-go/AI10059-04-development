"""交班分段领取 / 断网办理接口。

路由统一挂在 /api/handover 下，并在 main.py 中先于通用 /api/{module} 路由注册，
避免 "scope" 等固定段被动态模块路由吞掉。
"""
from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.handover_scenario import SCOPE_TOTAL, SHIFT_ID
from app.handover_store import FOLLOW_CENTER, handover_store

router = APIRouter(prefix="/api/handover", tags=["交班分段领取"])


# ------------------------------------------------------------------ models
class RoundCreate(BaseModel):
    seat_id: str = Field(default="SEAT-STORE-01", min_length=1)
    window_id: str


class AckPayload(BaseModel):
    round_id: str
    chunk_index: int = Field(ge=0)
    persisted_nos: list[str] = Field(default_factory=list)
    received_nos: list[str] = Field(default_factory=list)


class RegisterResult(BaseModel):
    conclusion: str = ""
    note: str = ""
    operator: str | None = None
    offline: bool = False


class RegisterPayload(BaseModel):
    seat_id: str = Field(default="SEAT-STORE-01", min_length=1)
    orig_no: str
    result: RegisterResult
    client_ts: str | None = None


class WritebackEntry(BaseModel):
    orig_no: str
    result: RegisterResult
    client_ts: str | None = None


class WritebackPayload(BaseModel):
    seat_id: str = Field(default="SEAT-STORE-01", min_length=1)
    results: list[WritebackEntry]


class ArchivePayload(BaseModel):
    note: str | None = None
    operator: str | None = "中心值班"


class ResolvePayload(BaseModel):
    decision: str
    note: str | None = None
    operator: str | None = "主管"


class ResetPayload(BaseModel):
    confirm: bool = True


def _seat(x_seat_id: str | None, seat_id: str | None, body_seat: str | None = None) -> str:
    return (body_seat or seat_id or x_seat_id or "SEAT-STORE-01").strip()


def _error(status: int, code: str, message: str, **extra: Any) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


# ------------------------------------------------------------------ read
@router.get("/scope")
def scope(
    x_seat_id: str | None = Header(default=None),
    seat_id: str | None = Query(default=None),
) -> dict[str, Any]:
    return handover_store.scope(_seat(x_seat_id, seat_id))


@router.get("/windows")
def windows(x_seat_id: str | None = Header(default=None), seat_id: str | None = Query(default=None)) -> dict[str, Any]:
    return {"windows": handover_store.windows_summary(_seat(x_seat_id, seat_id))}


@router.get("/items")
def list_items(
    window_id: str | None = None,
    state: str | None = None,
    urgent: bool | None = None,
    follow_up: str | None = None,
    keyword: str | None = None,
    seat_id: str | None = None,
    page: int = Query(default=1, ge=1),
    size: int = Query(default=200, ge=1, le=1000),
) -> dict[str, Any]:
    items, total = handover_store.list_items(
        window_id=window_id, state=state, urgent=urgent, follow_up=follow_up,
        keyword=keyword, seat_id=seat_id, page=page, size=size,
    )
    return {"items": items, "total": total, "page": page, "size": size}


@router.get("/items/{orig_no}")
def get_item(orig_no: str) -> dict[str, Any]:
    item = handover_store.get_item(orig_no)
    if item is None:
        raise _error(404, "NOT_FOUND", f"交班原号 {orig_no} 不存在")
    return item


@router.get("/rounds/{round_id}/progress")
def round_progress(round_id: str) -> dict[str, Any]:
    try:
        return handover_store.round_progress(round_id)
    except KeyError:
        raise _error(404, "ROUND_NOT_FOUND", f"联机轮次 {round_id} 不存在")


@router.get("/windows/{window_id}/chunks")
def get_chunk(
    window_id: str,
    round_id: str = Query(...),
    chunk_index: int = Query(ge=0),
) -> dict[str, Any]:
    try:
        chunk = handover_store.chunk_payload(window_id, round_id, chunk_index)
    except PermissionError:
        raise _error(409, "ROUND_WINDOW_MISMATCH", "该联机轮次绑定的是另一个窗口，一轮联机只能领取一个窗口")
    if chunk is None:
        raise _error(404, "CHUNK_NOT_FOUND", "分块不存在（轮次或块序号无效）")
    return chunk


@router.get("/events")
def events(limit: int = Query(default=80, ge=1, le=500)) -> dict[str, Any]:
    return {"events": handover_store.events(limit)}


@router.get("/reconcile")
def reconcile() -> dict[str, Any]:
    return handover_store.reconcile()


@router.get("/export")
def export_handover() -> StreamingResponse:
    """主管按本次交班口径核对的导出：450 行全量，含交付/资格/跟进方。"""
    items = handover_store.all_items()
    output = io.StringIO()
    output.write("﻿")
    writer = csv.writer(output, lineterminator="\n")
    header = [
        "交班原号", "序号", "所属窗口", "是否紧急", "业务类别", "接入渠道", "事项摘要",
        "中心状态", "哪一方有资格办理", "交付席位", "交付时间",
        "现场登记结论", "登记备注", "登记人", "登记时间",
        "中心归档时间", "归档说明", "冲突标记", "需跟进方", "跟进说明",
    ]
    writer.writerow(header)
    state_label = {
        "center": "仍在中心",
        "delivered": "已交付到设备",
        "field_registered": "现场已登记",
        "archived": "中心已归档",
        "conflict": "冲突待跟进",
    }
    for it in items:
        result = it.get("register_result") or {}
        eligible = it.get("eligible_party") or handover_store.eligible_party(it)
        eligible_label = {"center": "中心", "field": "现场席位"}.get(eligible, eligible)
        if eligible.startswith("seat:"):
            eligible_label = f"现场席位 {eligible.split(':', 1)[1]}"
        writer.writerow([
            it["orig_no"], it["seq"], it["window_name"], "是" if it["urgent"] else "否",
            it["category"], it["channel"], it["summary"],
            state_label.get(it["state"], it["state"]), eligible_label,
            it.get("seat_id") or "", it.get("delivered_at") or "",
            result.get("conclusion", ""), result.get("note", ""), result.get("operator", ""),
            it.get("registered_at") or "", it.get("archive_at") or "", it.get("archive_note") or "",
            "是" if it.get("conflict") else "否",
            {"center": "中心", "field": "现场席位"}.get(it.get("follow_up_party") or "", it.get("follow_up_party") or ""),
            it.get("follow_up_reason") or "",
        ])
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="handover-{SHIFT_ID}.csv"'},
    )


# ------------------------------------------------------------------ actions
@router.post("/rounds", status_code=201)
def create_round(payload: RoundCreate) -> dict[str, Any]:
    round_row, error = handover_store.create_round(payload.seat_id.strip(), payload.window_id)
    if error is not None:
        raise _error(409, error["code"], error["message"], active_round=error.get("active_round"))
    progress = handover_store.round_progress(round_row["round_id"])
    return {"ok": True, "round": round_row, "progress": progress}


@router.post("/rounds/{round_id}/end")
def end_round(round_id: str, note: str | None = Query(default=None)) -> dict[str, Any]:
    row = handover_store.end_round(round_id, note=note)
    if row is None:
        raise _error(404, "ROUND_NOT_FOUND", f"联机轮次 {round_id} 不存在")
    return {"ok": True, "round": row}


@router.post("/ack")
def acknowledge(payload: AckPayload) -> dict[str, Any]:
    try:
        return handover_store.acknowledge_chunk(
            payload.round_id, payload.chunk_index, payload.persisted_nos, payload.received_nos
        )
    except KeyError:
        raise _error(404, "ROUND_NOT_FOUND", f"联机轮次 {payload.round_id} 不存在")
    except ValueError:
        raise _error(422, "CHUNK_OUT_OF_RANGE", "分块序号超出窗口范围")


@router.post("/register")
def register(payload: RegisterPayload) -> dict[str, Any]:
    item, outcome = handover_store.register_result(
        seat_id=payload.seat_id.strip(),
        orig_no=payload.orig_no.strip(),
        result=payload.result.model_dump(),
        client_ts=payload.client_ts,
    )
    if item is None:
        raise _error(404, outcome.get("code", "NOT_FOUND"), outcome.get("message", "交班件不存在"))
    if not outcome.get("ok"):
        raise _error(409, outcome.get("code", "REGISTER_DENIED"), outcome.get("message", "登记被拒绝"),
                     eligible_party=outcome.get("eligible_party"))
    return outcome


@router.post("/writeback")
def writeback(payload: WritebackPayload) -> dict[str, Any]:
    if not payload.results:
        raise _error(422, "EMPTY_BATCH", "回写批次不能为空")
    return handover_store.writeback_batch(
        payload.seat_id.strip(), [e.model_dump() for e in payload.results]
    )


@router.post("/items/{orig_no}/late-archive")
def late_archive(orig_no: str, payload: ArchivePayload) -> dict[str, Any]:
    item, message = handover_store.late_archive(orig_no.strip(), payload.note, payload.operator or "中心值班")
    if item is None:
        raise _error(404, "NOT_FOUND", message)
    return {"ok": True, "message": message, "item": item}


@router.post("/conflicts/{orig_no}/resolve")
def resolve_conflict(orig_no: str, payload: ResolvePayload) -> dict[str, Any]:
    item, message = handover_store.resolve_conflict(
        orig_no.strip(), payload.decision, payload.note, payload.operator or "主管"
    )
    if item is None:
        raise _error(404, "NOT_FOUND", message)
    if payload.decision not in ("accept_field", "accept_archive"):
        raise _error(422, "BAD_DECISION", "decision 仅支持 accept_field / accept_archive")
    return {"ok": True, "message": message, "item": item}


@router.post("/reset")
def reset_scenario(payload: ResetPayload | None = None) -> dict[str, Any]:
    counts = handover_store.reset()
    return {"ok": True, "message": f"交班演练口径已重置：{SCOPE_TOTAL} 件、2 个窗口", **counts}
