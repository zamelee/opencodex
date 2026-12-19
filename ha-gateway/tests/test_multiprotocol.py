"""多协议并行隔离：三泳道数据面、鉴权、模型清单归属与按泳道路由。"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile

import aiohttp
from aiohttp import web

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ha_gateway.app import HaApp  # noqa: E402
from ha_gateway.models import Upstream  # noqa: E402
from ha_gateway.urlnorm import group_key, site_root  # noqa: E402


class ProtoUpstream:
    """记录每个请求的路径/头/请求体，并返回可定制的 JSON。"""

    def __init__(self, name: str, models: list[str] | None = None) -> None:
        self.name = name
        self.models = models or []
        self.requests: list[dict] = []
        self.runner = None
        self.port = 0

    async def start(self) -> str:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handle)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = self.runner.addresses[0][1]
        return f"http://127.0.0.1:{self.port}"

    async def stop(self) -> None:
        if self.runner is not None:
            await self.runner.cleanup()

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        body = await request.read()
        self.requests.append(
            {
                "method": request.method,
                "path": request.path,
                "headers": {k.lower(): v for k, v in request.headers.items()},
                "body": body,
            }
        )
        if request.method == "GET" and request.path.rstrip("/").endswith("models"):
            return web.json_response(
                {"object": "list", "data": [{"id": m} for m in self.models]}
            )
        return web.json_response({"ok": True, "upstream": self.name, "path": request.path})


def _start(app: HaApp, port: int) -> None:
    app.settings.listen_host = "127.0.0.1"
    app.settings.listen_port = port
    app.settings.web_host = "127.0.0.1"
    app.settings.web_port = port + 1
    app.start()


async def _req(port: int, method: str, path: str, *, headers=None, json_body=None):
    async with aiohttp.ClientSession() as sess:
        async with sess.request(
            method,
            f"http://127.0.0.1:{port}{path}",
            headers=headers or {},
            json=json_body,
        ) as resp:
            text = await resp.text()
            try:
                data = await resp.json(content_type=None)
            except Exception:
                data = None
            return resp.status, data, text


async def _wait_ready(port: int, path: str = "/v1/models", headers=None) -> None:
    for _ in range(30):
        try:
            async with aiohttp.ClientSession() as sess:
                async with sess.get(
                    f"http://127.0.0.1:{port}{path}", headers=headers or {}
                ) as r:
                    await r.read()
                    return
        except Exception:
            await asyncio.sleep(0.1)


def _add_proto_upstream(app: HaApp, name: str, proto: str, base: str, key: str, uid: str):
    return app.storage.add_upstream(
        Upstream(
            id=uid,
            name=name,
            provider="fake",
            base_url=base,
            api_key=key,
            protocol=proto,
        )
    )


def test_urlnorm_site_root_and_group_key():
    """同源判定：剥掉版本段与接口特征词后剩端址根；同根同 key 才算同组。"""
    assert site_root("https://relay.one/v1beta/openai") == "https://relay.one"
    assert site_root("https://relay.one/v1") == "https://relay.one"
    assert site_root("https://relay.one/v1/messages") == "https://relay.one"
    assert site_root("https://relay.one") == "https://relay.one"
    assert site_root("https://relay.one/v1/chat/completions") == "https://relay.one"
    assert site_root("https://relay.one/api/v1") == "https://relay.one/api"
    g1 = group_key("https://relay.one/v1beta/openai", "sk-1")
    g2 = group_key("https://relay.one", "sk-1")
    g3 = group_key("https://relay.one/v1", "sk-2")
    assert g1 == g2 and g1 != g3
    assert group_key("", "") == ""


def test_three_protocols_parallel_and_isolated():
    async def run():
        with tempfile.TemporaryDirectory() as d:
            ups = {
                "openai-responses": ProtoUpstream("resp"),
                "openai-chat": ProtoUpstream("chat"),
                "anthropic": ProtoUpstream("anth"),
            }
            for u in ups.values():
                await u.start()
            port = 10951
            app = HaApp(os.path.join(d, "ha.db"))
            app.settings.protocols = [
                "openai-responses",
                "openai-chat",
                "anthropic",
            ]
            for proto, fu in ups.items():
                _add_proto_upstream(
                    app,
                    proto,
                    proto,
                    f"http://127.0.0.1:{fu.port}",
                    f"upkey-{proto}",
                    "u-" + proto,
                )
            key_all = app.new_client_key("all")
            key_chat = app.new_client_key("chat-only", ["openai-chat"])
            _start(app, port)
            try:
                # 三路并发：各走各的池子，不互相串
                tasks = [
                    _req(
                        port,
                        "POST",
                        "/v1/responses",
                        headers={"authorization": f"Bearer {key_all}"},
                        json_body={"model": "m-resp"},
                    ),
                    _req(
                        port,
                        "POST",
                        "/v1/chat/completions",
                        headers={"authorization": f"Bearer {key_all}"},
                        json_body={"model": "m-chat"},
                    ),
                    _req(
                        port,
                        "POST",
                        "/v1/messages",
                        headers={
                            "authorization": f"Bearer {key_all}",
                            "anthropic-version": "2023-06-01",
                        },
                        json_body={"model": "m-anth"},
                    ),
                ]
                (s1, b1, _), (s2, b2, _), (s3, b3, _) = await asyncio.gather(*tasks)
                assert (s1, b1["upstream"]) == (200, "resp"), b1
                assert (s2, b2["upstream"]) == (200, "chat"), b2
                assert (s3, b3["upstream"]) == (200, "anth"), b3
                assert [r["path"] for r in ups["openai-responses"].requests] == [
                    "/v1/responses"
                ]
                assert [r["path"] for r in ups["openai-chat"].requests] == [
                    "/v1/chat/completions"
                ]
                assert [r["path"] for r in ups["anthropic"].requests] == ["/v1/messages"]

                # 未知路径不落到任何泳道
                s, b, _ = await _req(
                    port,
                    "POST",
                    "/v1/embeddings",
                    headers={"authorization": f"Bearer {key_all}"},
                    json_body={},
                )
                assert s == 404, (s, b)
                assert b["error"]["type"] == "upstream_error"

                # 未授权通道 403：chat-only 不能打 responses/anthropic
                s, b, _ = await _req(
                    port,
                    "POST",
                    "/v1/responses",
                    headers={"authorization": f"Bearer {key_chat}"},
                    json_body={},
                )
                assert s == 403 and b["error"]["code"] == "protocol_forbidden", (s, b)
                s, b, _ = await _req(
                    port,
                    "POST",
                    "/v1/messages",
                    headers={"x-api-key": key_chat},
                    json_body={},
                )
                assert s == 403 and b["type"] == "error", (s, b)
                assert b["error"]["type"] == "permission_error", b
                # 被拒的请求不得到达上游
                assert len(ups["openai-responses"].requests) == 1
                assert len(ups["anthropic"].requests) == 1

                # 未知 key 401；缺 key 401
                s, b, _ = await _req(
                    port, "POST", "/v1/responses", headers={"authorization": "Bearer nope"}
                )
                assert s == 401, (s, b)
                s, b, _ = await _req(port, "POST", "/v1/messages", headers={})
                assert s == 401 and b["error"]["type"] == "authentication_error", (s, b)

                # 管理接口事件流带协议标签，三条泳道各自记账
                async with aiohttp.ClientSession() as sess:
                    async with sess.get(f"http://127.0.0.1:{port + 1}/api/events?limit=200") as r:
                        evs = await r.json()
                seen_protos = {e.get("protocol") for e in evs if e.get("kind") == "route_active"}
                assert {"openai-responses", "openai-chat", "anthropic"} <= seen_protos, seen_protos
            finally:
                app.stop()
                app.storage.close()
                await asyncio.sleep(0.2)
                for u in ups.values():
                    await u.stop()

    asyncio.run(run())


def test_disabled_protocol_returns_404_only_for_that_lane():
    async def run():
        with tempfile.TemporaryDirectory() as d:
            fu = ProtoUpstream("anth")
            await fu.start()
            port = 10953
            app = HaApp(os.path.join(d, "ha.db"))
            app.settings.protocol = "openai-responses"
            app.settings.protocols = ["openai-responses"]
            _add_proto_upstream(
                app, "anth", "anthropic", f"http://127.0.0.1:{fu.port}", "k", "u1"
            )
            key = app.new_client_key("k")
            _start(app, port)
            try:
                s, b, _ = await _req(
                    port,
                    "POST",
                    "/v1/messages",
                    headers={"x-api-key": key},
                    json_body={"model": "claude"},
                )
                assert s == 404, (s, b)
                assert b["type"] == "error"
                assert b["error"]["type"] == "not_found_error", b
                assert fu.requests == []
            finally:
                app.stop()
                app.storage.close()
                await asyncio.sleep(0.2)
                await fu.stop()

    asyncio.run(run())


def test_dual_header_auth_and_conflict():
    async def run():
        with tempfile.TemporaryDirectory() as d:
            fu = ProtoUpstream("anth")
            await fu.start()
            port = 10955
            app = HaApp(os.path.join(d, "ha.db"))
            app.settings.protocols = ["anthropic"]
            _add_proto_upstream(
                app, "anth", "anthropic", f"http://127.0.0.1:{fu.port}", "upk", "u1"
            )
            key = app.new_client_key("k")
            _start(app, port)
            try:
                # 仅 x-api-key 可用
                s, b, _ = await _req(
                    port, "POST", "/v1/messages", headers={"x-api-key": key}, json_body={}
                )
                assert s == 200, (s, b)
                # 双头一致可用
                s, b, _ = await _req(
                    port,
                    "POST",
                    "/v1/messages",
                    headers={"x-api-key": key, "authorization": f"Bearer {key}"},
                    json_body={},
                )
                assert s == 200, (s, b)
                # 双头不一致 -> 401，且不请求上游
                s, b, _ = await _req(
                    port,
                    "POST",
                    "/v1/messages",
                    headers={"x-api-key": key, "authorization": "Bearer other"},
                    json_body={},
                )
                assert s == 401 and b["error"]["type"] == "authentication_error", (s, b)
                assert len(fu.requests) == 2
                # 上游只看到网关改写后的 x-api-key，不透传下游头
                for req in fu.requests:
                    h = req["headers"]
                    assert h.get("x-api-key") == "upk", h
                    assert "authorization" not in h, h
                    assert h.get("anthropic-version") == "2023-06-01", h
            finally:
                app.stop()
                app.storage.close()
                await asyncio.sleep(0.2)
                await fu.stop()

    asyncio.run(run())


def test_upstream_auth_rewrite_per_protocol():
    async def run():
        with tempfile.TemporaryDirectory() as d:
            fr = ProtoUpstream("resp")
            fc = ProtoUpstream("chat")
            fa = ProtoUpstream("anth")
            for u in (fr, fc, fa):
                await u.start()
            port = 10957
            app = HaApp(os.path.join(d, "ha.db"))
            app.settings.protocols = ["openai-responses", "openai-chat", "anthropic"]
            _add_proto_upstream(
                app, "resp", "openai-responses", f"http://127.0.0.1:{fr.port}", "key-resp", "u1"
            )
            _add_proto_upstream(
                app, "chat", "openai-chat", f"http://127.0.0.1:{fc.port}", "key-chat", "u2"
            )
            _add_proto_upstream(
                app, "anth", "anthropic", f"http://127.0.0.1:{fa.port}", "key-anth", "u3"
            )
            key = app.new_client_key("k")
            _start(app, port)
            try:
                # 下游故意带 x-api-key 打 responses：上游必须只收到 Bearer 上游 key
                s, _, _ = await _req(
                    port,
                    "POST",
                    "/v1/responses",
                    headers={"x-api-key": key, "anthropic-beta": "b1"},
                    json_body={"model": "m"},
                )
                assert s == 200
                h = fr.requests[-1]["headers"]
                assert h.get("authorization") == "Bearer key-resp", h
                assert "x-api-key" not in h, h
                assert "anthropic-version" not in h, h

                s, _, _ = await _req(
                    port,
                    "POST",
                    "/v1/chat/completions",
                    headers={"authorization": f"Bearer {key}"},
                    json_body={"model": "m"},
                )
                assert s == 200
                h = fc.requests[-1]["headers"]
                assert h.get("authorization") == "Bearer key-chat", h
                assert "x-api-key" not in h, h

                s, _, _ = await _req(
                    port,
                    "POST",
                    "/v1/messages",
                    headers={
                        "x-api-key": key,
                        "anthropic-version": "2024-10-22",
                        "anthropic-beta": "tools-2024",
                    },
                    json_body={"model": "m"},
                )
                assert s == 200
                h = fa.requests[-1]["headers"]
                assert h.get("x-api-key") == "key-anth", h
                assert "authorization" not in h, h
                assert h.get("anthropic-version") == "2024-10-22", h
                assert h.get("anthropic-beta") == "tools-2024", h
            finally:
                app.stop()
                app.storage.close()
                await asyncio.sleep(0.2)
                for u in (fr, fc, fa):
                    await u.stop()

    asyncio.run(run())


def test_models_endpoint_picks_single_lane_by_protocol():
    async def run():
        with tempfile.TemporaryDirectory() as d:
            fr = ProtoUpstream("resp", ["resp-model"])
            fc = ProtoUpstream("chat", ["chat-model"])
            fa = ProtoUpstream("anth", ["claude-model"])
            for u in (fr, fc, fa):
                await u.start()
            port = 10959
            app = HaApp(os.path.join(d, "ha.db"))
            app.settings.protocol = "openai-chat"
            app.settings.protocols = ["openai-responses", "openai-chat", "anthropic"]
            _add_proto_upstream(
                app, "resp", "openai-responses", f"http://127.0.0.1:{fr.port}", "key-resp", "u1"
            )
            _add_proto_upstream(
                app, "chat", "openai-chat", f"http://127.0.0.1:{fc.port}", "key-chat", "u2"
            )
            _add_proto_upstream(
                app, "anth", "anthropic", f"http://127.0.0.1:{fa.port}", "key-anth", "u3"
            )
            key_all = app.new_client_key("all")
            key_resp = app.new_client_key("resp-only", ["openai-responses"])
            key_anth = app.new_client_key("anth-only", ["anthropic"])
            _start(app, port)
            try:
                # 普通 Bearer：按主协议 chat 选路，只返回 chat 泳道清单
                s, b, _ = await _req(
                    port, "GET", "/v1/models", headers={"authorization": f"Bearer {key_all}"}
                )
                assert s == 200, b
                ids = [m["id"] for m in b["data"]]
                assert ids == ["chat-model"], ids
                assert "authorization" in fc.requests[-1]["headers"]
                assert fc.requests[-1]["headers"]["authorization"] == "Bearer key-chat"

                # 带 anthropic-version：走 anthropic 泳道，上游用 x-api-key
                s, b, _ = await _req(
                    port,
                    "GET",
                    "/v1/models",
                    headers={
                        "authorization": f"Bearer {key_all}",
                        "anthropic-version": "2023-06-01",
                    },
                )
                assert s == 200, b
                assert [m["id"] for m in b["data"]] == ["claude-model"], b
                assert fa.requests[-1]["headers"].get("x-api-key") == "key-anth"
                assert "authorization" not in fa.requests[-1]["headers"]

                # 仅 x-api-key：也归 anthropic
                s, b, _ = await _req(port, "GET", "/v1/models", headers={"x-api-key": key_all})
                assert s == 200, b
                assert [m["id"] for m in b["data"]] == ["claude-model"], b

                # key 只允许 responses：在 OpenAI 候选里只选它
                s, b, _ = await _req(
                    port, "GET", "/v1/models", headers={"authorization": f"Bearer {key_resp}"}
                )
                assert s == 200, b
                assert [m["id"] for m in b["data"]] == ["resp-model"], b

                # key 只允许 anthropic 但没带任何 anthropic 特征：OpenAI 候选为空 -> 403
                s, b, _ = await _req(
                    port, "GET", "/v1/models", headers={"authorization": f"Bearer {key_anth}"}
                )
                assert s == 403, (s, b)

                # 请求 anthropic 但 key 不允许 -> 403；未启用 -> 404
                app.settings.protocols = ["openai-responses", "openai-chat"]
                app.save_settings(app.settings)
                s, b, _ = await _req(
                    port,
                    "GET",
                    "/v1/models",
                    headers={"x-api-key": key_all, "anthropic-version": "2023-06-01"},
                )
                assert s == 404, (s, b)
            finally:
                app.stop()
                app.storage.close()
                await asyncio.sleep(0.2)
                for u in (fr, fc, fa):
                    await u.stop()

    asyncio.run(run())


def test_models_fallback_cache_is_lane_scoped():
    """上游不支持 /v1/models 时，兜底只用本泳道缓存，绝不合并三路。"""
    async def run():
        with tempfile.TemporaryDirectory() as d:
            port = 10961
            app = HaApp(os.path.join(d, "ha.db"))
            app.settings.protocols = ["openai-responses", "openai-chat", "anthropic"]
            # 三条上游都指向不可达端口，清单端点必失败
            for i, proto in enumerate(("openai-responses", "openai-chat", "anthropic")):
                app.storage.add_upstream(
                    Upstream(
                        id="u" + str(i),
                        name=proto,
                        provider="fake",
                        base_url="http://127.0.0.1:1",
                        api_key="k",
                        protocol=proto,
                    )
                )
            app.storage.add_upstream_models("u0", ["only-resp"])
            app.storage.add_upstream_models("u1", ["only-chat"])
            app.storage.add_upstream_models("u2", ["only-anth"])
            key = app.new_client_key("k")
            _start(app, port)
            try:
                s, b, _ = await _req(
                    port, "GET", "/v1/models", headers={"authorization": f"Bearer {key}"}
                )
                # 主协议默认 responses -> 只有 responses 泳道的缓存
                assert s == 200, (s, b)
                assert [m["id"] for m in b["data"]] == ["only-resp"], b

                s, b, _ = await _req(port, "GET", "/v1/models", headers={"x-api-key": key})
                assert s == 200, (s, b)
                assert [m["id"] for m in b["data"]] == ["only-anth"], b
                assert b["has_more"] is False, b
            finally:
                app.stop()
                app.storage.close()
                await asyncio.sleep(0.2)

    asyncio.run(run())


def test_locks_and_excludes_are_per_lane():
    async def run():
        with tempfile.TemporaryDirectory() as d:
            a1 = ProtoUpstream("a1")
            a2 = ProtoUpstream("a2")
            b1 = ProtoUpstream("b1")
            b2 = ProtoUpstream("b2")
            for u in (a1, a2, b1, b2):
                await u.start()
            port = 10963
            app = HaApp(os.path.join(d, "ha.db"))
            app.settings.protocols = ["openai-responses", "openai-chat"]
            _add_proto_upstream(app, "a1", "openai-responses", f"http://127.0.0.1:{a1.port}", "k1", "r1")
            _add_proto_upstream(app, "a2", "openai-responses", f"http://127.0.0.1:{a2.port}", "k2", "r2")
            _add_proto_upstream(app, "b1", "openai-chat", f"http://127.0.0.1:{b1.port}", "k3", "c1")
            _add_proto_upstream(app, "b2", "openai-chat", f"http://127.0.0.1:{b2.port}", "k4", "c2")
            key = app.new_client_key("k")
            _start(app, port)
            base = f"http://127.0.0.1:{port + 1}"
            try:
                async with aiohttp.ClientSession() as sess:
                    # chat 泳道锁定 b2，responses 不受影响
                    async with sess.post(
                        base + "/api/force", json={"id": "c2", "protocol": "openai-chat"}
                    ) as r:
                        out = await r.json()
                        assert out["ok"], out
                    s, b, _ = await _req(
                        port,
                        "POST",
                        "/v1/chat/completions",
                        headers={"authorization": f"Bearer {key}"},
                        json_body={},
                    )
                    assert s == 200 and b["upstream"] == "b2", b
                    s, b, _ = await _req(
                        port,
                        "POST",
                        "/v1/responses",
                        headers={"authorization": f"Bearer {key}"},
                        json_body={},
                    )
                    assert s == 200 and b["upstream"] in ("a1", "a2"), b
                    assert len(b2.requests) == 1

                    # responses 泳道排除 r1、r2 的一半（只排除 r1），不影响 chat
                    async with sess.post(
                        base + "/api/exclude", json={"ids": ["r1"], "protocol": "openai-responses"}
                    ) as r:
                        assert (await r.json())["ok"]
                    for _ in range(3):
                        s, b, _ = await _req(
                            port,
                            "POST",
                            "/v1/responses",
                            headers={"authorization": f"Bearer {key}"},
                            json_body={},
                        )
                        assert b["upstream"] == "a2", b
                    # chat 仍然锁定 b2
                    s, b, _ = await _req(
                        port,
                        "POST",
                        "/v1/chat/completions",
                        headers={"authorization": f"Bearer {key}"},
                        json_body={},
                    )
                    assert b["upstream"] == "b2", b

                    # 状态接口按泳道返回映射
                    async with sess.get(base + "/api/state") as r:
                        st = await r.json()
                    assert st["settings"]["forced_upstream_by_protocol"].get("openai-chat") == "c2"
                    assert st["settings"]["excluded_upstreams_by_protocol"].get(
                        "openai-responses"
                    ) == ["r1"]

                    # 切到 responses 泳道自动：只有 responses 解锁/清排除，chat 保持
                    async with sess.post(
                        base + "/api/force", json={"id": "", "protocol": "openai-responses"}
                    ) as r:
                        assert (await r.json())["ok"]
                    async with sess.post(
                        base + "/api/exclude", json={"ids": [], "protocol": "openai-responses"}
                    ) as r:
                        assert (await r.json())["ok"]
                    async with sess.get(base + "/api/state") as r:
                        st = await r.json()
                    assert st["settings"]["forced_upstream_by_protocol"].get("openai-chat") == "c2"

                    # 删除被锁定的协议口后，泳道里不残留幽灵锁定
                    async with sess.delete(base + "/api/upstreams/c2") as r:
                        assert (await r.json())["ok"]
                    async with sess.get(base + "/api/state") as r:
                        st = await r.json()
                    assert "openai-chat" not in st["settings"]["forced_upstream_by_protocol"]
            finally:
                app.stop()
                app.storage.close()
                await asyncio.sleep(0.2)
                for u in (a1, a2, b1, b2):
                    await u.stop()

    asyncio.run(run())


def test_webui_credential_group_and_channels():
    """新增上游按通道建多口；同源同 key 归组；编辑可增删通道；事件带协议。"""
    async def run():
        with tempfile.TemporaryDirectory() as d:
            port = 10965
            app = HaApp(os.path.join(d, "ha.db"))
            app.settings.protocols = ["openai-responses", "openai-chat", "anthropic"]
            _start(app, port)
            base = f"http://127.0.0.1:{port + 1}"
            try:
                async with aiohttp.ClientSession() as sess:
                    async with sess.post(
                        base + "/api/upstreams",
                        json={
                            "name": "Relay A",
                            "base_url": "https://relay.one/v1",
                            "api_key": "sk-aaa",
                            "protocols": ["openai-responses", "openai-chat", "anthropic"],
                            "model": "gpt-5",
                        },
                    ) as r:
                        out = await r.json()
                        assert out["ok"] and len(out["ids"]) == 3, out
                        rid = out["id"]
                    # 同端址根、不同特征路径、同 key 的第二条凭据 -> 同一 group_key
                    async with sess.post(
                        base + "/api/upstreams",
                        json={
                            "name": "Relay A",
                            "base_url": "https://relay.one/v1beta/openai",
                            "api_key": "sk-aaa",
                            "protocols": ["openai-chat"],
                        },
                    ) as r:
                        out2 = await r.json()
                        assert out2["ok"], out2
                        extra_id = out2["id"]
                    async with sess.get(base + "/api/state") as r:
                        st = await r.json()
                    ups = {u["id"]: u for u in st["upstreams"]}
                    assert len(ups) == 4
                    assert ups[rid]["group_key"] == ups[extra_id]["group_key"]
                    assert ups[rid]["site_root"] == "https://relay.one"

                    # 编辑：取消 chat 通道（该泳道有两个口，只删当前这个口并返回剩余组代表）
                    async with sess.put(
                        base + f"/api/upstreams/{rid}",
                        json={
                            "name": "Relay A2",
                            "provider": "relay.one",
                            "base_url": "https://relay.one/v1",
                            "model": "gpt-5",
                            "protocols": ["openai-responses", "anthropic"],
                        },
                    ) as r:
                        out3 = await r.json()
                        assert out3["ok"], out3
                    async with sess.get(base + "/api/state") as r:
                        st = await r.json()
                    names = {u["name"] for u in st["upstreams"]}
                    assert "Relay A2" in names, names
                    # 当前口被删，返回体的 id 应指向同组剩余口
                    assert out3["id"] in {u["id"] for u in st["upstreams"]}, out3
            finally:
                app.stop()
                app.storage.close()
                await asyncio.sleep(0.2)

    asyncio.run(run())
