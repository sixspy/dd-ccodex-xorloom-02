"""废块匣 — 解析失败与刀口废块归档。

负宽口径：负宽块只落废块匣「草稿」，不入匣、不晋升；转正确认后
才允许一次入账，且负宽不得晋升为正式切削册。
"""

from __future__ import annotations

from typing import Any

from xorloom import db
from xorloom.comb.constants import SCRAP_REASON_LABELS


def box_scrap(
    feed_id: int | None,
    reason_code: str,
    detail: str | None = None,
    status: str = "boxed",
) -> int:
    """写入废块。status='draft' 表示草稿（负宽专用），'boxed' 为正式入匣。"""
    conn = db.connect()
    try:
        cur = conn.execute(
            "INSERT INTO scrap_blocks(feed_id, reason_code, detail, status) VALUES (?,?,?,?)",
            (feed_id, reason_code, detail, status),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def set_status(scrap_id: int, status: str) -> bool:
    conn = db.connect()
    try:
        cur = conn.execute(
            "UPDATE scrap_blocks SET status=? WHERE id=?", (status, scrap_id)
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def list_scrap(limit: int = 80, status: str | None = None) -> list[dict[str, Any]]:
    conn = db.connect()
    try:
        if status is None:
            rows = conn.execute(
                "SELECT id, feed_id, reason_code, detail, status, boxed_at "
                "FROM scrap_blocks ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, feed_id, reason_code, detail, status, boxed_at "
                "FROM scrap_blocks WHERE status=? ORDER BY id DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["reason_label"] = SCRAP_REASON_LABELS.get(r["reason_code"], r["reason_code"])
            out.append(item)
        return out
    finally:
        conn.close()


def scrap_stats() -> dict[str, int]:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT reason_code, COUNT(*) AS cnt FROM scrap_blocks GROUP BY reason_code"
        ).fetchall()
        return {r["reason_code"]: r["cnt"] for r in rows}
    finally:
        conn.close()
