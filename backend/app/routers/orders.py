from __future__ import annotations
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from app.db import db
from app.services.common import now_iso
from app.services.target_follow import (
    VERDICT_REJECTED,
    adjudicate_change,
    replay_target,
)

router = APIRouter(tags=["写闪单"])


class FlashBody(BaseModel):
    board_id: int
    target_slot: str = Field(pattern="^[AB]$")
    firmware_id: int


class ChangeTargetBody(BaseModel):
    target_slot: str | None = Field(default=None, pattern="^[AB]$")
    firmware_id: int | None = None


@router.get("/写闪单")
def list_orders():
    with db() as conn:
        rows = conn.execute(
            """
            SELECT o.id, o.board_id, b.name AS board_name, o.target_slot, o.firmware_id,
                   f.version AS firmware_version, o.locked_slot, o.locked_firmware_id,
                   lf.version AS locked_firmware_version, o.follow_seq,
                   o.status, o.note, o.created_at, o.settled_at
            FROM flash_orders o
            JOIN boards b ON b.id = o.board_id
            JOIN firmwares f ON f.id = o.firmware_id
            LEFT JOIN firmwares lf ON lf.id = o.locked_firmware_id
            ORDER BY o.id DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]


@router.post("/写闪单")
def create_order(body: FlashBody):
    with db(immediate=True) as conn:
        board = conn.execute("SELECT * FROM boards WHERE id=?", (body.board_id,)).fetchone()
        fw = conn.execute("SELECT * FROM firmwares WHERE id=?", (body.firmware_id,)).fetchone()
        slot = conn.execute(
            "SELECT * FROM slots WHERE board_id=? AND slot_key=?",
            (body.board_id, body.target_slot),
        ).fetchone()
        if not board or not fw or not slot:
            raise HTTPException(400, "板卡/固件/槽位不存在")
        # 开写瞬间目标快照进单：locked_* 即单内锁定目标戳，事后改目标不得偷改
        ts = now_iso()
        cur = conn.execute(
            """
            INSERT INTO flash_orders(board_id, target_slot, firmware_id, status, note,
                                     created_at, locked_slot, locked_firmware_id, follow_seq)
            VALUES (?,?,?,?,?,?,?,?,0)
            """,
            (
                body.board_id,
                body.target_slot,
                body.firmware_id,
                "写闪中",
                "开写快照进单",
                ts,
                body.target_slot,
                body.firmware_id,
            ),
        )
        oid = cur.lastrowid
        conn.execute(
            "UPDATE slots SET write_state=?, firmware_id=? WHERE id=?",
            ("写闪中", body.firmware_id, slot["id"]),
        )
        conn.execute(
            "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
            ("写闪", f"order-{oid}", f"开写闪 {board['name']}/{body.target_slot}/fw{body.firmware_id}", ts),
        )
        row = conn.execute("SELECT * FROM flash_orders WHERE id=?", (oid,)).fetchone()
        return dict(row)


@router.post("/写闪单/{oid}/改目标")
def change_target(oid: int, body: ChangeTargetBody):
    """在途改目标：按全局跟随臂确定性裁决（不抛会话提问）。
    跟快照 → 拒并留痕；跟最新 → 跟随并留痕。裁决与落账同笔收口。"""
    if body.target_slot is None and body.firmware_id is None:
        raise HTTPException(400, "未给出新目标")
    with db(immediate=True) as conn:
        o = conn.execute("SELECT * FROM flash_orders WHERE id=?", (oid,)).fetchone()
        if not o:
            raise HTTPException(404, "写闪单不存在")
        new_slot = body.target_slot or o["target_slot"]
        new_fw = body.firmware_id if body.firmware_id is not None else o["firmware_id"]
        if new_slot == o["target_slot"] and new_fw == o["firmware_id"]:
            raise HTTPException(400, "目标未变")
        slot = conn.execute(
            "SELECT * FROM slots WHERE board_id=? AND slot_key=?", (o["board_id"], new_slot)
        ).fetchone()
        fw = conn.execute("SELECT * FROM firmwares WHERE id=?", (new_fw,)).fetchone()
        if not slot or not fw:
            raise HTTPException(400, "槽位/固件不存在")
        adj = adjudicate_change(conn, o, new_slot, new_fw, now_iso())
        out = {
            "结果": adj.verdict,
            "臂": adj.arm,
            "流水号": adj.ledger_id,
            "单": dict(conn.execute("SELECT * FROM flash_orders WHERE id=?", (oid,)).fetchone()),
        }
        if adj.reason:
            out["原因"] = adj.reason
    # 拒痕已随事务同笔落账，再在事务外回 409
    if adj.verdict == VERDICT_REJECTED:
        raise HTTPException(409, detail=out)
    return out


@router.post("/写闪单/{oid}/收口")
def close_order(oid: int):
    """收口：按单内生效目标同笔收口。跟快照下生效≡锁定；跟最新下生效=最后一次跟随。"""
    with db(immediate=True) as conn:
        o = conn.execute("SELECT * FROM flash_orders WHERE id=?", (oid,)).fetchone()
        if not o:
            raise HTTPException(404, "写闪单不存在")
        if o["status"] != "写闪中":
            return dict(o)
        ts = now_iso()
        conn.execute(
            "UPDATE flash_orders SET status=?, note=?, settled_at=? WHERE id=? AND status=?",
            ("已完成", f"按生效目标收口 {o['target_slot']}/fw{o['firmware_id']}", ts, oid, "写闪中"),
        )
        conn.execute(
            "UPDATE slots SET write_state=?, firmware_id=? WHERE board_id=? AND slot_key=?",
            ("完好", o["firmware_id"], o["board_id"], o["target_slot"]),
        )
        detail = f"收口 {o['target_slot']}/fw{o['firmware_id']}"
        if o["locked_slot"] != o["target_slot"] or o["locked_firmware_id"] != o["firmware_id"]:
            detail = f"锁定 {o['locked_slot']}/fw{o['locked_firmware_id']} → " + detail
        conn.execute(
            "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
            ("写闪收口", f"order-{oid}", detail, ts),
        )
        return dict(conn.execute("SELECT * FROM flash_orders WHERE id=?", (oid,)).fetchone())


@router.get("/写闪单/{oid}/跟随重放")
def follow_replay(oid: int):
    """读侧重放：该不该跟新目标由锁定快照+流水重推，与单内生效互证。"""
    with db() as conn:
        rp = replay_target(conn, oid)
        if rp is None:
            raise HTTPException(404, "写闪单不存在")
        rows = conn.execute(
            "SELECT * FROM target_changes WHERE order_id=? ORDER BY id", (oid,)
        ).fetchall()
        return {**rp, "流水": [dict(r) for r in rows]}


@router.get("/目标变更流水")
def list_target_changes(order_id: int | None = None):
    with db() as conn:
        sql = "SELECT * FROM target_changes"
        args: tuple = ()
        if order_id is not None:
            sql += " WHERE order_id=?"
            args = (order_id,)
        sql += " ORDER BY id DESC LIMIT 50"
        rows = conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]
