"""流量指标：在途数 / RPS / P95。"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile

import aiohttp
from aiohttp import web

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ha_gateway.metrics import Metrics  # noqa: E402
from test_e2e import FakeUpstream, _call, _make_app  # noqa: E402


def test_snapshot_empty():
    m = Metrics()
    snap = m.snapshot([])
    assert snap["gateway"]["inflight"] == 0
    assert snap["gateway"]["streaming"] == 0
    assert snap["gateway"]["waiting"] == 0
    assert snap["gateway"]["rps"] == 0
    assert snap["upstreams"] == {}


def test_percentile():
    m = Metrics()
    for i in range(100):
        m.downstream_start()
        m.downstream_end(float(i))
    snap = m.snapshot([])
    assert snap["gateway"]["p95_ms"] == 94.0  # 最近秩法：0..99 的第 95 名
    assert snap["gateway"]["inflight"] == 0
    assert snap["gateway"]["rps"] > 0


def test_inflight_visible_during_request():
    async def run():
        with tempfile.TemporaryDirectory() as d:
            slow = FakeUpstream("slow")
            slow.delay = 0.6
            await slow.start()
            try:
                app = await _make_app(d, [slow], 10921)
                app.start()
                try:
                    task = asyncio.create_task(_call(app, "/v1/responses"))
                    await asyncio.sleep(0.25)
                    snap = app.gateway.metrics.snapshot(["u0"])
                    assert snap["gateway"]["inflight"] == 1, snap
                    assert snap["upstreams"]["u0"]["inflight"] == 1, snap
                    status, _ = await task
                    assert status == 200
                    snap2 = app.gateway.metrics.snapshot(["u0"])
                    assert snap2["gateway"]["inflight"] == 0, snap2
                    assert snap2["upstreams"]["u0"]["inflight"] == 0, snap2
                    assert snap2["upstreams"]["u0"]["rps"] > 0
                    assert snap2["upstreams"]["u0"]["p95_ms"] > 0
                finally:
                    app.stop()
                    app.storage.close()
                    await asyncio.sleep(0.2)
            finally:
                await slow.stop()

    asyncio.run(run())


def test_error_attempt_counted_as_error():
    async def run():
        with tempfile.TemporaryDirectory() as d:
            bad = FakeUpstream("bad")
            bad.status = 500
            bad.body = b'{"error":{"message":"boom"}}'
            await bad.start()
            try:
                app = await _make_app(d, [bad], 10922)
                app.start()
                try:
                    status, _ = await _call(app, "/v1/responses")
                    assert status == 502
                    snap = app.gateway.metrics.snapshot(["u0"])
                    assert snap["upstreams"]["u0"]["errors"] == 1, snap
                    assert snap["gateway"]["inflight"] == 0, snap
                finally:
                    app.stop()
                    app.storage.close()
                    await asyncio.sleep(0.2)
            finally:
                await bad.stop()

    asyncio.run(run())


def test_streaming_counts_cover_waiting_and_done():
    m = Metrics()
    m.downstream_start("client")
    m.upstream_start("u0")
    assert m.snapshot(["u0"], ["client"])["upstreams"]["u0"]["inflight"] == 1
    assert m.snapshot(["u0"], ["client"])["clients"]["client"]["waiting"] == 1

    m.streaming_start("u0", "client")
    snap = m.snapshot(["u0"], ["client"])
    assert snap["gateway"]["inflight"] == 1, snap
    assert snap["gateway"]["streaming"] == 1, snap
    assert snap["gateway"]["waiting"] == 0, snap
    assert snap["clients"]["client"] == {
        "inflight": 1,
        "waiting": 0,
        "streaming": 1,
    }
    assert snap["upstreams"]["u0"]["inflight"] == 1
    assert snap["upstreams"]["u0"]["streaming"] == 1
    assert [e["kind"] for e in m.flow_events_since(0)] == ["stream"]

    m.streaming_end("u0", "client")
    m.upstream_end("u0", 12.0)
    m.downstream_end(12.0, client_id="client")
    snap = m.snapshot(["u0"], ["client"])
    assert snap["gateway"]["streaming"] == 0
    assert snap["gateway"]["waiting"] == 0
    assert snap["gateway"]["inflight"] == 0
    assert snap["clients"]["client"]["streaming"] == 0
    assert snap["upstreams"]["u0"]["streaming"] == 0
    assert [e["kind"] for e in m.flow_events_since(0)] == ["stream", "done"]


def test_streaming_waits_for_first_payload_after_headers():
    async def run():
        with tempfile.TemporaryDirectory() as d:
            slow = FakeUpstream("slow")

            async def handle(request):
                await request.read()
                resp = web.StreamResponse(
                    status=200, headers={"Content-Type": "text/event-stream"}
                )
                await resp.prepare(request)
                await asyncio.sleep(0.4)
                await resp.write(b"data: first\n\n")
                await resp.write_eof()
                return resp

            original = slow._handle
            slow._handle = handle
            await slow.start()
            try:
                app = await _make_app(d, [slow], 10926)
                app.start()
                try:
                    task = asyncio.create_task(_call(app, "/v1/responses"))
                    await asyncio.sleep(0.15)
                    snap = app.gateway.metrics.snapshot(["u0"])
                    assert snap["upstreams"]["u0"]["inflight"] == 1, snap
                    assert snap["upstreams"]["u0"]["streaming"] == 0, snap
                    assert snap["gateway"]["waiting"] == 1, snap
                    assert snap["gateway"]["streaming"] == 0, snap
                    status, _ = await task
                    assert status == 200
                finally:
                    app.stop()
                    app.storage.close()
                    await asyncio.sleep(0.2)
            finally:
                slow._handle = original
                await slow.stop()

    asyncio.run(run())


def test_streaming_end_distinguishes_failure_and_cancel():
    m = Metrics()
    m.streaming_start("u0", "client")
    m.streaming_end("u0", "client", kind="fail", reason="stream_break")
    m.streaming_start("u0", "client")
    m.streaming_end("u0", "client", kind="cancel", reason="cancelled")
    events = m.flow_events_since(0)
    assert [e["kind"] for e in events] == ["stream", "fail", "stream", "cancel"]
    assert events[1]["reason"] == "stream_break"
    assert events[3]["reason"] == "cancelled"
    assert m.snapshot(["u0"], ["client"])["gateway"]["streaming"] == 0


def test_flow_events_are_incremental():
    m = Metrics()
    m.flow_event("fail", "u0", reason="connect_fail")
    first = m.flow_events_since(0)
    assert len(first) == 1
    assert m.flow_events_since(m.flow_seq()) == []
    m.flow_event("done", "u0")
    nxt = m.flow_events_since(first[0]["seq"])
    assert [e["kind"] for e in nxt] == ["done"]


def test_models_request_does_not_leak_inflight():
    async def run():
        with tempfile.TemporaryDirectory() as d:
            up = FakeUpstream("u")
            await up.start()
            try:
                app = await _make_app(d, [up], 10923)
                app.start()
                try:
                    async with aiohttp.ClientSession() as sess:
                        async with sess.get(
                            f"http://127.0.0.1:{app.settings.listen_port}/v1/models",
                            headers={"authorization": f"Bearer {app._test_key}"},
                        ) as resp:
                            assert resp.status == 200
                    snap = app.gateway.metrics.snapshot(["u0"])
                    assert snap["gateway"]["inflight"] == 0, snap
                    assert snap["upstreams"]["u0"]["inflight"] == 0, snap
                finally:
                    app.stop()
                    app.storage.close()
                    await asyncio.sleep(0.2)
            finally:
                await up.stop()

    asyncio.run(run())


def test_failed_response_emits_one_fail_event():
    async def run():
        with tempfile.TemporaryDirectory() as d:
            up = FakeUpstream("bad")
            up.status = 500
            up.body = b'{"error":{"message":"boom"}}'
            await up.start()
            try:
                app = await _make_app(d, [up], 10924)
                app.start()
                try:
                    status, _ = await _call(app, "/v1/responses")
                    assert status == 502
                    events = app.gateway.metrics.flow_events_since(0)
                    failures = [
                        e for e in events if e["kind"] == "fail" and e["upstream"] == "u0"
                    ]
                    assert len(failures) == 1, events
                    assert failures[0]["reason"] == "http_500"
                finally:
                    app.stop()
                    app.storage.close()
                    await asyncio.sleep(0.2)
            finally:
                await up.stop()

    asyncio.run(run())


def test_downstream_disconnect_cancel_reaches_flow_events():
    async def run():
        with tempfile.TemporaryDirectory() as d:
            slow = FakeUpstream("slow")

            async def endless(request):
                await request.read()
                resp = web.StreamResponse(
                    status=200, headers={"Content-Type": "text/event-stream"}
                )
                await resp.prepare(request)
                await resp.write(b"data: first\n\n")
                i = 0
                try:
                    while True:
                        await resp.write(f"data: {i}\n\n".encode())
                        i += 1
                        await asyncio.sleep(0.02)
                except (ConnectionResetError, ConnectionError):
                    return resp

            original = slow._handle
            slow._handle = endless
            await slow.start()
            try:
                app = await _make_app(d, [slow], 10925)
                app.start()
                try:
                    sess = aiohttp.ClientSession()
                    resp = await sess.post(
                        "http://127.0.0.1:10925/v1/responses",
                        json={"stream": True},
                        headers={"authorization": f"Bearer {app._test_key}"},
                    )
                    await resp.content.read(8)
                    resp.close()
                    await sess.close()
                    await asyncio.sleep(0.5)
                    events = app.gateway.metrics.flow_events_since(0)
                    kinds = [e["kind"] for e in events]
                    assert "cancel" in kinds, events
                    snap = app.gateway.metrics.snapshot(["u0"])
                    assert snap["gateway"]["inflight"] == 0, snap
                    assert snap["gateway"]["streaming"] == 0, snap
                finally:
                    app.stop()
                    app.storage.close()
                    await asyncio.sleep(0.2)
            finally:
                slow._handle = original
                await slow.stop()

    asyncio.run(run())


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
