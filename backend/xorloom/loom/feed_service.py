"""梳状块投喂服务。

负宽口径（甲/乙两路共源）：
- 甲路径：负宽到达后游标必须停住、该齿在切削迹缺席、正式册零增。
- 乙路径：负宽块只留废块匣草稿，转正确认前游标不推进，正式册零增；
  转正后才允许一次入账，且负宽不得晋升。
"""

from __future__ import annotations

from typing import Any

from xorloom import db
from xorloom.comb.parser import parse_comb_buffer
from xorloom.scrap.box_service import box_scrap
from xorloom.spindle.trace_service import build_trace_from_feed, hex_to_bytes, store_feed


def ingest_hex_label(
    label: str,
    raw_hex: str,
    buffer_cap: int | None = None,
    loom_id: int | None = None,
    buffer_token: str | None = None,
) -> dict[str, Any]:
    raw = hex_to_bytes(raw_hex)
    # 内存尖峰闸：投喂流本身不得越线，越线直接拒收，不落任何推进面。
    from xorloom.heatperf.thermal_service import enforce_memory_ceiling

    cap_report = enforce_memory_ceiling(len(raw), loom_id=loom_id)
    if not cap_report["ok"]:
        feed_id = store_feed(label, raw)
        scrap_id = box_scrap(
            feed_id,
            "thermal_over",
            detail=f"{label} mem_peak_kb={cap_report['mem_peak_kb']}",
            status="boxed",
        )
        return {
            "feed_id": feed_id,
            "bytes": len(raw),
            "parse_ok": False,
            "scrap_reasons": ["thermal_over"],
            "scrap_draft_id": None,
            "scrap_boxed_id": scrap_id,
            "cursor_pinned": True,
            "cursor_advanced": 0,
            "trace": {"ok": False, "error": "thermal_over", "scrap_boxed_id": scrap_id},
            "thermal": cap_report,
        }

    feed_id = store_feed(label, raw)
    parsed = parse_comb_buffer(raw, buffer_cap=buffer_cap)

    draft_ids: list[int] = []
    boxed_ids: list[int] = []
    if parsed.scrap_reasons:
        for reason in sorted(set(parsed.scrap_reasons)):
            seg_status = "draft" if reason == "negative_width" else "boxed"
            sid = box_scrap(
                feed_id,
                reason,
                detail=label,
                status=seg_status,
            )
            if seg_status == "draft":
                draft_ids.append(sid)
            else:
                boxed_ids.append(sid)

    # 负宽争用闸：同一缓冲上的并发负宽只记一次，游标不得被推进两次。
    contention_reason: str | None = None
    contention_suppressed = False
    if "negative_width" in parsed.scrap_reasons and buffer_token:
        from xorloom.loom.buffer_lock import registry as buffer_registry

        accepted, c_reason = buffer_registry.note_negative_width(buffer_token, loom_id or 0)
        contention_reason = c_reason
        contention_suppressed = not accepted

    trace = build_trace_from_feed(feed_id, buffer_cap=buffer_cap)

    # 第二轴：每次投喂都落一条温升采样；负宽草稿未了结时该采样不得标齐套绿。
    # 判据与废块匣同源（未了结的 negative_width 草稿/确认块），不按单次流另立口径。
    from xorloom.heatperf.thermal_service import sample_memory

    sampled = sample_memory(
        loom_id or 1,
        cap_report["mem_peak_kb"],
        1024,
        [raw],
        block_width=parsed.header.block_width if parsed.header else parsed.rejected_width,
    )
    thermal = {**cap_report, **sampled}

    cursor_trace = parsed.cursor_trace
    cursor_pinned = bool(cursor_trace and cursor_trace.pinned)
    # 争用被抑制时，游标推进计数不得翻倍：仍报 0。
    cursor_advanced = 0 if contention_suppressed else (cursor_trace.advanced if cursor_trace else 0)
    return {
        "feed_id": feed_id,
        "bytes": len(raw),
        "parse_ok": parsed.ok,
        "scrap_reasons": parsed.scrap_reasons,
        "scrap_draft_id": draft_ids[0] if draft_ids else None,
        "scrap_draft_ids": draft_ids,
        "scrap_boxed_id": boxed_ids[0] if boxed_ids else None,
        "cursor_pinned": cursor_pinned,
        "cursor_advanced": cursor_advanced,
        "contention_reason": contention_reason,
        "contention_suppressed": contention_suppressed,
        "rejected_width": parsed.rejected_width,
        "trace": trace,
        "thermal": thermal,
    }


def promote_draft_scrap(scrap_id: int) -> dict[str, Any]:
    """草稿转正入账：负数宽只允许一次，且永远不晋升正式册。

    negative_width 草稿必须先经 `acknowledge_negative_draft` 转正确认，
    再转正为一次废块匣入账（status='boxed'）；正式册入口一律拒绝负宽。
    """
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT id, feed_id, reason_code, status FROM scrap_blocks WHERE id=?",
            (scrap_id,),
        ).fetchone()
        if not row:
            return {"ok": False, "error": "scrap_missing"}
        status = row["status"]
        if status == "boxed":
            return {"ok": False, "error": "already_promoted"}
        if status == "draft":
            return {"ok": False, "error": "correction_not_confirmed", "status": status}
        if status != "confirmed_negative":
            return {"ok": False, "error": "not_draft", "status": status}
        cur = conn.execute(
            "UPDATE scrap_blocks SET status='boxed' WHERE id=? AND status='confirmed_negative'",
            (scrap_id,),
        )
        conn.commit()
        if cur.rowcount == 0:
            return {"ok": False, "error": "already_promoted"}
        return {
            "ok": True,
            "scrap_id": scrap_id,
            "status": "boxed",
            "promoted_once": True,
            "formal_mutated": False,
            "promotable_to_formal": False,
        }
    finally:
        conn.close()


def acknowledge_negative_draft(scrap_id: int) -> dict[str, Any]:
    """负宽草稿的「转正确认」— 只确认，不推进游标、不入账、不晋升。

    转正确认前游标不得推进；确认后仍不得晋升正式册。
    """
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT id, reason_code, status FROM scrap_blocks WHERE id=?", (scrap_id,)
        ).fetchone()
        if not row:
            return {"ok": False, "error": "scrap_missing"}
        if row["status"] != "draft":
            return {"ok": False, "error": "not_draft", "status": row["status"]}
        if row["reason_code"] != "negative_width":
            return {"ok": False, "error": "not_negative_width"}
        cur = conn.execute(
            "UPDATE scrap_blocks SET status='confirmed_negative' WHERE id=? AND status='draft'",
            (scrap_id,),
        )
        conn.commit()
        if cur.rowcount == 0:
            return {"ok": False, "error": "already_confirmed"}
        return {
            "ok": True,
            "scrap_id": scrap_id,
            "status": "confirmed_negative",
            "cursor_advanced": 0,
            "formal_mutated": False,
        }
    finally:
        conn.close()


def list_feeds(limit: int = 40) -> list[dict[str, Any]]:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT id, label, byte_len, created_at FROM comb_feeds ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()
