"""驾驶舱二期修复回归：flow 事件目标/耗时、P50、冷却剩余、自定义 Key、设置实时同步。"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time

import aiohttp

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ha_gateway.app import HaApp  # noqa: E402
from ha_gateway.failover import UpstreamSelector  # noqa: E402
from ha_gateway.health import HealthMonitor  # noqa: E402
from ha_gateway.metrics import Metrics  # noqa: E402
from ha_gateway.models import Settings  # noqa: E402
from ha_gateway.webui import _short_key  # noqa: E402


def test_flow_event_carries_target_and_elapsed():
    m = Metrics()
    m.flow_event("fail", "u1", "c1", "http_500", protocol="openai-responses")
    m.flow_event(
        "switch",
        "u1",
        "c1",
        "upstream_5xx",
        protocol="openai-responses",
        to="u2",
        ms=412.34,
    )
    evs, cur = m.flow_since(0)
    assert cur == 2 and len(evs) == 2
    assert evs[0]["to"] == "" and evs[0]["ms"] is None
    assert evs[1]["to"] == "u2"
    assert evs[1]["ms"] == 412.3
    assert evs[1]["protocol"] == "openai-responses"


def test_snapshot_has_p50():
    m = Metrics()
    for i in range(100):
        m.downstream_start()
        m.downstream_end(float(i))
    snap = m.snapshot([])
    assert snap["gateway"]["p50_ms"] == 50.0
    assert snap["gateway"]["p95_ms"] == 94.0
    assert Metrics().snapshot([])["gateway"]["p50_ms"] == 0.0


def test_selector_cooldown_remaining():
    s = Settings(min_residency_s=0.6)
    sel = UpstreamSelector(s, HealthMonitor(s))
    assert sel.cool_remaining("u1") == 0.0
    sel.mark_failure("u1")
    left = sel.cool_remaining("u1")
    assert 0.0 < left <= 0.6, left
    time.sleep(0.65)
    assert sel.cool_remaining("u1") == 0.0


def test_web_custom_key_cooldown_and_settings_sync():
    async def run():
        with tempfile.TemporaryDirectory() as d:
            app = HaApp(os.path.join(d, "ha.db"))
            app.settings.listen_host = "127.0.0.1"
            app.settings.listen_port = 10970
            app.settings.web_host = "127.0.0.1"
            app.settings.web_port = 10971
            app.settings.protocols = ["openai-responses", "openai-chat", "anthropic"]
            app.start()
            await asyncio.sleep(0.5)
            base = "http://127.0.0.1:10971"
            data_base = "http://127.0.0.1:10970"
            try:
                async with aiohttp.ClientSession() as sess:
                    # --- 自定义下游 Key ---
                    async with sess.post(
                        base + "/api/keys",
                        json={"label": "太短", "key": "sk-123"},
                    ) as r:
                        assert r.status == 400, r.status

                    async with sess.post(
                        base + "/api/keys",
                        json={"label": "粘贴", "key": "sk-my-own-key-0001"},
                    ) as r:
                        assert r.status == 200, r.status
                        out = await r.json()
                        assert out["key"] == "sk-my-own-key-0001", out

                    async with sess.post(
                        base + "/api/keys",
                        json={"label": "重复", "key": "sk-my-own-key-0001"},
                    ) as r:
                        assert r.status == 409, r.status

                    async with sess.post(
                        base + "/api/keys",
                        json={"label": "自动"},
                    ) as r:
                        assert r.status == 200, r.status
                        auto_key = (await r.json())["key"]
                        assert auto_key.startswith("sk_own_"), auto_key

                    # --- 上游 cooldown_s 字段 ---
                    async with sess.post(
                        base + "/api/upstreams",
                        json={
                            "name": "u1",
                            "base_url": "http://127.0.0.1:1",
                            "api_key": "sk-up-0001",
                            "protocols": ["openai-responses"],
                        },
                    ) as r:
                        uid = (await r.json())["id"]
                    async with sess.get(base + "/api/state") as r:
                        st = await r.json()
                    assert all("cooldown_s" in u for u in st["upstreams"]), st["upstreams"]
                    assert any(k["key"] == "sk-my-own-key-0001" for k in st["keys"])
                    assert any(k["key"] == auto_key for k in st["keys"])
                    # 凭据掩码：首 4 + *** + 尾 4（过短只露尾 2）
                    u1 = next(u for u in st["upstreams"] if u["id"] == uid)
                    assert u1["key_mask"] == "sk-u***0001", u1
                    assert _short_key("ab") == "***ab"
                    # 点击展开完整 key（独立只读接口），未知 id 404
                    async with sess.get(base + f"/api/upstreams/{uid}/key") as r:
                        assert r.status == 200, r.status
                        assert (await r.json())["key"] == "sk-up-0001"
                    async with sess.get(base + "/api/upstreams/nope/key") as r:
                        assert r.status == 404, r.status
                    # 卡片模型下拉写回：PUT {model} 只换模型，端址与 key 不动
                    async with sess.put(base + f"/api/upstreams/{uid}", json={"model": "m-2"}) as r:
                        assert r.status == 200, r.status
                    async with sess.get(base + "/api/state") as r:
                        st2 = await r.json()
                    u1b = next(u for u in st2["upstreams"] if u["id"] == uid)
                    assert u1b["model"] == "m-2", u1b
                    assert u1b["base_url"] == u1["base_url"], u1b
                    assert u1b["key_mask"] == u1["key_mask"], u1b

                    # 注入一次失败冷却，state 应能看到 >0 的剩余秒数
                    app.settings.min_residency_s = 30.0
                    app.gateway.selector.mark_failure(uid)
                    async with sess.get(base + "/api/state") as r:
                        st = await r.json()
                    cool = next(u["cooldown_s"] for u in st["upstreams"] if u["id"] == uid)
                    assert cool > 0, cool

                    # --- 设置实时同步：只留 responses，chat 数据面立刻 404 ---
                    async with sess.put(
                        base + "/api/settings",
                        json={"protocols": ["openai-responses"]},
                    ) as r:
                        assert r.status == 200, r.status
                        assert (await r.json())["protocols"] == ["openai-responses"]
                    assert app.gateway.settings is app.settings
                    assert app.gateway.selector.settings is app.settings
                    assert list(app.gateway.settings.protocols) == ["openai-responses"]

                    async with sess.post(
                        data_base + "/v1/chat/completions",
                        headers={"Authorization": "Bearer " + auto_key},
                        json={"model": "m-1", "messages": [{"role": "user", "content": "hi"}]},
                    ) as r:
                        body = await r.json()
                        assert r.status == 404, (r.status, body)
                        assert body["error"]["code"] == "protocol_disabled", body
            finally:
                app.stop()
                app.storage.close()
                await asyncio.sleep(0.2)

    asyncio.run(run())
