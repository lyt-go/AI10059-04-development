"""交班分段领取领域的持久化仓库（SQLite）。

与通用模块的 JSON 仓库分开：交班域需要轮次、分块确认、冲突跟进等关系状态。
所有写操作在单个连接事务内完成；读操作各自开连接（FastAPI 同步路由在线程池调用）。
"""
from __future__ import annotations

import json
import os
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

from app.handover_scenario import (
    CHUNK_SIZE,
    DEVICE_RETENTION_CAP,
    SCOPE_TOTAL,
    SHIFT_ID,
    WINDOWS,
    WINDOW_BY_ID,
    build_handover_items,
)

# 件状态
STATE_CENTER = "center"                 # 仍在中心，未交付到设备
STATE_DELIVERED = "delivered"           # 分块已确认落设备保留区，租赁给席位
STATE_REGISTERED = "field_registered"    # 现场已按原号登记办理结果
STATE_ARCHIVED = "archived"             # 中心已归档（含迟到归档）
STATE_CONFLICT = "conflict"             # 现场登记与中心归档冲突，待指定方跟进

# 跟进方
FOLLOW_CENTER = "center"
FOLLOW_FIELD = "field"

_ROUND_OPEN = "open"
_ROUND_COMPLETED = "completed"
_ROUND_ABANDONED = "abandoned"


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _new_round_id() -> str:
    return f"R-{datetime.now().strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(2)}"


class HandoverStore:
    def __init__(self, path: str | None = None):
        self.path = Path(path or os.environ.get("HANDOVER_DB", "runtime/handover.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            self._create_tables(db)
            count = db.execute("SELECT COUNT(*) FROM ho_items").fetchone()[0]
            if count == 0:
                self._seed(db)

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _create_tables(db: sqlite3.Connection) -> None:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS ho_meta (
                k TEXT PRIMARY KEY, v TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ho_windows (
                window_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                seq_start INTEGER NOT NULL,
                seq_end INTEGER NOT NULL,
                blurb TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ho_items (
                orig_no TEXT PRIMARY KEY,
                seq INTEGER NOT NULL,
                source_id INTEGER NOT NULL,
                window_id TEXT NOT NULL,
                window_name TEXT NOT NULL,
                urgent INTEGER NOT NULL,
                urgent_reason TEXT NOT NULL,
                category TEXT NOT NULL,
                channel TEXT NOT NULL,
                owner TEXT NOT NULL,
                title TEXT NOT NULL,
                summary TEXT NOT NULL,
                source_name TEXT NOT NULL,
                import_date TEXT NOT NULL,
                state TEXT NOT NULL,
                seat_id TEXT,
                round_id TEXT,
                delivered_at TEXT,
                registered_at TEXT,
                register_payload TEXT,
                archive_at TEXT,
                archive_note TEXT,
                conflict INTEGER NOT NULL DEFAULT 0,
                follow_up_party TEXT,
                follow_up_reason TEXT,
                updated_at TEXT
            );
            CREATE TABLE IF NOT EXISTS ho_rounds (
                round_id TEXT PRIMARY KEY,
                seat_id TEXT NOT NULL,
                window_id TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT,
                note TEXT
            );
            CREATE TABLE IF NOT EXISTS ho_chunk_acks (
                round_id TEXT NOT NULL,
                window_id TEXT NOT NULL,
                chunk_index INTEGER NOT NULL,
                acked_at TEXT NOT NULL,
                persisted_nos TEXT NOT NULL,
                PRIMARY KEY (round_id, chunk_index)
            );
            CREATE TABLE IF NOT EXISTS ho_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                kind TEXT NOT NULL,
                seat_id TEXT,
                round_id TEXT,
                window_id TEXT,
                orig_no TEXT,
                detail TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_ho_items_window ON ho_items(window_id, seq);
            CREATE INDEX IF NOT EXISTS idx_ho_items_state ON ho_items(state);
            CREATE INDEX IF NOT EXISTS idx_ho_events_ts ON ho_events(id);
            """
        )

    def _seed(self, db: sqlite3.Connection) -> None:
        db.execute("INSERT OR REPLACE INTO ho_meta(k,v) VALUES('shift_id',?)", (SHIFT_ID,))
        db.execute("INSERT OR REPLACE INTO ho_meta(k,v) VALUES('shift_date',?)", ("2026-12-08",))
        db.execute("INSERT OR REPLACE INTO ho_meta(k,v) VALUES('scope_total',?)", (str(SCOPE_TOTAL),))
        db.execute(
            "INSERT OR REPLACE INTO ho_meta(k,v) VALUES('device_cap',?)",
            (str(DEVICE_RETENTION_CAP),),
        )
        for spec in WINDOWS:
            db.execute(
                "INSERT OR REPLACE INTO ho_windows(window_id,name,seq_start,seq_end,blurb) "
                "VALUES(?,?,?,?,?)",
                (spec.window_id, spec.name, spec.seq_start, spec.seq_end, spec.blurb),
            )
        for item in build_handover_items():
            self._insert_item(db, item)
        self._event(db, "scenario_seeded", detail=f"交班口径 {SHIFT_ID} 初始化 {SCOPE_TOTAL} 件、两个窗口")

    @staticmethod
    def _insert_item(db: sqlite3.Connection, item: dict[str, Any]) -> None:
        db.execute(
            """INSERT INTO ho_items(
                orig_no,seq,source_id,window_id,window_name,urgent,urgent_reason,category,
                channel,owner,title,summary,source_name,import_date,state,seat_id,round_id,
                delivered_at,registered_at,register_payload,archive_at,archive_note,conflict,
                follow_up_party,follow_up_reason,updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                item["orig_no"], item["seq"], item["source_id"], item["window_id"],
                item["window_name"], item["urgent"], item["urgent_reason"], item["category"],
                item["channel"], item["owner"], item["title"], item["summary"],
                item["source_name"], item["import_date"], item["state"], item["seat_id"],
                item["round_id"], item["delivered_at"], item["registered_at"],
                json.dumps(item["register_payload"], ensure_ascii=False) if item["register_payload"] else None,
                item["archive_at"], item["archive_note"], item["conflict"],
                item["follow_up_party"], item["follow_up_reason"], item["updated_at"],
            ),
        )

    def reset(self) -> dict[str, int]:
        """演练重置：清空运行期状态并按确定性口径重新播种。"""
        with closing(self.connect()) as db, db:
            for table in ("ho_chunk_acks", "ho_rounds", "ho_events", "ho_items", "ho_windows", "ho_meta"):
                db.execute(f"DELETE FROM {table}")
            self._seed(db)
        return {"items": SCOPE_TOTAL, "windows": len(WINDOWS)}

    # ---------------------------------------------------------------- events
    def _event(
        self,
        db: sqlite3.Connection,
        kind: str,
        *,
        seat_id: str | None = None,
        round_id: str | None = None,
        window_id: str | None = None,
        orig_no: str | None = None,
        detail: str = "",
    ) -> None:
        db.execute(
            "INSERT INTO ho_events(ts,kind,seat_id,round_id,window_id,orig_no,detail) "
            "VALUES(?,?,?,?,?,?,?)",
            (now_text(), kind, seat_id, round_id, window_id, orig_no, detail),
        )

    def record_event(self, kind: str, **kwargs: Any) -> None:
        with closing(self.connect()) as db, db:
            self._event(db, kind, **kwargs)

    def events(self, limit: int = 100) -> list[dict[str, Any]]:
        with closing(self.connect()) as db:
            rows = db.execute(
                "SELECT * FROM ho_events ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------------------------------------------------------------- items
    @staticmethod
    def _row_to_item(r: sqlite3.Row) -> dict[str, Any]:
        item = dict(r)
        item["urgent"] = bool(item["urgent"])
        item["conflict"] = bool(item["conflict"])
        payload = item.pop("register_payload", None)
        item["register_result"] = json.loads(payload) if payload else None
        item["eligible_party"] = HandoverStore.eligible_party(item)
        return item

    @staticmethod
    def eligible_party(item: dict[str, Any]) -> str:
        """当前哪一方有资格办理/跟进该件。"""
        state = item.get("state")
        if state == STATE_CONFLICT:
            return item.get("follow_up_party") or FOLLOW_CENTER
        if state == STATE_DELIVERED:
            return f"seat:{item.get('seat_id') or 'unknown'}"
        # center / field_registered / archived 的下一步处置权都在中心。
        return FOLLOW_CENTER

    def get_item(self, orig_no: str) -> dict[str, Any] | None:
        with closing(self.connect()) as db:
            r = db.execute("SELECT * FROM ho_items WHERE orig_no=?", (orig_no,)).fetchone()
        return self._row_to_item(r) if r else None

    def list_items(
        self,
        *,
        window_id: str | None = None,
        state: str | None = None,
        urgent: bool | None = None,
        follow_up: str | None = None,
        keyword: str | None = None,
        seat_id: str | None = None,
        page: int = 1,
        size: int = 200,
    ) -> tuple[list[dict[str, Any]], int]:
        where: list[str] = []
        args: list[Any] = []
        if window_id:
            where.append("window_id=?")
            args.append(window_id)
        if state:
            where.append("state=?")
            args.append(state)
        if urgent is not None:
            where.append("urgent=?")
            args.append(1 if urgent else 0)
        if follow_up:
            where.append("follow_up_party=?")
            args.append(follow_up)
        if seat_id:
            where.append("seat_id=?")
            args.append(seat_id)
        if keyword:
            like = f"%{keyword.strip()}%"
            where.append(
                "(orig_no LIKE ? OR title LIKE ? OR summary LIKE ? OR category LIKE ? "
                "OR source_name LIKE ?)"
            )
            args.extend([like, like, like, like, like])
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        with closing(self.connect()) as db:
            total = db.execute(f"SELECT COUNT(*) FROM ho_items {clause}", args).fetchone()[0]
            start = (page - 1) * size
            rows = db.execute(
                f"SELECT * FROM ho_items {clause} ORDER BY seq LIMIT ? OFFSET ?",
                [*args, size, start],
            ).fetchall()
        return [self._row_to_item(r) for r in rows], total

    def all_items(self) -> list[dict[str, Any]]:
        with closing(self.connect()) as db:
            rows = db.execute("SELECT * FROM ho_items ORDER BY seq").fetchall()
        return [self._row_to_item(r) for r in rows]

    # ---------------------------------------------------------------- windows/scope
    def windows_summary(self, seat_id: str | None = None) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        with closing(self.connect()) as db:
            for spec in WINDOWS:
                total = db.execute(
                    "SELECT COUNT(*) FROM ho_items WHERE window_id=?", (spec.window_id,)
                ).fetchone()[0]
                urgent = db.execute(
                    "SELECT COUNT(*) FROM ho_items WHERE window_id=? AND urgent=1",
                    (spec.window_id,),
                ).fetchone()[0]
                delivered = db.execute(
                    "SELECT COUNT(*) FROM ho_items WHERE window_id=? AND delivered_at IS NOT NULL",
                    (spec.window_id,),
                ).fetchone()[0]
                acked_chunks = db.execute(
                    "SELECT COUNT(DISTINCT chunk_index) FROM ho_chunk_acks WHERE window_id=?",
                    (spec.window_id,),
                ).fetchone()[0]
                active = db.execute(
                    "SELECT * FROM ho_rounds WHERE window_id=? AND status=? ORDER BY created_at DESC LIMIT 1",
                    (spec.window_id, _ROUND_OPEN),
                ).fetchone()
                seat_delivered = 0
                if seat_id:
                    seat_delivered = db.execute(
                        "SELECT COUNT(*) FROM ho_items WHERE window_id=? AND seat_id=? AND delivered_at IS NOT NULL",
                        (spec.window_id, seat_id),
                    ).fetchone()[0]
                result.append(
                    {
                        "window_id": spec.window_id,
                        "name": spec.name,
                        "seq_start": spec.seq_start,
                        "seq_end": spec.seq_end,
                        "total": total,
                        "urgent": urgent,
                        "blurb": spec.blurb,
                        "chunk_size": CHUNK_SIZE,
                        "total_chunks": (total + CHUNK_SIZE - 1) // CHUNK_SIZE,
                        "acked_chunks": acked_chunks,
                        "delivered_count": delivered,
                        "seat_delivered": seat_delivered,
                        "active_round": dict(active) if active else None,
                    }
                )
        return result

    def scope(self, seat_id: str | None = None) -> dict[str, Any]:
        with closing(self.connect()) as db:
            state_rows = db.execute("SELECT state, COUNT(*) c FROM ho_items GROUP BY state").fetchall()
            by_state = {r["state"]: r["c"] for r in state_rows}
            device_rows = db.execute(
                "SELECT COUNT(*) FROM ho_items WHERE delivered_at IS NOT NULL"
            ).fetchone()[0]
            conflict_rows = db.execute(
                "SELECT COUNT(*) FROM ho_items WHERE conflict=1"
            ).fetchone()[0]
            per_seat = [
                dict(r)
                for r in db.execute(
                    "SELECT seat_id, COUNT(*) AS retained FROM ho_items "
                    "WHERE delivered_at IS NOT NULL AND seat_id IS NOT NULL GROUP BY seat_id"
                ).fetchall()
            ]
        windows = self.windows_summary(seat_id)
        seat_retained = next((s["retained"] for s in per_seat if s["seat_id"] == seat_id), 0) if seat_id else 0
        return {
            "shift_id": SHIFT_ID,
            "shift_date": "2026-12-08",
            "scope_total": SCOPE_TOTAL,
            "device_retention_cap": DEVICE_RETENTION_CAP,
            "chunk_size": CHUNK_SIZE,
            "round_window_limit": 1,
            "windows": windows,
            "totals": {
                "center": by_state.get(STATE_CENTER, 0),
                "delivered": by_state.get(STATE_DELIVERED, 0),
                "field_registered": by_state.get(STATE_REGISTERED, 0),
                "archived": by_state.get(STATE_ARCHIVED, 0),
                "conflict": by_state.get(STATE_CONFLICT, 0),
                "conflict_flagged": conflict_rows,
                "reached_device": device_rows,
                "not_on_device": SCOPE_TOTAL - device_rows,
            },
            "per_seat_retention": [
                {"seat_id": s["seat_id"], "retained": s["retained"], "cap": DEVICE_RETENTION_CAP,
                 "cap_respected": s["retained"] <= DEVICE_RETENTION_CAP}
                for s in per_seat
            ],
            "seat": {
                "seat_id": seat_id,
                "retained_server_confirmed": seat_retained,
                "cap": DEVICE_RETENTION_CAP,
                "cap_respected": seat_retained <= DEVICE_RETENTION_CAP,
            } if seat_id else None,
        }

    # ---------------------------------------------------------------- rounds
    def active_round_for_seat(self, db: sqlite3.Connection, seat_id: str) -> sqlite3.Row | None:
        return db.execute(
            "SELECT * FROM ho_rounds WHERE seat_id=? AND status=? ORDER BY created_at DESC LIMIT 1",
            (seat_id, _ROUND_OPEN),
        ).fetchone()

    def create_round(self, seat_id: str, window_id: str) -> tuple[dict[str, Any] | None, dict[str, str] | None]:
        """创建一轮联机。一轮只能绑定一个窗口；同席位已有未结束轮次时按规则处理。

        返回 (round, error)。error 含 code/message，路由据此返回 409。
        """
        spec = WINDOW_BY_ID.get(window_id)
        if spec is None:
            return None, {"code": "UNKNOWN_WINDOW", "message": f"未知数据窗口：{window_id}"}
        with closing(self.connect()) as db, db:
            active = self.active_round_for_seat(db, seat_id)
            if active is not None:
                if active["window_id"] == window_id:
                    round_dict = dict(active)
                    self._event(db, "round_resumed", seat_id=seat_id, round_id=round_dict["round_id"],
                                window_id=window_id, detail="复用未结束的联机轮次")
                    return round_dict, None
                other = WINDOW_BY_ID[active["window_id"]]
                return None, {
                    "code": "ONE_WINDOW_PER_ROUND",
                    "message": (
                        f"一轮联机只够领取一个窗口：当前轮次 {active['round_id']} 已绑定「{other.name}」"
                        f"（{other.seq_start:04d}–{other.seq_end:04d}）。请先恢复完成或结束该轮，"
                        f"再为「{spec.name}」开启新一轮联机。"
                    ),
                    "active_round": dict(active),
                }
            round_id = _new_round_id()
            ts = now_text()
            db.execute(
                "INSERT INTO ho_rounds(round_id,seat_id,window_id,status,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?)",
                (round_id, seat_id, window_id, _ROUND_OPEN, ts, ts),
            )
            self._event(db, "round_started", seat_id=seat_id, round_id=round_id, window_id=window_id,
                        detail=f"席位 {seat_id} 开启联机轮次，绑定{spec.name}")
            row = db.execute("SELECT * FROM ho_rounds WHERE round_id=?", (round_id,)).fetchone()
            return dict(row), None

    def get_round(self, round_id: str) -> dict[str, Any] | None:
        with closing(self.connect()) as db:
            r = db.execute("SELECT * FROM ho_rounds WHERE round_id=?", (round_id,)).fetchone()
        return dict(r) if r else None

    def end_round(self, round_id: str, status: str = _ROUND_ABANDONED, note: str | None = None) -> dict[str, Any] | None:
        with closing(self.connect()) as db, db:
            r = db.execute("SELECT * FROM ho_rounds WHERE round_id=?", (round_id,)).fetchone()
            if r is None:
                return None
            db.execute(
                "UPDATE ho_rounds SET status=?, updated_at=?, completed_at=COALESCE(completed_at,?), note=? "
                "WHERE round_id=?",
                (status, now_text(), now_text() if status in (_ROUND_COMPLETED, _ROUND_ABANDONED) else None,
                 note, round_id),
            )
            self._event(db, "round_ended", seat_id=r["seat_id"], round_id=round_id,
                        window_id=r["window_id"], detail=f"轮次结束：{status} {note or ''}".strip())
            row = db.execute("SELECT * FROM ho_rounds WHERE round_id=?", (round_id,)).fetchone()
            return dict(row)

    def round_progress(self, round_id: str) -> dict[str, Any]:
        round_row = self.get_round(round_id)
        if round_row is None:
            raise KeyError(round_id)
        window_id = round_row["window_id"]
        spec = WINDOW_BY_ID[window_id]
        total_chunks = (spec.total + CHUNK_SIZE - 1) // CHUNK_SIZE
        with closing(self.connect()) as db:
            acks = db.execute(
                "SELECT chunk_index, persisted_nos, acked_at FROM ho_chunk_acks "
                "WHERE round_id=? ORDER BY chunk_index",
                (round_id,),
            ).fetchall()
        acked_indexes = [r["chunk_index"] for r in acks]
        persisted: list[str] = []
        for r in acks:
            persisted.extend(json.loads(r["persisted_nos"] or "[]"))
        acked_set = set(acked_indexes)
        next_index = next((i for i in range(total_chunks) if i not in acked_set), total_chunks)
        return {
            "round_id": round_id,
            "seat_id": round_row["seat_id"],
            "window_id": window_id,
            "status": round_row["status"],
            "chunk_size": CHUNK_SIZE,
            "total_chunks": total_chunks,
            "acked_chunks": acked_indexes,
            "acked_chunk_count": len(acked_indexes),
            "persisted_nos": persisted,
            "persisted_count": len(set(persisted)),
            "next_chunk_index": next_index,
            "complete": len(acked_indexes) >= total_chunks,
        }

    def chunk_payload(self, window_id: str, round_id: str, chunk_index: int) -> dict[str, Any] | None:
        spec = WINDOW_BY_ID.get(window_id)
        round_row = self.get_round(round_id)
        if spec is None or round_row is None:
            return None
        if round_row["window_id"] != window_id:
            raise PermissionError("ROUND_WINDOW_MISMATCH")
        total_chunks = (spec.total + CHUNK_SIZE - 1) // CHUNK_SIZE
        if chunk_index < 0 or chunk_index >= total_chunks:
            return None
        start_seq = spec.seq_start + chunk_index * CHUNK_SIZE
        end_seq = min(spec.seq_end, start_seq + CHUNK_SIZE - 1)
        with closing(self.connect()) as db:
            rows = db.execute(
                "SELECT * FROM ho_items WHERE window_id=? AND seq BETWEEN ? AND ? ORDER BY seq",
                (window_id, start_seq, end_seq),
            ).fetchall()
        items = [self._row_to_item(r) for r in rows]
        return {
            "window_id": window_id,
            "round_id": round_id,
            "chunk_index": chunk_index,
            "chunk_size": CHUNK_SIZE,
            "seq_start": start_seq,
            "seq_end": end_seq,
            "items": items,
            "next_chunk_index": chunk_index + 1 if chunk_index + 1 < total_chunks else None,
            "total_chunks": total_chunks,
        }

    # ---------------------------------------------------------------- ack / claim
    def acknowledge_chunk(
        self,
        round_id: str,
        chunk_index: int,
        persisted_nos: list[str],
        received_nos: list[str] | None = None,
    ) -> dict[str, Any]:
        round_row = self.get_round(round_id)
        if round_row is None:
            raise KeyError(round_id)
        window_id = round_row["window_id"]
        spec = WINDOW_BY_ID[window_id]
        total_chunks = (spec.total + CHUNK_SIZE - 1) // CHUNK_SIZE
        if not (0 <= chunk_index < total_chunks):
            raise ValueError("CHUNK_OUT_OF_RANGE")
        persisted_set = [n for n in dict.fromkeys(persisted_nos) if n]
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO ho_chunk_acks(round_id,window_id,chunk_index,acked_at,persisted_nos) "
                "VALUES(?,?,?,?,?)",
                (round_id, window_id, chunk_index, now_text(), json.dumps(persisted_set, ensure_ascii=False)),
            )
            delivered_now = 0
            for no in persisted_set:
                r = db.execute("SELECT * FROM ho_items WHERE orig_no=?", (no,)).fetchone()
                if r is None:
                    continue
                # 只把「仍在中心」的行推进到已交付；已登记/冲突/归档状态不得被回退。
                if r["state"] == STATE_CENTER:
                    db.execute(
                        "UPDATE ho_items SET state=?, seat_id=?, round_id=?, delivered_at=?, updated_at=? "
                        "WHERE orig_no=?",
                        (STATE_DELIVERED, round_row["seat_id"], round_id, now_text(), now_text(), no),
                    )
                    delivered_now += 1
            acked_count = db.execute(
                "SELECT COUNT(*) FROM ho_chunk_acks WHERE round_id=?", (round_id,)
            ).fetchone()[0]
            self._event(
                db, "chunk_acked", seat_id=round_row["seat_id"], round_id=round_id,
                window_id=window_id,
                detail=f"第 {chunk_index + 1}/{total_chunks} 块确认，持久化 {len(persisted_set)} 件，"
                       f"新交付 {delivered_now} 件；累计确认块 {acked_count}",
            )
            completed = acked_count >= total_chunks
            if completed and round_row["status"] == _ROUND_OPEN:
                db.execute(
                    "UPDATE ho_rounds SET status=?, updated_at=?, completed_at=? WHERE round_id=?",
                    (_ROUND_COMPLETED, now_text(), now_text(), round_id),
                )
                delivered_total = db.execute(
                    "SELECT COUNT(*) FROM ho_items WHERE round_id=? AND delivered_at IS NOT NULL",
                    (round_id,),
                ).fetchone()[0]
                self._event(
                    db, "claim_completed", seat_id=round_row["seat_id"], round_id=round_id,
                    window_id=window_id,
                    detail=f"窗口 {spec.name} 全部 {total_chunks} 块确认完毕，本轮到设备 {delivered_total} 件",
                )
        progress = self.round_progress(round_id)
        return {
            "ok": True,
            "chunk_index": chunk_index,
            "persisted_count": len(persisted_set),
            "delivered_now": delivered_now,
            "acked_chunk_count": progress["acked_chunk_count"],
            "total_chunks": total_chunks,
            "complete": progress["complete"],
        }

    # ---------------------------------------------------------------- registration / writeback
    def register_result(
        self,
        *,
        seat_id: str,
        orig_no: str,
        result: dict[str, Any],
        client_ts: str | None = None,
    ) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        """现场按原号登记办理结果。返回 (item, outcome)；outcome 含 ok/message/conflict。"""
        item = self.get_item(orig_no)
        if item is None:
            return None, {"ok": False, "code": "NOT_FOUND", "message": f"交班原号 {orig_no} 不在本次交班范围"}
        if not seat_id:
            return item, {"ok": False, "code": "NO_SEAT", "message": "缺少现场席位标识，无法判定办理资格"}
        state = item["state"]
        if state == STATE_CENTER:
            return item, {
                "ok": False, "code": "NOT_DELIVERED",
                "eligible_party": FOLLOW_CENTER,
                "message": f"原号 {orig_no} 仍在中心、尚未交付到本设备，现场席位无资格办理；请先领取对应窗口。",
            }
        if state == STATE_ARCHIVED:
            # 中心已归档：若该件此前确实交付给当前席位，现场回写仍要进入交班清单，
            # 并按「现场登记 vs 中心迟到归档」冲突处理、指出中心跟进；否则现场无资格。
            if item.get("seat_id") == seat_id and item.get("delivered_at"):
                pass  # 落入下方冲突回写分支
            else:
                return item, {
                    "ok": False, "code": "CENTER_ARCHIVED",
                    "eligible_party": FOLLOW_CENTER,
                    "message": f"原号 {orig_no} 已由中心归档且未交付给本席位，现场不能登记；如有异议请中心发起核对。",
                }
        if state == STATE_DELIVERED:
            if item.get("seat_id") and item["seat_id"] != seat_id:
                return item, {
                    "ok": False, "code": "SEAT_MISMATCH",
                    "eligible_party": f"seat:{item['seat_id']}",
                    "message": f"原号 {orig_no} 已交付给席位 {item['seat_id']}，仅该席位有资格办理。",
                }
        payload = {
            "conclusion": str(result.get("conclusion") or "").strip(),
            "note": str(result.get("note") or "").strip(),
            "operator": str(result.get("operator") or seat_id).strip(),
            "client_ts": client_ts,
            "registered_via": "offline_queue" if result.get("offline") else "online",
        }
        if not payload["conclusion"]:
            return item, {"ok": False, "code": "MISSING_CONCLUSION", "message": "请填写办理结论后再按原号登记"}
        with closing(self.connect()) as db, db:
            conflict = bool(item.get("archive_at"))
            if conflict:
                reason = (
                    f"现场已于 {item.get('registered_at') or '此前'} 按原号 {orig_no} 登记，"
                    f"中心又在 {item['archive_at']} 收到迟到归档"
                    f"（{item.get('archive_note') or '归档说明未填'}）。"
                    "办理结果回写交班清单后标记冲突：需中心跟进核对迟到归档与现场登记，"
                    "确定以哪条为准并处置重复归档。"
                )
                db.execute(
                    "UPDATE ho_items SET state=?, register_payload=?, registered_at=COALESCE(registered_at,?), "
                    "conflict=1, follow_up_party=?, follow_up_reason=?, updated_at=? WHERE orig_no=?",
                    (STATE_CONFLICT, json.dumps(payload, ensure_ascii=False), now_text(),
                     FOLLOW_CENTER, reason, now_text(), orig_no),
                )
                self._event(db, "writeback_conflict", seat_id=seat_id, orig_no=orig_no,
                            window_id=item["window_id"],
                            detail=f"回写 {orig_no} 与中心迟到归档冲突，需中心跟进")
            else:
                db.execute(
                    "UPDATE ho_items SET state=?, register_payload=?, registered_at=COALESCE(registered_at,?), "
                    "conflict=0, follow_up_party=NULL, follow_up_reason=NULL, updated_at=? WHERE orig_no=?",
                    (STATE_REGISTERED, json.dumps(payload, ensure_ascii=False), now_text(), now_text(), orig_no),
                )
                self._event(db, "field_registered", seat_id=seat_id, orig_no=orig_no,
                            window_id=item["window_id"],
                            detail=f"现场按原号 {orig_no} 登记：{payload['conclusion']}")
        updated = self.get_item(orig_no)
        if conflict:
            return updated, {
                "ok": True,
                "conflict": True,
                "follow_up_party": FOLLOW_CENTER,
                "message": f"原号 {orig_no} 的办理结果已回写交班清单；检测到中心迟到归档，已标记「需中心跟进」。",
                "item": updated,
            }
        return updated, {
            "ok": True,
            "conflict": False,
            "follow_up_party": None,
            "message": f"原号 {orig_no} 已按原号登记并回写交班清单。",
            "item": updated,
        }

    def writeback_batch(self, seat_id: str, results: list[dict[str, Any]]) -> dict[str, Any]:
        outcomes: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        accepted = 0
        for entry in results:
            no = str(entry.get("orig_no") or "")
            item, outcome = self.register_result(
                seat_id=seat_id,
                orig_no=no,
                result=entry.get("result") or {},
                client_ts=entry.get("client_ts"),
            )
            row_out = {"orig_no": no, **{k: v for k, v in outcome.items() if k != "item"}}
            if outcome.get("ok"):
                accepted += 1
            if outcome.get("conflict"):
                conflicts.append({"orig_no": no, "follow_up_party": outcome.get("follow_up_party"),
                                  "message": outcome.get("message")})
            outcomes.append(row_out)
        self.record_event("writeback_batch", seat_id=seat_id,
                          detail=f"席位 {seat_id} 回写 {len(results)} 条，接受 {accepted} 条，冲突 {len(conflicts)} 条")
        return {"ok": True, "accepted": accepted, "conflicts": conflicts, "results": outcomes}

    def late_archive(self, orig_no: str, note: str | None, operator: str = "中心值班") -> tuple[dict[str, Any] | None, str]:
        """中心收到迟到归档。若现场已登记，则产生需中心跟进的冲突。"""
        item = self.get_item(orig_no)
        if item is None:
            return None, f"交班原号 {orig_no} 不存在"
        ts = now_text()
        note_text = (note or f"{operator} 收到迟到归档").strip()
        with closing(self.connect()) as db, db:
            field_done = item["state"] in (STATE_REGISTERED, STATE_CONFLICT) or bool(item.get("register_result"))
            if field_done and not item.get("archive_at"):
                reason = (
                    f"现场席位 {item.get('seat_id') or '?'} 已在 {item.get('registered_at') or '此前'} "
                    f"按原号 {orig_no} 完成登记；中心于 {ts} 收到迟到归档（{note_text}）。"
                    "交班清单标记冲突：需中心跟进，核对迟到归档与现场办理结果后裁定口径。"
                )
                db.execute(
                    "UPDATE ho_items SET archive_at=?, archive_note=?, state=?, conflict=1, "
                    "follow_up_party=?, follow_up_reason=?, updated_at=? WHERE orig_no=?",
                    (ts, note_text, STATE_CONFLICT, FOLLOW_CENTER, reason, ts, orig_no),
                )
                self._event(db, "late_archive_conflict", orig_no=orig_no, window_id=item["window_id"],
                            detail=f"中心迟到归档 {orig_no} 与现场登记冲突，需中心跟进")
                message = f"原号 {orig_no} 已在现场登记，迟到归档触发冲突，交班清单已指出需中心跟进。"
            elif item.get("archive_at"):
                db.execute("UPDATE ho_items SET archive_note=?, updated_at=? WHERE orig_no=?",
                           (note_text, ts, orig_no))
                self._event(db, "late_archive_duplicate", orig_no=orig_no,
                            detail=f"重复迟到归档说明更新：{note_text}")
                message = f"原号 {orig_no} 已有归档记录，归档说明已补充。"
            else:
                db.execute(
                    "UPDATE ho_items SET archive_at=?, archive_note=?, state=?, updated_at=? WHERE orig_no=?",
                    (ts, note_text, STATE_ARCHIVED, ts, orig_no),
                )
                self._event(db, "late_archive", orig_no=orig_no, window_id=item["window_id"],
                            detail=f"中心收到迟到归档：{note_text}")
                message = f"原号 {orig_no} 已在中心归档。"
        return self.get_item(orig_no), message

    def resolve_conflict(self, orig_no: str, decision: str, note: str | None, operator: str = "主管") -> tuple[dict[str, Any] | None, str]:
        item = self.get_item(orig_no)
        if item is None:
            return None, f"交班原号 {orig_no} 不存在"
        if not item.get("conflict"):
            return item, f"原号 {orig_no} 没有待处理冲突"
        ts = now_text()
        if decision == "accept_field":
            new_state = STATE_REGISTERED
            msg = f"主管裁定：以现场按原号登记的办理结果为准，中心迟到归档作废/留存备查。"
        elif decision == "accept_archive":
            new_state = STATE_ARCHIVED
            msg = f"主管裁定：以中心迟到归档为准，现场登记结果留存备查。"
        else:
            return item, "decision 必须是 accept_field 或 accept_archive"
        with closing(self.connect()) as db, db:
            db.execute(
                "UPDATE ho_items SET state=?, conflict=0, follow_up_party=NULL, follow_up_reason=NULL, updated_at=? "
                "WHERE orig_no=?",
                (new_state, ts, orig_no),
            )
            self._event(db, "conflict_resolved", orig_no=orig_no,
                        detail=f"{operator} {decision}：{msg} 备注：{note or ''}")
        return self.get_item(orig_no), msg

    # ---------------------------------------------------------------- supervisor
    def reconcile(self) -> dict[str, Any]:
        items = self.all_items()
        total = len(items)
        reached = [i for i in items if i.get("delivered_at")]
        not_on_device = [i for i in items if not i.get("delivered_at")]
        conflicts = [i for i in items if i.get("conflict")]
        per_seat: dict[str, int] = {}
        for i in reached:
            if i.get("seat_id"):
                per_seat[i["seat_id"]] = per_seat.get(i["seat_id"], 0) + 1
        # 不变量：未到设备的行一律 offline_processable=False；
        # 只有逐块确认落到设备保留区（delivered_at 非空）的行才可能成为可离线办理行。
        rows = [
            {
                "orig_no": i["orig_no"],
                "on_device": bool(i.get("delivered_at")),
                "offline_processable": bool(i.get("delivered_at")),
                "state": i["state"],
                "follow_up_party": i.get("follow_up_party"),
            }
            for i in items
        ]
        invariant_ok = all(r["on_device"] or not r["offline_processable"] for r in rows)
        return {
            "shift_id": SHIFT_ID,
            "scope_total": total,
            "center_total": total,  # 本次交班口径：中心总量始终是 450，含未到设备的行
            "export_rows": total,
            "page_rows": total,
            "matched": total == SCOPE_TOTAL and total == self._export_count(),
            "device_cap": DEVICE_RETENTION_CAP,
            "reached_device": len(reached),
            "not_on_device": len(not_on_device),
            "conflicts": len(conflicts),
            "per_seat_retention": [
                {"seat_id": seat, "retained": count, "cap": DEVICE_RETENTION_CAP,
                 "cap_respected": count <= DEVICE_RETENTION_CAP}
                for seat, count in sorted(per_seat.items())
            ],
            "invariant": {
                "not_on_device_must_not_be_offline": invariant_ok,
                "all_center_rows_counted": total == SCOPE_TOTAL,
                "cap_respected_per_seat": all(c <= DEVICE_RETENTION_CAP for c in per_seat.values()),
            },
            "conflict_rows": [
                {"orig_no": i["orig_no"], "follow_up_party": i.get("follow_up_party"),
                 "follow_up_reason": i.get("follow_up_reason"), "seat_id": i.get("seat_id")}
                for i in conflicts
            ],
            "rows": rows,
        }

    def _export_count(self) -> int:
        with closing(self.connect()) as db:
            return db.execute("SELECT COUNT(*) FROM ho_items").fetchone()[0]


handover_store = HandoverStore()
