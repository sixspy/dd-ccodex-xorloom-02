"""温升内存板 — XOR _lane _digest 与齐套绿。

第二轴：负宽循环轰炸时内存尖峰不得越线，服务保持稳定可响应。
负宽草稿不得被涂成稳定绿：只有真实低于阈值且无负宽拒收时才允许 kit_green。
"""

from __future__ import annotations

from typing import Any

from xorloom import db
from xorloom.comb.xor_lane import xor_lane_over_buffer

# 服务受理的单次投喂内存上限（kb）— 与 MAX_BUFFER_BYTES 同量级。
MEMORY_CEILING_KB = 2048


def enforce_memory_ceiling(byte_len: int, loom_id: int | None = None) -> dict[str, Any]:
    """按字节量估算内存峰值，越线即拒收（不落游标推进面）。"""
    mem_peak_kb = max(1, (byte_len + 1023) // 1024)
    ok = mem_peak_kb <= MEMORY_CEILING_KB
    return {
        "ok": ok,
        "mem_peak_kb": mem_peak_kb,
        "ceiling_kb": MEMORY_CEILING_KB,
        "loom_id": loom_id,
    }


def negative_width_on_hold() -> bool:
    """负宽拒收面是否有未了结的草稿/确认块（与废块匣同源）。"""
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM scrap_blocks "
            "WHERE reason_code='negative_width' AND status IN ('draft','confirmed_negative')"
        ).fetchone()
        return bool(row and row["c"])
    finally:
        conn.close()


def sample_memory(
    loom_id: int,
    mem_kb: int,
    threshold_kb: int,
    chunks: list[bytes],
    negative_width_present: bool | None = None,
    block_width: int | None = None,
) -> dict[str, Any]:
    if negative_width_present is None:
        negative_width_present = negative_width_on_hold()
    digest = xor_lane_over_buffer(chunks)
    # 假绿修正：负宽草稿在场时，无论内存读数多低都不得标稳定绿。
    kit_green = 1 if (mem_kb <= threshold_kb and not negative_width_present) else 0
    # 负宽块不得反推成 0 kb 的「稳定绿」读数。
    if block_width is not None and block_width <= 0:
        kit_green = 0
    conn = db.connect()
    try:
        cur = conn.execute(
            "INSERT INTO thermal_samples(loom_id, mem_kb, threshold_kb, xor_digest_hex, kit_green) "
            "VALUES (?,?,?,?,?)",
            (loom_id, mem_kb, threshold_kb, digest.hex(), kit_green),
        )
        conn.commit()
        return {
            "id": cur.lastrowid,
            "loom_id": loom_id,
            "mem_kb": mem_kb,
            "threshold_kb": threshold_kb,
            "kit_green": bool(kit_green),
            "negative_width_present": negative_width_present,
            "xor_digest_hex": digest.hex(),
        }
    finally:
        conn.close()


def board_rows(limit: int = 60) -> list[dict[str, Any]]:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT id, loom_id, mem_kb, threshold_kb, xor_digest_hex, kit_green, sampled_at "
            "FROM thermal_samples ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def board_status() -> dict[str, Any]:
    """板面终态摘要 — 与废块匣同源：未了结负宽草稿在场则不得显示稳定绿。"""
    conn = db.connect()
    try:
        on_hold = conn.execute(
            "SELECT COUNT(*) AS c FROM scrap_blocks "
            "WHERE reason_code='negative_width' AND status IN ('draft','confirmed_negative')"
        ).fetchone()["c"]
        boxed_neg = conn.execute(
            "SELECT COUNT(*) AS c FROM scrap_blocks "
            "WHERE reason_code='negative_width' AND status='boxed'"
        ).fetchone()["c"]
        latest = conn.execute(
            "SELECT id, loom_id, mem_kb, threshold_kb, kit_green, sampled_at "
            "FROM thermal_samples ORDER BY id DESC LIMIT 1"
        ).fetchone()
        latest_s = dict(latest) if latest else None
    finally:
        conn.close()
    board_green = bool(latest_s and latest_s["kit_green"]) and on_hold == 0
    return {
        "negative_width_on_hold": int(on_hold),
        "negative_width_boxed": int(boxed_neg),
        "latest_sample": latest_s,
        "board_green": board_green,
        "same_source": "scrap_blocks#negative_width",
    }


def latest_kit_status(loom_id: int) -> dict[str, Any] | None:
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT mem_kb, threshold_kb, kit_green, sampled_at FROM thermal_samples "
            "WHERE loom_id=? ORDER BY id DESC LIMIT 1",
            (loom_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()
