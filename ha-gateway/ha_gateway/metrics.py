"""请求流量指标：在途数、RPS、P95 延迟。

只做内存统计，不落盘——进程重启即清零，这是"实时快照"语义。
第二阶段前端的数据球就靠这里：`inflight` -> 球的数量，`rps` -> 生成频率，
`p95` -> 节点/连线上的延迟提示。
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque


def _percentile(samples: list[float], q: float) -> float:
    """q 分位（0-1）。样本为空返回 0。"""
    if not samples:
        return 0.0
    s = sorted(samples)
    if len(s) == 1:
        return round(s[0], 1)
    idx = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return round(s[idx], 1)


class Metrics:
    def __init__(self, window_s: float = 60.0) -> None:
        self.window_s = window_s
        self._lock = threading.Lock()
        # 上游 -> 在途数
        self._up_inflight: dict[str, int] = defaultdict(int)
        # 上游 -> 最近窗口内的时间戳队列（RPS）与延迟样本
        self._up_events: dict[str, deque] = defaultdict(deque)
        # 延迟样本是"值"，不是时间戳：只按个数保留最近的若干条
        self._up_ttfb: dict[str, deque] = defaultdict(lambda: deque(maxlen=200))
        # 下游（客户端 -> 网关）整体
        self._down_inflight = 0
        self._down_events: deque = deque()
        self._down_ttfb: deque = deque(maxlen=200)
        self._up_errors: dict[str, int] = defaultdict(int)
        # inflight 保持"到首包为止"的原语义；streaming 单独覆盖整个回包周期。
        self._up_streaming: dict[str, int] = defaultdict(int)
        self._client_inflight: dict[str, int] = defaultdict(int)
        self._client_streaming: dict[str, int] = defaultdict(int)
        # 按协议泳道拆分的下游在途（多协议隔离的右腿指标）
        self._client_proto_inflight: dict[tuple[str, str], int] = defaultdict(int)
        self._client_proto_streaming: dict[tuple[str, str], int] = defaultdict(int)
        self._down_streaming = 0
        # 轻量增量事件给网页短轮询，避免为了动画反复取完整状态。
        self._flow_seq = 0
        self._flow_events: deque = deque(maxlen=200)

    # ---------- 采集 ----------

    def downstream_start(self, client_id: str = "", protocol: str = "") -> None:
        with self._lock:
            self._down_inflight += 1
            if client_id:
                self._client_inflight[client_id] += 1
                if protocol:
                    self._client_proto_inflight[(protocol, client_id)] += 1

    def downstream_end(
        self, ttfb_ms: float | None = None, client_id: str = "", protocol: str = ""
    ) -> None:
        with self._lock:
            self._down_inflight = max(0, self._down_inflight - 1)
            if client_id:
                self._client_inflight[client_id] = max(
                    0, self._client_inflight.get(client_id, 0) - 1
                )
                if protocol:
                    pk = (protocol, client_id)
                    self._client_proto_inflight[pk] = max(
                        0, self._client_proto_inflight.get(pk, 0) - 1
                    )
            now = time.monotonic()
            self._down_events.append(now)
            if ttfb_ms is not None:
                self._down_ttfb.append(ttfb_ms)
            self._trim(self._down_events)

    def upstream_start(self, upstream_id: str) -> None:
        with self._lock:
            self._up_inflight[upstream_id] += 1

    def upstream_abort(self, upstream_id: str) -> None:
        """连接阶段被取消：只回收在途计数，不记延迟、也不计错误。"""
        with self._lock:
            self._up_inflight[upstream_id] = max(
                0, self._up_inflight.get(upstream_id, 0) - 1
            )

    def upstream_end(
        self,
        upstream_id: str,
        ttfb_ms: float | None = None,
        ok: bool = True,
    ) -> None:
        with self._lock:
            self._up_inflight[upstream_id] = max(
                0, self._up_inflight.get(upstream_id, 0) - 1
            )
            now = time.monotonic()
            self._up_events[upstream_id].append(now)
            self._trim(self._up_events[upstream_id])
            if ttfb_ms is not None:
                self._up_ttfb[upstream_id].append(ttfb_ms)
            if not ok:
                self._up_errors[upstream_id] += 1

    def streaming_start(
        self, upstream_id: str, client_id: str = "", protocol: str = ""
    ) -> None:
        with self._lock:
            self._down_streaming += 1
            self._up_streaming[upstream_id] += 1
            if client_id:
                self._client_streaming[client_id] += 1
                if protocol:
                    self._client_proto_streaming[(protocol, client_id)] += 1
            self._record_flow_locked("stream", upstream_id, client_id, protocol=protocol)

    def streaming_end(
        self,
        upstream_id: str,
        client_id: str = "",
        *,
        ok: bool = True,
        kind: str = "",
        reason: str = "",
        protocol: str = "",
        ms: float | None = None,
    ) -> None:
        with self._lock:
            self._down_streaming = max(0, self._down_streaming - 1)
            self._up_streaming[upstream_id] = max(
                0, self._up_streaming.get(upstream_id, 0) - 1
            )
            if client_id:
                self._client_streaming[client_id] = max(
                    0, self._client_streaming.get(client_id, 0) - 1
                )
                if protocol:
                    pk = (protocol, client_id)
                    self._client_proto_streaming[pk] = max(
                        0, self._client_proto_streaming.get(pk, 0) - 1
                    )
            self._record_flow_locked(
                kind or ("done" if ok else "fail"),
                upstream_id,
                client_id,
                reason,
                protocol=protocol,
                ms=ms,
            )

    def flow_event(
        self,
        kind: str,
        upstream_id: str = "",
        client_id: str = "",
        reason: str = "",
        protocol: str = "",
        *,
        to: str = "",
        ms: float | None = None,
    ) -> None:
        with self._lock:
            self._record_flow_locked(
                kind, upstream_id, client_id, reason, protocol=protocol, to=to, ms=ms
            )

    def _record_flow_locked(
        self,
        kind: str,
        upstream_id: str,
        client_id: str = "",
        reason: str = "",
        protocol: str = "",
        to: str = "",
        ms: float | None = None,
    ) -> None:
        self._flow_seq += 1
        self._flow_events.append(
            {
                "seq": self._flow_seq,
                "ts": time.time(),
                "kind": kind,
                "upstream": upstream_id,
                # 切换目标通道 id（仅 switch 事件带）与耗时（毫秒，可为空）
                "to": to,
                "ms": round(ms, 1) if ms is not None else None,
                "client": client_id,
                "reason": reason,
                "protocol": protocol,
            }
        )

    def flow_events_since(self, seq: int, limit: int = 100) -> list[dict]:
        events, _ = self.flow_since(seq, limit)
        return events

    def flow_since(self, seq: int, limit: int = 100) -> tuple[list[dict], int]:
        """Return pending events and the matching cursor in one locked read.

        Reading events and the cursor separately can lose an event that arrives
        between the two calls: the client would advance past an event it never
        received.
        """
        with self._lock:
            out = [e for e in self._flow_events if e["seq"] > seq]
            return out[-limit:], self._flow_seq

    def flow_seq(self) -> int:
        with self._lock:
            return self._flow_seq

    def _trim(self, dq: deque) -> None:
        cutoff = time.monotonic() - self.window_s
        while dq and dq[0] < cutoff:
            dq.popleft()

    # ---------- 快照 ----------

    def snapshot(
        self,
        upstream_ids: list[str] | None = None,
        client_ids: list[str] | None = None,
    ) -> dict:
        with self._lock:
            now = time.monotonic()
            win = max(1.0, self.window_s)
            ups = {}
            ids = upstream_ids if upstream_ids is not None else list(self._up_inflight)
            for uid in ids:
                events = self._up_events.get(uid, deque())
                ttfb = list(self._up_ttfb.get(uid, deque()))
                ups[uid] = {
                    "inflight": self._up_inflight.get(uid, 0),
                    "streaming": self._up_streaming.get(uid, 0),
                    "rps": round(len(events) / win, 2),
                    "p95_ms": _percentile(ttfb, 0.95),
                    "errors": self._up_errors.get(uid, 0),
                }
            clients = {}
            ids = client_ids if client_ids is not None else list(self._client_inflight)
            for cid in ids:
                inflight = self._client_inflight.get(cid, 0)
                streaming = self._client_streaming.get(cid, 0)
                clients[cid] = {
                    "inflight": inflight,
                    "waiting": max(0, inflight - streaming),
                    "streaming": streaming,
                }
            clients_proto: dict[str, dict[str, dict]] = {}
            for (proto, cid), inflight in self._client_proto_inflight.items():
                streaming = self._client_proto_streaming.get((proto, cid), 0)
                clients_proto.setdefault(proto, {})[cid] = {
                    "inflight": inflight,
                    "waiting": max(0, inflight - streaming),
                    "streaming": streaming,
                }
            down_events = list(self._down_events)
            return {
                "window_s": self.window_s,
                "upstreams": ups,
                "clients": clients,
                "clients_proto": clients_proto,
                "gateway": {
                    "inflight": self._down_inflight,
                    "streaming": self._down_streaming,
                    "waiting": max(0, self._down_inflight - self._down_streaming),
                    "rps": round(len(down_events) / win, 2),
                    "p50_ms": _percentile(list(self._down_ttfb), 0.50),
                    "p95_ms": _percentile(list(self._down_ttfb), 0.95),
                },
            }

    def reset(self) -> None:
        with self._lock:
            self._up_inflight.clear()
            self._up_events.clear()
            self._up_ttfb.clear()
            self._down_inflight = 0
            self._down_events.clear()
            self._down_ttfb.clear()
            self._up_errors.clear()
            self._up_streaming.clear()
            self._client_inflight.clear()
            self._client_streaming.clear()
            self._client_proto_inflight.clear()
            self._client_proto_streaming.clear()
            self._down_streaming = 0
            self._flow_seq = 0
            self._flow_events.clear()
