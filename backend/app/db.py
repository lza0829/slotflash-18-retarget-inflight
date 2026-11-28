from __future__ import annotations
import sqlite3
from contextlib import contextmanager
from app.config import DB_PATH


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # WAL：读写不互堵（校验屏读侧不被改目标/收口写侧卡住）；
    # synchronous=NORMAL 保住事务原子性（半截脏跟随照样整体回滚），
    # 仅断电时可能丢最后几笔已提交——换来提交不再逐笔等 fsync。
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def db(immediate: bool = False):
    """事务上下文。immediate=True 时进事务即取写锁（BEGIN IMMEDIATE）：
    改目标与收口等对撞写必须同笔收口，先到先裁，后来者读到已裁终态。"""
    conn = connect()
    try:
        if immediate:
            conn.isolation_level = None
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _migrate_flash_orders(conn: sqlite3.Connection) -> None:
    """在途改目标：单内锁定目标戳（开写瞬间快照）+ 跟随计数 + 收口时刻。"""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(flash_orders)")}
    adds = {
        "locked_slot": "ALTER TABLE flash_orders ADD COLUMN locked_slot TEXT",
        "locked_firmware_id": "ALTER TABLE flash_orders ADD COLUMN locked_firmware_id INTEGER",
        "follow_seq": "ALTER TABLE flash_orders ADD COLUMN follow_seq INTEGER NOT NULL DEFAULT 0",
        "settled_at": "ALTER TABLE flash_orders ADD COLUMN settled_at TEXT",
    }
    for col, ddl in adds.items():
        if col not in cols:
            conn.execute(ddl)
    # 存量单回填：锁定目标戳 = 开单时目标
    conn.execute("UPDATE flash_orders SET locked_slot = target_slot WHERE locked_slot IS NULL")
    conn.execute(
        "UPDATE flash_orders SET locked_firmware_id = firmware_id WHERE locked_firmware_id IS NULL"
    )


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS firmwares (
          id INTEGER PRIMARY KEY,
          name TEXT NOT NULL,
          version TEXT NOT NULL,
          digest TEXT NOT NULL,
          verify_state TEXT NOT NULL,
          size_kb INTEGER NOT NULL DEFAULT 0,
          ready_at TEXT
        );
        CREATE TABLE IF NOT EXISTS boards (
          id INTEGER PRIMARY KEY,
          name TEXT NOT NULL,
          active_slot TEXT NOT NULL,
          watchdog_sec INTEGER NOT NULL DEFAULT 30
        );
        CREATE TABLE IF NOT EXISTS slots (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL,
          slot_key TEXT NOT NULL,
          role TEXT NOT NULL,
          firmware_id INTEGER,
          write_state TEXT NOT NULL,
          boot_color TEXT NOT NULL DEFAULT '灰',
          FOREIGN KEY(board_id) REFERENCES boards(id),
          FOREIGN KEY(firmware_id) REFERENCES firmwares(id),
          UNIQUE(board_id, slot_key)
        );
        CREATE TABLE IF NOT EXISTS flash_orders (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL,
          target_slot TEXT NOT NULL,
          firmware_id INTEGER NOT NULL,
          status TEXT NOT NULL,
          note TEXT,
          created_at TEXT NOT NULL,
          FOREIGN KEY(board_id) REFERENCES boards(id),
          FOREIGN KEY(firmware_id) REFERENCES firmwares(id)
        );
        CREATE TABLE IF NOT EXISTS target_changes (
          id INTEGER PRIMARY KEY,
          order_id INTEGER NOT NULL,
          board_id INTEGER NOT NULL,
          arm TEXT NOT NULL,
          old_slot TEXT NOT NULL,
          old_firmware_id INTEGER NOT NULL,
          new_slot TEXT NOT NULL,
          new_firmware_id INTEGER NOT NULL,
          verdict TEXT NOT NULL,
          reason TEXT NOT NULL DEFAULT '',
          at TEXT NOT NULL,
          FOREIGN KEY(order_id) REFERENCES flash_orders(id)
        );
        CREATE TABLE IF NOT EXISTS boot_chain (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL UNIQUE,
          pending_slot TEXT,
          color TEXT NOT NULL,
          fail_streak INTEGER NOT NULL DEFAULT 0,
          updated_at TEXT,
          FOREIGN KEY(board_id) REFERENCES boards(id)
        );
        CREATE TABLE IF NOT EXISTS rollback_policy (
          id INTEGER PRIMARY KEY CHECK (id = 1),
          mode TEXT NOT NULL,
          hold_sec INTEGER NOT NULL DEFAULT 20
        );
        CREATE TABLE IF NOT EXISTS events (
          id INTEGER PRIMARY KEY,
          kind TEXT NOT NULL,
          ref TEXT,
          detail TEXT NOT NULL,
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS settings (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        );
        """
    )
    _migrate_flash_orders(conn)
    # 在途改目标跟随臂：全局同一时刻只贯彻一种。认领「跟快照」为默认臂。
    conn.execute(
        "INSERT OR IGNORE INTO settings(key, value) VALUES ('target_follow_mode', '跟快照')"
    )
    conn.commit()
