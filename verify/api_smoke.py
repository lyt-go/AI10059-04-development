"""后端交班域状态机冒烟测试（直接调用 store，不起服务）。

用 backend/.venv/bin/python 运行，cwd=/workspace/backend。
"""
import json
import sys

from app.handover_store import handover_store as hs


def check(cond, label):
    print(("PASS" if cond else "FAIL"), label)
    if not cond:
        sys.exit(1)


hs.reset()
sc = hs.scope("SEAT-01")
check(sc["scope_total"] == 450, "scope total == 450")
check(sc["device_retention_cap"] == 200, "cap == 200")
wins = {w["window_id"]: w for w in sc["windows"]}
check(wins["W-FRONT"]["total"] == 200 and wins["W-FRONT"]["urgent"] == 15, "front 200/15 urgent")
check(wins["W-BACK"]["total"] == 250 and wins["W-BACK"]["urgent"] == 15, "back 250/15 urgent")
check(wins["W-FRONT"]["total_chunks"] == 8, "front chunks == 8 (25/chunk)")
check(wins["W-BACK"]["total_chunks"] == 10, "back chunks == 10")

# 一轮只能领一个窗口：SEAT-01 开前窗
r1, err = hs.create_round("SEAT-01", "W-FRONT")
check(err is None and r1 is not None, "create front round")
r1id = r1["round_id"]
# 同席位再开后窗 → 409 业务错误
r2, err2 = hs.create_round("SEAT-01", "W-BACK")
check(r2 is None and err2 and err2["code"] == "ONE_WINDOW_PER_ROUND", "second window in same round rejected")
# 同窗口重复开 → 复用
r1b, err1b = hs.create_round("SEAT-01", "W-FRONT")
check(err1b is None and r1b["round_id"] == r1id, "same window round reused")

# 模拟分块领取：取前窗 8 块，逐块持久化+ack
for idx in range(8):
    chunk = hs.chunk_payload("W-FRONT", r1id, idx)
    check(chunk is not None and len(chunk["items"]) <= 25, f"chunk {idx} payload")
    nos = [it["orig_no"] for it in chunk["items"]]
    ack = hs.acknowledge_chunk(r1id, idx, nos)
    check(ack["ok"], f"ack chunk {idx}")
prog = hs.round_progress(r1id)
check(prog["complete"] and prog["persisted_count"] == 200, "front complete with 200 persisted")
sc = hs.scope("SEAT-01")
check(sc["seat"]["retained_server_confirmed"] == 200, "seat01 retained 200")
check(sc["totals"]["delivered"] == 200, "200 delivered state")
check(sc["totals"]["center"] == 250, "remaining 250 center")

# 首批（第一块）到达后即可按原号登记 0007（在前窗内）
item, out = hs.register_result(
    seat_id="SEAT-01", orig_no="HB20261208-0007",
    result={"conclusion": "已当场办结", "note": "柜台核验身份后办理", "operator": "坐席小林"},
)
check(out["ok"] and not out["conflict"], "register 0007 before archive")
check(hs.get_item("HB20261208-0007")["state"] == "field_registered", "0007 field_registered")

# 资格：别的席位不能登记该件（已登记幂等除外；用另一件 delivered 0008 测试）
item8, out8 = hs.register_result(
    seat_id="SEAT-02", orig_no="HB20261208-0008",
    result={"conclusion": "x"},
)
check(not out8["ok"] and out8["code"] == "SEAT_MISMATCH", "other seat rejected for leased item")
# 仍在中心的件不能登记
item_c, out_c = hs.register_result(seat_id="SEAT-01", orig_no="HB20261208-0250",
                                   result={"conclusion": "x"})
check(not out_c["ok"] and out_c["code"] == "NOT_DELIVERED", "center item not registerable")

# 中心收到迟到归档（0007 已现场登记）→ 冲突，需中心跟进
arc, msg = hs.late_archive("HB20261208-0007", "归档批次迟到：来源系统 18:02 才推送归档")
check(arc["state"] == "conflict" and arc["conflict"] and arc["follow_up_party"] == "center",
      "late archive after field register -> conflict follow-up center")
# 回写路径也能识别冲突：重置 0007 场景太重，直接验证 writeback 对一个先归档后回写的件
hs.late_archive("HB20261208-0009", "中心先归档 0009")  # 0009 已交付给 SEAT-01（前窗块1）
wb = hs.writeback_batch("SEAT-01", [
    {"orig_no": "HB20261208-0009", "result": {"conclusion": "已登记", "note": "回写时发现中心已归档"}},
])
res9 = [r for r in wb["results"] if r["orig_no"] == "HB20261208-0009"][0]
check(res9["ok"] and res9["conflict"] and res9["follow_up_party"] == "center",
      "writeback after center archive flags center follow-up")

rec = hs.reconcile()
check(rec["scope_total"] == 450 and rec["center_total"] == 450, "reconcile center total 450")
check(rec["matched"], "export/page counts matched")
check(rec["invariant"]["not_on_device_must_not_be_offline"], "invariant holds")
check(rec["per_seat_retention"][0]["retained"] == 200 and rec["per_seat_retention"][0]["cap_respected"],
      "per-seat cap respected")
# 未到设备的行 offline_processable 必须为 False
bad = [r for r in rec["rows"] if not r["on_device"] and r["offline_processable"]]
check(not bad, "no not-on-device row marked offline processable")

# 冲突裁定
it, msg = hs.resolve_conflict("HB20261208-0007", "accept_field", "主管核对现场记录有效")
check(it["state"] == "field_registered" and not it["conflict"], "resolve accept_field clears conflict")

print("\nALL SMOKE CHECKS PASSED")
print(json.dumps(hs.scope()["totals"], ensure_ascii=False))
