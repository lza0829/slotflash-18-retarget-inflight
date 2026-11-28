"""在途改目标跟随夹具。

覆盖：写闪中改目标槽、写闪中改固件、改目标与收口并发、半截脏目标跟随回滚、
连改两次目标跟随痕、快照臂改目标被拒并留痕、在途单/流水/校验屏跟随格互证。
两臂（跟快照/跟最新）分开举证，不得混站。
"""
from __future__ import annotations

import threading

from conftest import new_client, reset_db

# ----------  helpers  ----------


def open_order(client, board=1, slot="B", fw=1):
    r = client.post("/api/写闪单", json={"board_id": board, "target_slot": slot, "firmware_id": fw})
    assert r.status_code == 200, r.text
    return r.json()


def set_arm(client, arm):
    r = client.post("/api/板规/跟随臂", json={"arm": arm})
    assert r.status_code == 200, r.text


def get_order(client, oid):
    return next(o for o in client.get("/api/写闪单").json() if o["id"] == oid)


def slot_of(client, board, key):
    return next(
        s for s in client.get("/api/闪槽").json() if s["board_id"] == board and s["slot_key"] == key
    )


def ledger(client, oid):
    return client.get("/api/目标变更流水", params={"order_id": oid}).json()


def align(client):
    return client.get("/api/校验").json()


def replay(client, oid):
    return client.get(f"/api/写闪单/{oid}/跟随重放").json()


def cell_of(client, oid):
    return next(c for c in align(client)["跟随格"] if c["单号"] == oid)


# ----------  快照臂：改目标被拒并留痕（认领臂，默认全局贯彻） ----------


def test_snapshot_arm_is_default_and_rejects_slot_change_with_trace(client):
    # 先开写闪再改目标槽；默认臂即跟快照，全局只此一种
    assert client.get("/api/板规").json()["target_follow_mode"] == "跟快照"
    oid = open_order(client, board=1, slot="B", fw=1)["id"]

    r = client.post(f"/api/写闪单/{oid}/改目标", json={"target_slot": "A"})
    assert r.status_code == 409
    d = r.json()["detail"]
    assert d["结果"] == "已拒"
    assert d["臂"] == "跟快照"
    assert d["原因"] == "快照臂在途禁改"
    assert d["流水号"]

    # 事后改目标不得偷改已快照进单的目标：锁定戳与生效都仍是 B/fw1
    o = get_order(client, oid)
    assert (o["locked_slot"], o["locked_firmware_id"]) == ("B", 1)
    assert (o["target_slot"], o["firmware_id"]) == ("B", 1)
    assert o["follow_seq"] == 0

    # 目标变更流水留痕
    rows = ledger(client, oid)
    assert len(rows) == 1
    row = rows[0]
    assert row["verdict"] == "已拒" and row["arm"] == "跟快照"
    assert (row["old_slot"], row["new_slot"]) == ("B", "A")
    assert row["reason"] == "快照臂在途禁改"

    # 校验屏跟随格跟单内锁定目标，互证一致
    cell = cell_of(client, oid)
    assert (cell["锁定槽"], cell["生效槽"]) == ("B", "B")
    assert cell["跟随态"] == "改标被拒×1" and cell["互证"] == "一致"
    assert align(client)["互证总账"] == "一致"

    # 槽写态未被改动波及
    assert slot_of(client, 1, "B")["write_state"] == "写闪中"
    assert slot_of(client, 1, "A")["write_state"] == "完好"


def test_snapshot_arm_rejects_firmware_change_with_trace(client):
    oid = open_order(client, board=1, slot="B", fw=1)["id"]
    r = client.post(f"/api/写闪单/{oid}/改目标", json={"firmware_id": 2})
    assert r.status_code == 409
    assert r.json()["detail"]["原因"] == "快照臂在途禁改"
    o = get_order(client, oid)
    assert (o["firmware_id"], o["locked_firmware_id"]) == (1, 1)
    rows = ledger(client, oid)
    assert len(rows) == 1
    assert (rows[0]["old_firmware_id"], rows[0]["new_firmware_id"]) == (1, 2)
    assert rows[0]["verdict"] == "已拒"


# ----------  最新臂：在途单跟新目标，跟随留可核记录 ----------


def test_latest_arm_follows_slot_change_with_trace(client):
    set_arm(client, "跟最新")
    oid = open_order(client, board=1, slot="B", fw=1)["id"]

    r = client.post(f"/api/写闪单/{oid}/改目标", json={"target_slot": "A"})
    assert r.status_code == 200
    d = r.json()
    assert d["结果"] == "已跟随" and d["臂"] == "跟最新"

    # 单内锁定目标戳不动，生效目标跟新
    o = get_order(client, oid)
    assert (o["locked_slot"], o["locked_firmware_id"]) == ("B", 1)
    assert (o["target_slot"], o["firmware_id"]) == ("A", 1)
    assert o["follow_seq"] == 1

    # 流水可核
    rows = ledger(client, oid)
    assert len(rows) == 1 and rows[0]["verdict"] == "已跟随"
    assert (rows[0]["old_slot"], rows[0]["new_slot"]) == ("B", "A")
    assert rows[0]["id"] == d["流水号"]

    # 旧槽标脏不洗白，新槽接写在途
    assert slot_of(client, 1, "B")["write_state"] == "脏"
    a = slot_of(client, 1, "A")
    assert (a["write_state"], a["firmware_id"]) == ("写闪中", 1)

    # 跟随格 ↔ 重放 ↔ 单内生效互证
    cell = cell_of(client, oid)
    assert (cell["锁定槽"], cell["生效槽"]) == ("B", "A")
    assert cell["跟随态"] == "已跟随×1" and cell["互证"] == "一致"
    rp = replay(client, oid)
    assert rp["重放槽"] == "A" and rp["单内生效槽"] == "A" and rp["互证"] == "一致"
    assert rp["跟随流水"] == [rows[0]["id"]]


def test_latest_arm_follows_firmware_change_with_trace(client):
    set_arm(client, "跟最新")
    oid = open_order(client, board=1, slot="B", fw=1)["id"]
    r = client.post(f"/api/写闪单/{oid}/改目标", json={"firmware_id": 2})
    assert r.status_code == 200 and r.json()["结果"] == "已跟随"
    o = get_order(client, oid)
    assert (o["locked_firmware_id"], o["firmware_id"]) == (1, 2)
    assert o["target_slot"] == "B"  # 槽不动
    b = slot_of(client, 1, "B")
    assert (b["write_state"], b["firmware_id"]) == ("写闪中", 2)
    rows = ledger(client, oid)
    assert len(rows) == 1
    assert (rows[0]["old_slot"], rows[0]["new_slot"]) == ("B", "B")
    assert (rows[0]["old_firmware_id"], rows[0]["new_firmware_id"]) == (1, 2)


# ----------  目标已改、在途仍按旧槽收口时跟不跟新：两臂分开证 ----------


def test_snapshot_arm_closes_on_locked_target_after_rejected_change(client):
    # 快照臂：改标被拒，在途按旧槽收口 —— 不跟新
    oid = open_order(client, board=1, slot="B", fw=1)["id"]
    r = client.post(f"/api/写闪单/{oid}/改目标", json={"target_slot": "A"})
    assert r.status_code == 409
    o = client.post(f"/api/写闪单/{oid}/收口").json()
    assert o["status"] == "已完成"
    assert (o["target_slot"], o["firmware_id"]) == ("B", 1)
    assert slot_of(client, 1, "B")["write_state"] == "完好"
    assert slot_of(client, 1, "A")["write_state"] == "完好"
    evs = [e for e in client.get("/api/事件").json() if e["kind"] == "写闪收口"]
    assert evs and "收口 B/fw1" in evs[0]["detail"]


def test_latest_arm_closes_on_followed_target(client):
    # 最新臂：改标已跟随，收口按新目标 —— 跟新
    set_arm(client, "跟最新")
    oid = open_order(client, board=1, slot="B", fw=1)["id"]
    client.post(f"/api/写闪单/{oid}/改目标", json={"target_slot": "A"})
    o = client.post(f"/api/写闪单/{oid}/收口").json()
    assert o["status"] == "已完成"
    assert (o["target_slot"], o["firmware_id"]) == ("A", 1)
    assert slot_of(client, 1, "A")["write_state"] == "完好"
    assert slot_of(client, 1, "B")["write_state"] == "脏"  # 放弃的半截槽不洗白
    evs = [e for e in client.get("/api/事件").json() if e["kind"] == "写闪收口"]
    assert evs and "锁定 B/fw1" in evs[0]["detail"] and "收口 A/fw1" in evs[0]["detail"]


# ----------  改目标与收口并发：同笔收口，先到先裁，不留半截 ----------


def _race_close_and_change(arm: str, rounds: int = 12):
    reset_db()
    c = new_client()
    c_close, c_change = new_client(), new_client()
    if arm != "跟快照":
        set_arm(c, arm)
    for _ in range(rounds):
        oid = open_order(c, board=1, slot="B", fw=1)["id"]
        barrier = threading.Barrier(2)
        out = {}

        def do_close():
            barrier.wait()
            out["close"] = c_close.post(f"/api/写闪单/{oid}/收口")

        def do_change():
            barrier.wait()
            out["change"] = c_change.post(f"/api/写闪单/{oid}/改目标", json={"target_slot": "A"})

        t1, t2 = threading.Thread(target=do_close), threading.Thread(target=do_change)
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        assert out["close"].status_code == 200
        o = get_order(c, oid)
        rows = ledger(c, oid)
        assert len(rows) == 1, "改目标与收口对撞只许一笔留痕"
        row = rows[0]
        assert o["status"] == "已完成"
        assert replay(c, oid)["互证"] == "一致"
        if out["change"].status_code == 200:
            # 改目标先裁（仅最新臂可能）：收口须同笔按新目标
            assert arm == "跟最新"
            assert row["verdict"] == "已跟随"
            assert o["target_slot"] == "A"
        else:
            # 收口先裁（或快照臂必拒）：单按旧槽收口，改标留拒痕
            assert out["change"].status_code == 409
            assert row["verdict"] == "已拒"
            assert o["target_slot"] == "B"
        # 槽态与单互证：收口槽必完好，无半截
        assert slot_of(c, 1, o["target_slot"])["write_state"] == "完好"


def test_change_target_races_close_snapshot_arm():
    # 快照臂：对撞无论先后，改目标必败，单必按旧槽收口
    _race_close_and_change("跟快照")


def test_change_target_races_close_latest_arm():
    # 最新臂：改标先裁则收口跟新目标，收口先裁则改标留拒痕；两种终态都自洽
    _race_close_and_change("跟最新")


# ----------  半截脏目标跟随回滚 ----------


def test_half_dirty_follow_rolls_back(client, monkeypatch):
    set_arm(client, "跟最新")
    oid = open_order(client, board=1, slot="B", fw=1)["id"]

    from app.services import target_follow

    def boom(*args, **kwargs):
        raise RuntimeError("注入：跟随落到一半断电")

    # 在单/槽改写之后、流水落账之前炸开，模拟半截脏跟随
    monkeypatch.setattr(target_follow, "_ledger", boom)
    c = new_client(raise_server_exceptions=False)
    r = c.post(f"/api/写闪单/{oid}/改目标", json={"target_slot": "A"})
    assert r.status_code == 500

    # 整体回滚：单、槽、流水、事件都不留半截
    o = get_order(client, oid)
    assert (o["target_slot"], o["firmware_id"], o["follow_seq"]) == ("B", 1, 0)
    assert o["status"] == "写闪中"
    assert slot_of(client, 1, "B")["write_state"] == "写闪中"
    assert slot_of(client, 1, "A")["write_state"] == "完好"
    assert ledger(client, oid) == []
    evs = [e for e in client.get("/api/事件").json() if e["kind"] in ("改目标", "改目标被拒")]
    assert evs == []
    assert replay(client, oid)["互证"] == "一致"


# ----------  连改两次目标：跟随痕如何落 ----------


def test_double_change_traces_land_latest_arm(client):
    set_arm(client, "跟最新")
    oid = open_order(client, board=1, slot="B", fw=1)["id"]
    r1 = client.post(f"/api/写闪单/{oid}/改目标", json={"target_slot": "A"})
    r2 = client.post(f"/api/写闪单/{oid}/改目标", json={"firmware_id": 2})
    assert r1.status_code == 200 and r2.status_code == 200

    o = get_order(client, oid)
    assert (o["locked_slot"], o["locked_firmware_id"]) == ("B", 1)
    assert (o["target_slot"], o["firmware_id"]) == ("A", 2)
    assert o["follow_seq"] == 2

    rows = ledger(client, oid)  # 倒序
    assert len(rows) == 2
    first, second = rows[1], rows[0]
    assert (first["old_slot"], first["old_firmware_id"]) == ("B", 1)
    assert (first["new_slot"], first["new_firmware_id"]) == ("A", 1)
    assert (second["old_slot"], second["old_firmware_id"]) == ("A", 1)
    assert (second["new_slot"], second["new_firmware_id"]) == ("A", 2)
    assert first["verdict"] == second["verdict"] == "已跟随"

    rp = replay(client, oid)
    assert rp["跟随流水"] == [first["id"], second["id"]]
    assert (rp["重放槽"], rp["重放固件"]) == ("A", 2)
    assert rp["互证"] == "一致"

    assert slot_of(client, 1, "B")["write_state"] == "脏"
    a = slot_of(client, 1, "A")
    assert (a["write_state"], a["firmware_id"]) == ("写闪中", 2)


def test_double_change_traces_land_snapshot_arm(client):
    oid = open_order(client, board=1, slot="B", fw=1)["id"]
    r1 = client.post(f"/api/写闪单/{oid}/改目标", json={"target_slot": "A"})
    r2 = client.post(f"/api/写闪单/{oid}/改目标", json={"firmware_id": 2})
    assert r1.status_code == 409 and r2.status_code == 409
    o = get_order(client, oid)
    assert (o["target_slot"], o["firmware_id"]) == ("B", 1) and o["follow_seq"] == 0
    rows = ledger(client, oid)
    assert len(rows) == 2 and all(r["verdict"] == "已拒" for r in rows)
    # 第二笔拒痕的旧目标仍是单内 B/fw1：快照未被偷改
    assert rows[0]["old_slot"] == "B" and rows[0]["old_firmware_id"] == 1


# ----------  单已收口再改目标：拒并留痕 ----------


def test_change_after_close_rejected_and_traced(client):
    oid = open_order(client, board=1, slot="B", fw=1)["id"]
    client.post(f"/api/写闪单/{oid}/收口")
    r = client.post(f"/api/写闪单/{oid}/改目标", json={"target_slot": "A"})
    assert r.status_code == 409
    d = r.json()["detail"]
    assert d["结果"] == "已拒" and d["原因"] == "单已收口"
    rows = ledger(client, oid)
    assert len(rows) == 1 and rows[0]["reason"] == "单已收口"
    o = get_order(client, oid)
    assert o["status"] == "已完成" and o["target_slot"] == "B"


# ----------  在途单、目标变更流水、校验屏跟随格互证；写闪单页旁证 ----------


def test_inflight_order_ledger_align_cell_corroborate(client):
    set_arm(client, "跟最新")
    o1 = open_order(client, board=1, slot="B", fw=1)["id"]
    client.post(f"/api/写闪单/{o1}/改目标", json={"target_slot": "A"})
    o2 = open_order(client, board=2, slot="A", fw=2)["id"]  # 未改标对照单

    payload = align(client)
    assert payload["跟随臂"] == "跟最新"
    assert payload["互证总账"] == "一致"
    cells = {c["单号"]: c for c in payload["跟随格"]}
    c1, c2 = cells[o1], cells[o2]

    # 跟随格 ↔ 写闪单页（单内锁定目标戳旁证）
    orders = {o["id"]: o for o in client.get("/api/写闪单").json()}
    assert c1["锁定槽"] == orders[o1]["locked_slot"] == "B"
    assert c1["生效槽"] == orders[o1]["target_slot"] == "A"
    assert c1["锁定固件版本"] == "2.1.0"
    assert c1["跟随态"] == "已跟随×1"
    assert c2["跟随态"] == "未改标"
    assert c2["锁定槽"] == c2["生效槽"] == "A"

    # 跟随格 ↔ 目标变更流水
    flow = payload["目标变更流水"]
    assert [f["id"] for f in flow if f["order_id"] == o1] == c1["跟随流水"]

    # 跟随格 ↔ 读侧重放
    rp = replay(client, o1)
    assert rp["重放槽"] == c1["生效槽"] and rp["互证"] == "一致"


# ----------  跟随臂全局单臂：可切换、非法值被拒、切换留痕 ----------


def test_arm_switch_is_global_and_validated(client):
    assert client.get("/api/板规").json()["target_follow_mode"] == "跟快照"
    r = client.post("/api/板规/跟随臂", json={"arm": "跟最新"})
    assert r.status_code == 200
    assert client.get("/api/板规").json()["target_follow_mode"] == "跟最新"
    assert align(client)["跟随臂"] == "跟最新"
    bad = client.post("/api/板规/跟随臂", json={"arm": "两边都站"})
    assert bad.status_code == 400
    evs = [e for e in client.get("/api/事件").json() if e["kind"] == "跟随臂"]
    assert evs and "跟最新" in evs[0]["detail"]


# ----------   malformed 改目标：不留痕 ----------


def test_change_target_noop_and_bad_request(client):
    oid = open_order(client, board=1, slot="B", fw=1)["id"]
    assert client.post(f"/api/写闪单/{oid}/改目标", json={}).status_code == 400
    r = client.post(f"/api/写闪单/{oid}/改目标", json={"target_slot": "B", "firmware_id": 1})
    assert r.status_code == 400  # 目标未变
    r = client.post(f"/api/写闪单/{oid}/改目标", json={"firmware_id": 999})
    assert r.status_code == 400  # 固件不存在
    assert ledger(client, oid) == []
