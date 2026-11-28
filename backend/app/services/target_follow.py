"""在途改目标跟随：两臂裁决与读侧重放。

认领路线：全局默认「跟快照」——开写瞬间目标快照进单（locked_slot/locked_firmware_id），
事后改目标不得偷改已快照进单的目标，在途改标一律「已拒」并留痕；校验屏跟随格跟单内锁定目标。
另一臂「跟最新」可切换举证——在途单跟新目标，跟随同笔落账并留可核流水；禁止目标双账并存不散。
全局同一时刻只贯彻一臂（settings.target_follow_mode），两臂不得混站。
改目标由本模块按臂确定性裁决，不向会话抛提问。
"""
from __future__ import annotations
import sqlite3

ARM_SNAPSHOT = "跟快照"
ARM_LATEST = "跟最新"
ARMS = (ARM_SNAPSHOT, ARM_LATEST)

VERDICT_FOLLOWED = "已跟随"
VERDICT_REJECTED = "已拒"

REASON_SNAPSHOT_LOCK = "快照臂在途禁改"
REASON_ORDER_CLOSED = "单已收口"

STATUS_INFLIGHT = "写闪中"
STATUS_DONE = "已完成"


def get_arm(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT value FROM settings WHERE key='target_follow_mode'").fetchone()
    return row["value"] if row else ARM_SNAPSHOT


def set_arm(conn: sqlite3.Connection, arm: str, ts: str) -> None:
    if arm not in ARMS:
        raise ValueError(f"未知跟随臂: {arm}")
    conn.execute(
        "INSERT INTO settings(key, value) VALUES ('target_follow_mode', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (arm,),
    )
    conn.execute(
        "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
        ("跟随臂", "settings", f"在途改目标跟随臂切换为 {arm}", ts),
    )


def _ledger(
    conn: sqlite3.Connection,
    order: sqlite3.Row,
    arm: str,
    new_slot: str,
    new_fw: int,
    verdict: str,
    reason: str,
    ts: str,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO target_changes(order_id, board_id, arm, old_slot, old_firmware_id,
                                   new_slot, new_firmware_id, verdict, reason, at)
        VALUES (?,?,?,?,?,?,?,?,?,?)
        """,
        (
            order["id"],
            order["board_id"],
            arm,
            order["target_slot"],
            order["firmware_id"],
            new_slot,
            new_fw,
            verdict,
            reason,
            ts,
        ),
    )
    return cur.lastrowid


def _event(conn: sqlite3.Connection, kind: str, order_id: int, detail: str, ts: str) -> None:
    conn.execute(
        "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
        (kind, f"order-{order_id}", detail, ts),
    )


def _apply_follow(conn: sqlite3.Connection, order: sqlite3.Row, new_slot: str, new_fw: int) -> None:
    """跟最新臂的跟随落账：单、旧槽、新槽同笔改写。任一步失败整体回滚，不留半截脏跟随。"""
    conn.execute(
        "UPDATE flash_orders SET target_slot=?, firmware_id=?, follow_seq=follow_seq+1 "
        "WHERE id=? AND status=?",
        (new_slot, new_fw, order["id"], STATUS_INFLIGHT),
    )
    # 旧目标槽：写到一半被放弃，标脏（不回填完好，不作双账）
    conn.execute(
        "UPDATE slots SET write_state='脏' WHERE board_id=? AND slot_key=?",
        (order["board_id"], order["target_slot"]),
    )
    # 新目标槽：接写在途
    conn.execute(
        "UPDATE slots SET write_state='写闪中', firmware_id=? WHERE board_id=? AND slot_key=?",
        (new_fw, order["board_id"], new_slot),
    )


class Adjudication:
    def __init__(self, verdict: str, reason: str, ledger_id: int, arm: str):
        self.verdict = verdict
        self.reason = reason
        self.ledger_id = ledger_id
        self.arm = arm


def adjudicate_change(
    conn: sqlite3.Connection, order: sqlite3.Row, new_slot: str, new_fw: int, ts: str
) -> Adjudication:
    """改目标裁决：按当前臂确定性收口，留痕于目标变更流水。调用方须持写事务（同笔收口）。"""
    arm = get_arm(conn)
    old = f"{order['target_slot']}/fw{order['firmware_id']}"
    new = f"{new_slot}/fw{new_fw}"
    if order["status"] != STATUS_INFLIGHT:
        lid = _ledger(conn, order, arm, new_slot, new_fw, VERDICT_REJECTED, REASON_ORDER_CLOSED, ts)
        _event(conn, "改目标被拒", order["id"], f"流水#{lid} {arm}·单已收口，拒改 {old}→{new}", ts)
        return Adjudication(VERDICT_REJECTED, REASON_ORDER_CLOSED, lid, arm)
    if arm == ARM_SNAPSHOT:
        # 跟快照：事后改目标不得偷改已快照进单的目标 → 拒，并留痕
        lid = _ledger(conn, order, arm, new_slot, new_fw, VERDICT_REJECTED, REASON_SNAPSHOT_LOCK, ts)
        _event(conn, "改目标被拒", order["id"], f"流水#{lid} 跟快照·在途禁改，拒改 {old}→{new}", ts)
        return Adjudication(VERDICT_REJECTED, REASON_SNAPSHOT_LOCK, lid, arm)
    # 跟最新：在途单跟新目标，跟随与流水同笔落账
    _apply_follow(conn, order, new_slot, new_fw)
    lid = _ledger(conn, order, arm, new_slot, new_fw, VERDICT_FOLLOWED, "", ts)
    _event(conn, "改目标", order["id"], f"流水#{lid} 跟最新：{old}→{new}", ts)
    return Adjudication(VERDICT_FOLLOWED, "", lid, arm)


def replay_target(conn: sqlite3.Connection, order_id: int) -> dict | None:
    """读侧重放：单内锁定快照 + 流水中的已跟随记录，重推在途该不该跟新目标。
    重放结果须与单内生效目标互证一致，否则即目标双账。"""
    o = conn.execute("SELECT * FROM flash_orders WHERE id=?", (order_id,)).fetchone()
    if not o:
        return None
    slot, fw = o["locked_slot"], o["locked_firmware_id"]
    applied: list[int] = []
    rows = conn.execute(
        "SELECT id, new_slot, new_firmware_id FROM target_changes "
        "WHERE order_id=? AND verdict=? ORDER BY id",
        (order_id, VERDICT_FOLLOWED),
    ).fetchall()
    for r in rows:
        slot, fw = r["new_slot"], r["new_firmware_id"]
        applied.append(r["id"])
    consistent = slot == o["target_slot"] and fw == o["firmware_id"]
    return {
        "单号": order_id,
        "锁定槽": o["locked_slot"],
        "锁定固件": o["locked_firmware_id"],
        "重放槽": slot,
        "重放固件": fw,
        "跟随流水": applied,
        "单内生效槽": o["target_slot"],
        "单内生效固件": o["firmware_id"],
        "互证": "一致" if consistent else "双账",
    }


def _fw_version(conn: sqlite3.Connection, fid: int | None) -> str | None:
    if fid is None:
        return None
    row = conn.execute("SELECT version FROM firmwares WHERE id=?", (fid,)).fetchone()
    return row["version"] if row else None


def follow_cell(conn: sqlite3.Connection, order: sqlite3.Row) -> dict:
    """校验屏跟随格：在途单的锁定目标戳、生效目标、跟随态与互证，一格说清。"""
    rp = replay_target(conn, order["id"])
    rows = conn.execute(
        "SELECT verdict FROM target_changes WHERE order_id=? ORDER BY id", (order["id"],)
    ).fetchall()
    follows = sum(1 for r in rows if r["verdict"] == VERDICT_FOLLOWED)
    rejects = sum(1 for r in rows if r["verdict"] == VERDICT_REJECTED)
    if follows:
        state = f"已跟随×{follows}"
    elif rejects:
        state = f"改标被拒×{rejects}"
    else:
        state = "未改标"
    return {
        "单号": order["id"],
        "板卡": order["board_id"],
        "锁定槽": rp["锁定槽"],
        "锁定固件": rp["锁定固件"],
        "锁定固件版本": _fw_version(conn, rp["锁定固件"]),
        "生效槽": order["target_slot"],
        "生效固件": order["firmware_id"],
        "生效固件版本": _fw_version(conn, order["firmware_id"]),
        "跟随态": state,
        "跟随流水": rp["跟随流水"],
        "互证": rp["互证"],
    }


def follow_cells(conn: sqlite3.Connection) -> list[dict]:
    orders = conn.execute(
        "SELECT * FROM flash_orders WHERE status=? ORDER BY id", (STATUS_INFLIGHT,)
    ).fetchall()
    return [follow_cell(conn, o) for o in orders]


def corroborate(conn: sqlite3.Connection) -> str:
    """互证总账：所有在途跟随格一致才算不散；任何一格双账即总账双账。"""
    return "一致" if all(c["互证"] == "一致" for c in follow_cells(conn)) else "双账"
