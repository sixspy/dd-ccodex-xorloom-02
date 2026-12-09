"""主线：定长梳状块 + 异或校验带解析。

负块宽口径：头一旦判定为负宽，游标在原地钉死，不消费记录、不产出梳齿、
不出切削迹；负宽流只留废块草稿。
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

from xorloom.comb.constants import (
    COMB_MAGIC,
    HEADER_FIXED_WIDTH,
    MAX_TOOTH_INDEX,
    REGISTERED_BLACKBOX_VERSIONS,
    TOOTH_MAGIC,
)
from xorloom.comb.width import WidthCursor, read_block_width_be, validate_block_width
from xorloom.comb.xor_lane import diagnose_xor_lane, verify_record_parity


@dataclass(slots=True)
class CombHeader:
    version: int
    block_width: int
    spindle_id: int
    raw: bytes


@dataclass(slots=True)
class ToothRecord:
    index: int
    cut_seq: int
    tooth_no: int
    payload_decl_len: int
    payload: bytes
    parity_ok: bool
    offset: int


@dataclass(slots=True)
class CursorTrace:
    """游标可观测轨迹 — 供测试与页面确认负宽时游标钉住。

    `advanced` 是负宽到达前合法推进的字节数；`negative_advance` 是负宽块
    本体造成的推进（必须恒为 0）。`halted_at` 为负宽到达时游标所处偏移。
    """

    start_offset: int
    end_offset: int
    advanced: int
    halted_by: str | None = None
    halt_at: int | None = None
    negative_advance: int = 0

    @property
    def pinned(self) -> bool:
        return self.negative_advance == 0 and (self.halted_by is None or self.halted_by == "negative_width" or self.halted_by.startswith("header"))


@dataclass(slots=True)
class ParseOutcome:
    ok: bool
    header: CombHeader | None = None
    teeth: list[ToothRecord] = field(default_factory=list)
    scrap_reasons: list[str] = field(default_factory=list)
    trailing_garbage: bytes = b""
    messages: list[str] = field(default_factory=list)
    cursor_trace: CursorTrace | None = None
    rejected_width: int | None = None


def parse_comb_header(
    buf: bytes, endian: str = "big", buffer_cap: int | None = None
) -> tuple[CombHeader | None, str | None]:
    if len(buf) < HEADER_FIXED_WIDTH:
        return None, "header_short"
    raw = buf[:HEADER_FIXED_WIDTH]
    if raw[:4] != COMB_MAGIC:
        return None, "bad_comb_magic"
    if not verify_record_parity(raw):
        return None, "header_xor_fail"
    ver = struct.unpack(">H", raw[4:6])[0]
    if ver not in REGISTERED_BLACKBOX_VERSIONS:
        return None, "version_unregistered"
    # 有符号读取：负数走负宽拒收面，而不是被无符号解释成 width_overflow。
    width = read_block_width_be(raw, endian=endian)
    cap = buffer_cap if buffer_cap is not None else len(buf)
    ok, reason = validate_block_width(width, buffer_cap=cap)
    if not ok:
        return None, reason
    spindle_id = struct.unpack(">I", raw[8:12])[0]
    return CombHeader(version=ver, block_width=width, spindle_id=spindle_id, raw=raw), None


def parse_tooth_record(record: bytes, block_width: int, index: int, offset: int) -> ToothRecord | None:
    if block_width <= 0 or len(record) < block_width:
        return None
    body = record[:block_width]
    parity_ok = verify_record_parity(body)
    if body[:4] != TOOTH_MAGIC:
        return None
    cut_seq, tooth_no, payload_decl = struct.unpack(">HHH", body[4:10])
    payload_end = block_width - 1
    payload = body[10:payload_end]
    return ToothRecord(
        index=index,
        cut_seq=cut_seq,
        tooth_no=tooth_no,
        payload_decl_len=payload_decl,
        payload=payload[: min(len(payload), payload_decl)],
        parity_ok=parity_ok,
        offset=offset,
    )


def parse_comb_buffer(
    buf: bytes, endian: str = "big", buffer_cap: int | None = None
) -> ParseOutcome:
    out = ParseOutcome(ok=False)
    header, err = parse_comb_header(buf, endian=endian, buffer_cap=buffer_cap)
    if err:
        out.scrap_reasons.append(err)
        out.messages.append(f"header_error:{err}")
        if err == "negative_width":
            out.rejected_width = read_block_width_be(buf[:8], endian=endian)
            # 负宽到达时游标钉在此处，绝不从该块消费任何字节。
            out.cursor_trace = CursorTrace(
                start_offset=HEADER_FIXED_WIDTH,
                end_offset=HEADER_FIXED_WIDTH,
                advanced=0,
                halted_by="negative_width",
                halt_at=HEADER_FIXED_WIDTH,
                negative_advance=0,
            )
        else:
            # 其他头拒收同样是零推进，但不属负宽钉住语义。
            out.cursor_trace = CursorTrace(
                start_offset=HEADER_FIXED_WIDTH,
                end_offset=HEADER_FIXED_WIDTH,
                advanced=0,
                halted_by=err,
            )
        return out
    assert header is not None
    out.header = header
    start_offset = HEADER_FIXED_WIDTH
    cursor = WidthCursor(offset=start_offset, block_width=header.block_width, total_bytes=len(buf))
    idx = 0
    seen_teeth: set[int] = set()
    halted_by: str | None = None
    halt_at: int | None = None
    while cursor.can_read_record():
        start = cursor.offset
        chunk = buf[start : start + header.block_width]
        tooth = parse_tooth_record(chunk, header.block_width, idx, start)
        if tooth is None:
            out.scrap_reasons.append("invalid_tooth_magic")
            halted_by = "invalid_tooth_magic"
            halt_at = start
            break
        if not tooth.parity_ok:
            diag = diagnose_xor_lane(chunk)
            out.scrap_reasons.append("xor_mismatch")
            out.messages.append(f"xor_at_{diag.lane_index}")
        if tooth.tooth_no > MAX_TOOTH_INDEX:
            out.scrap_reasons.append("tooth_oob")
        if tooth.tooth_no in seen_teeth:
            out.scrap_reasons.append("tooth_overlap")
        seen_teeth.add(tooth.tooth_no)
        if tooth.payload_decl_len > len(tooth.payload):
            out.scrap_reasons.append("padding_lie")
        out.teeth.append(tooth)
        cursor.advance_one_record()
        idx += 1
    tail_start = cursor.offset
    if tail_start < len(buf):
        out.trailing_garbage = buf[tail_start:]
        if out.trailing_garbage:
            out.scrap_reasons.append("trailing_garbage")
    out.cursor_trace = CursorTrace(
        start_offset=start_offset,
        end_offset=cursor.offset,
        advanced=cursor.offset - start_offset,
        halted_by=halted_by,
        halt_at=halt_at,
    )
    out.ok = len(out.scrap_reasons) == 0 and len(out.teeth) > 0
    return out


def build_header_bytes(version: int, block_width: int, spindle_id: int) -> bytes:
    from xorloom.comb.xor_lane import compute_lane_parity

    raw = bytearray(HEADER_FIXED_WIDTH)
    raw[0:4] = COMB_MAGIC
    struct.pack_into(">H", raw, 4, version)
    struct.pack_into(">H", raw, 6, block_width & 0xFFFF)
    struct.pack_into(">I", raw, 8, spindle_id)
    raw[31] = compute_lane_parity(bytes(raw[:31]))
    return bytes(raw)


def build_tooth_record(
    block_width: int,
    cut_seq: int,
    tooth_no: int,
    payload: bytes,
) -> bytes:
    from xorloom.comb.xor_lane import compute_lane_parity

    raw = bytearray(block_width)
    raw[0:4] = TOOTH_MAGIC
    decl = min(len(payload), block_width - 11)
    struct.pack_into(">H", raw, 4, cut_seq)
    struct.pack_into(">H", raw, 6, tooth_no)
    struct.pack_into(">H", raw, 8, decl)
    raw[10 : 10 + decl] = payload[:decl]
    raw[block_width - 1] = compute_lane_parity(bytes(raw[: block_width - 1]))
    return bytes(raw)
