"""双织机同缓冲争用 — 内存闸（不写正式）。

争用失败现象：两路织机同时送负宽，游标被推进两次。负宽是幂等拒收面：
同一缓冲上的负宽投喂只记一次拒收，游标推进计数不得因并发翻倍。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

from xorloom import db


@dataclass
class BufferLease:
    token: str
    loom_id: int
    holder: str
    negative_width_accepted: int = 0
    negative_width_suppressed: int = 0


class BufferRegistry:
    def __init__(self) -> None:
        self._leases: dict[str, BufferLease] = {}
        self._lock = threading.Lock()

    def try_acquire(self, token: str, loom_id: int, holder: str) -> tuple[bool, str]:
        with self._lock:
            if token in self._leases:
                other = self._leases[token]
                if other.loom_id != loom_id:
                    return False, "loom_contention"
                return True, "same_loom_refresh"
            self._leases[token] = BufferLease(token=token, loom_id=loom_id, holder=holder)
            return True, "acquired"

    def release(self, token: str, loom_id: int) -> bool:
        with self._lock:
            lease = self._leases.get(token)
            if not lease or lease.loom_id != loom_id:
                return False
            del self._leases[token]
            return True

    def note_negative_width(self, token: str, loom_id: int) -> tuple[bool, str]:
        """负宽拒收的争用闸：同一缓冲上并发负宽只记一次，不推进两次。

        返回 (第一受理, 说明)。second 路返回 False + 'contention_suppressed'，
        游标推进计数保持不变。
        """
        with self._lock:
            lease = self._leases.get(token)
            if lease is None:
                return True, "no_lease"
            if lease.loom_id != loom_id:
                return False, "loom_contention"
            if lease.negative_width_accepted == 0:
                lease.negative_width_accepted = 1
                return True, "first_negative_width"
            lease.negative_width_suppressed += 1
            return False, "contention_suppressed"

    def snapshot(self) -> list[dict]:
        with self._lock:
            return [
                {
                    "token": l.token,
                    "loom_id": l.loom_id,
                    "holder": l.holder,
                    "negative_width_accepted": l.negative_width_accepted,
                    "negative_width_suppressed": l.negative_width_suppressed,
                }
                for l in self._leases.values()
            ]


registry = BufferRegistry()


def active_loom_sessions() -> list[dict]:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT id, loom_name, buffer_token, active, started_at FROM loom_sessions WHERE active=1"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()