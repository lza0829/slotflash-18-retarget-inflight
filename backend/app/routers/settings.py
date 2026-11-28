from __future__ import annotations
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from app.db import db
from app.services.common import now_iso
from app.services.target_follow import ARMS, set_arm

router = APIRouter(tags=["板规"])


class ArmBody(BaseModel):
    arm: str


@router.get("/板规")
def get_settings():
    with db() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        return {r["key"]: r["value"] for r in rows}


@router.post("/板规/跟随臂")
def switch_arm(body: ArmBody):
    """切换在途改目标跟随臂：全局同一时刻只贯彻一种，跟快照与跟最新不得混站。"""
    if body.arm not in ARMS:
        raise HTTPException(400, f"未知跟随臂，可选：{'/'.join(ARMS)}")
    with db(immediate=True) as conn:
        set_arm(conn, body.arm, now_iso())
        return {"target_follow_mode": body.arm}


@router.get("/事件")
def list_events():
    with db() as conn:
        rows = conn.execute(
            "SELECT id, kind, ref, detail, at FROM events ORDER BY id DESC LIMIT 50"
        ).fetchall()
        return [dict(r) for r in rows]
