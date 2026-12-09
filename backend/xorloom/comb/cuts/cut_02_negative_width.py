"""第十五刀占位之第 2 刀：负块宽禁推进梳齿游标"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from xorloom.cut_registry import cut_meta, record_pending

router = APIRouter(tags=["cuts"])


class CutPayload(BaseModel):
    sample_hex: str | None = Field(default=None, description="可选样例十六进制流")
    note: str | None = None
    loom_id: int | None = None
    buffer_cap: int | None = None


@router.get("/api/cuts/02/info")
def cut_info() -> dict[str, Any]:
    meta = cut_meta(2)
    return {"cut": meta, "status": "stub", "writes_formal": False}


@router.get("/api/cuts/02/sample")
def cut_sample() -> dict[str, Any]:
    """负宽样例流：头块宽按有符号 16 位为 -48，记录按 48 字节定长铺设。"""
    from xorloom.comb.parser import build_header_bytes, build_tooth_record

    bw = 48
    header = bytearray(build_header_bytes(2, bw, 9011))
    # 负宽的真实编码：0xFFD0
    header[6:8] = (-bw & 0xFFFF).to_bytes(2, "big")
    from xorloom.comb.xor_lane import compute_lane_parity

    header[31] = compute_lane_parity(bytes(header[:31]))
    body = b"".join(build_tooth_record(bw, i + 1, i + 1, b"P%d" % i) for i in range(7))
    stream = bytes(header) + body
    return {
        "cut_no": 2,
        "signed_width": -bw,
        "unsigned_width": bw & 0xFFFF,
        "bytes": len(stream),
        "raw_hex": stream.hex(),
    }


@router.post("/api/cuts/02/run")
def cut_run(body: CutPayload) -> dict[str, Any]:
    run_id = record_pending(2, body.model_dump())
    meta = cut_meta(2) or {}
    return {
        "status": "pending",
        "run_id": run_id,
        "cut_no": 2,
        "code": meta.get("code"),
        "title": meta.get("title"),
        "formal_mutated": False,
        "hint": "负块宽禁推进梳齿游标",
    }


def diagnose_buffer(buf: bytes) -> dict[str, Any]:
    """供单元测试与沙箱调用的离线诊断钩 — 负宽时钉住游标。"""
    from xorloom.comb.parser import parse_comb_buffer
    from xorloom.comb.width import read_block_width_be

    signed_width = read_block_width_be(buf) if len(buf) >= 8 else None
    parsed = parse_comb_buffer(buf)
    cursor = parsed.cursor_trace
    return {
        "cut_no": 2,
        "code": "negative_width",
        "byte_len": len(buf),
        "pending_only": True,
        "signed_width": signed_width,
        "rejected_width": parsed.rejected_width,
        "cursor_advanced": cursor.advanced if cursor else 0,
        "cursor_pinned": cursor.pinned if cursor else True,
        "teeth": len(parsed.teeth),
        "scrap_reasons": parsed.scrap_reasons,
    }
