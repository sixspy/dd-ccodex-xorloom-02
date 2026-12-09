"""正式切削册 — 默认只读晋升占位。

负宽口径：负宽相关迹 `preview_ok=False`，`propose_book` 一律拒绝；
即使有人直接调用负宽迹，也不得晋升正式册。转正后才允许一次入账且负宽不得晋升。
"""

from __future__ import annotations

import json
from typing import Any

from xorloom import db


NEGATIVE_WIDTH_REASONS = frozenset({"negative_width"})


def list_formal_books(limit: int = 40) -> list[dict[str, Any]]:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT id, trace_id, book_no, version, status, promoted_at FROM formal_cuts ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _trace_has_negative_width(summary: dict[str, Any] | None) -> bool:
    if not summary:
        return False
    reasons = summary.get("scrap_reasons") or []
    return any(r in NEGATIVE_WIDTH_REASONS for r in reasons)


def propose_book(trace_id: int, book_no: str, version: int) -> dict[str, Any]:
    """晋升正式册入口 — 母仓只落草稿行；负宽迹连草稿也不落。"""
    conn = db.connect()
    try:
        trace = conn.execute(
            "SELECT id, preview_ok, summary_json FROM cut_traces WHERE id=?", (trace_id,)
        ).fetchone()
        if not trace:
            return {"ok": False, "error": "trace_missing"}
        summary = json.loads(trace["summary_json"]) if trace["summary_json"] else None
        if _trace_has_negative_width(summary):
            return {
                "ok": False,
                "error": "negative_width_cannot_promote",
                "status": "rejected",
                "formal_mutated": False,
            }
        if not trace["preview_ok"]:
            return {"ok": False, "error": "preview_not_green", "status": "pending"}
        cur = conn.execute(
            "INSERT INTO formal_cuts(trace_id, book_no, version, status) VALUES (?,?,?, 'draft')",
            (trace_id, book_no, version),
        )
        conn.commit()
        return {"ok": True, "formal_id": cur.lastrowid, "status": "draft"}
    finally:
        conn.close()


def book_with_trace(formal_id: int) -> dict[str, Any] | None:
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT f.id, f.trace_id, f.book_no, f.version, f.status, f.promoted_at, t.summary_json "
            "FROM formal_cuts f LEFT JOIN cut_traces t ON t.id=f.trace_id WHERE f.id=?",
            (formal_id,),
        ).fetchone()
        if not row:
            return None
        data = dict(row)
        if row["summary_json"]:
            data["trace_summary"] = json.loads(row["summary_json"])
        data.pop("summary_json", None)
        return data
    finally:
        conn.close()
