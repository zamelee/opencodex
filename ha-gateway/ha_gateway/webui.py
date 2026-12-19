"""网页管理界面：独立端口、只监听本机，供浏览器调试与日常操作。"""

from __future__ import annotations

import hashlib
import os
import socket

from aiohttp import web

from .models import PROTOCOLS, Rule, Upstream
from .urlnorm import group_key, normalize_base_url, provider_from_base_url, site_root

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")


def _local_ips() -> list[str]:
    """本机可被访问到的 IPv4 地址（不含回环）。"""
    ips: set[str] = set()
    # UDP connect 不会真的发包，只是让系统选路，从而问出本机出口 IP
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ips.add(s.getsockname()[0])
        finally:
            s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    ips.discard("127.0.0.1")
    return sorted(ips)


def _clean_protocols(value) -> list[str]:
    out: list[str] = []
    if isinstance(value, (list, tuple)):
        for p in value:
            if isinstance(p, str) and p in PROTOCOLS and p not in out:
                out.append(p)
    return [p for p in PROTOCOLS if p in out]


def _summarize_locks(s) -> None:
    """把 per-protocol 锁定/排除汇总回旧字段（保持旧接口与旧测试兼容）。"""
    fm = s.forced_upstream_by_protocol or {}
    s.forced_upstream_id = next((fm[p] for p in PROTOCOLS if fm.get(p)), "")
    seen: list[str] = []
    em = s.excluded_upstreams_by_protocol or {}
    for p in PROTOCOLS:
        for uid in em.get(p, []) or []:
            if uid not in seen:
                seen.append(uid)
    s.excluded_upstream_ids = seen


def _short_key(key: str) -> str:
    """凭据掩码：首 4 + *** + 尾 4；过短时只露尾 2。"""
    k = key or ""
    if not k:
        return ""
    if len(k) <= 8:
        return "***" + k[-2:]
    return k[:4] + "***" + k[-4:]


def _state(app) -> dict:
    all_ups = app.upstreams()
    all_keys = app.storage.list_client_keys()
    ups = []
    for u in all_ups:
        st = app.health.state(u.id)
        try:
            cool = round(app.gateway.selector.cool_remaining(u.id), 1)
        except Exception:
            cool = 0.0
        ups.append(
            {
                "id": u.id,
                "name": u.name,
                "provider": u.provider,
                "base_url": u.base_url,
                "protocol": u.protocol,
                "model": u.model,
                # 上次拉到的模型清单（缓存），点开就能选，不必每次都去拉
                "models": app.storage.models_of(u.id),
                # 只回传"有没有填"与尾号，不回传明文密钥
                "has_key": bool(u.api_key),
                "key_tail": (u.api_key or "")[-4:] if u.api_key else "",
                "key_mask": _short_key(u.api_key),
                "enabled": u.enabled,
                "health": st.health.value,
                "last_error": st.last_error,
                "consecutive_fail": st.consecutive_fail,
                # 失败后的最小驻留冷却剩余秒数（0 表示不在冷却）
                "cooldown_s": cool,
                # 同源归组：端址根 + key 相同即同一凭据组（用于联系线与联动）
                "group_key": group_key(u.base_url, u.api_key),
                "site_root": site_root(u.base_url),
            }
        )
    keys = [
        {
            "id": k.id,
            "label": k.label,
            "key": k.key,
            "enabled": k.enabled,
            "allowed_protocols": list(k.allowed_protocols or PROTOCOLS),
        }
        for k in all_keys
    ]
    s = app.settings
    client_ids = [k.id for k in all_keys]
    metrics = app.gateway.metrics.snapshot(
        [u.id for u in all_ups],
        client_ids,
    )
    return {
        "upstreams": ups,
        "keys": keys,
        "local_ips": _local_ips(),
        "settings": {
            "protocol": s.protocol,
            "protocols": list(s.protocols or []),
            "listen_host": s.listen_host,
            "listen_port": s.listen_port,
            "web_host": s.web_host,
            "web_port": s.web_port,
            "max_switches_per_request": s.max_switches_per_request,
            "max_switches_per_minute": s.max_switches_per_minute,
            "min_residency_s": s.min_residency_s,
            "precommit_budget_s": s.precommit_budget_s,
            "retry_after_commit": s.retry_after_commit,
            "forced_upstream_id": s.forced_upstream_id,
            "excluded_upstream_ids": list(s.excluded_upstream_ids),
            "forced_upstream_by_protocol": dict(s.forced_upstream_by_protocol or {}),
            "excluded_upstreams_by_protocol": {
                k: list(v) for k, v in (s.excluded_upstreams_by_protocol or {}).items()
            },
            "rules": {r.value: bool(v) for r, v in s.rules.items()},
        },
        "running": app._started.is_set(),
        "metrics": metrics,
    }


def build_web_app(app) -> web.Application:
    routes = web.RouteTableDef()

    async def index(request):
        # 前端文件按 mtime 加版本号：网关重启后浏览器一定拿到新资源，
        # 不会出现"改了代码但页面还是旧的"这种幽灵问题。
        path = os.path.join(WEB_DIR, "index.html")
        with open(path, encoding="utf-8") as f:
            html = f.read()
        for asset in ("app.js", "style.css"):
            apath = os.path.join(WEB_DIR, asset)
            try:
                ver = int(os.path.getmtime(apath))
            except OSError:
                ver = 0
            html = html.replace(f'/{asset}"', f'/{asset}?v={ver}"')
        return web.Response(
            text=html,
            content_type="text/html",
            charset="utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    async def static_file(request):
        name = request.match_info["name"]
        path = os.path.normpath(os.path.join(WEB_DIR, name))
        if not path.startswith(WEB_DIR) or not os.path.isfile(path):
            raise web.HTTPNotFound()
        resp = web.FileResponse(path)
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    async def get_state(request):
        return web.json_response(_state(app))

    async def get_events(request):
        limit = int(request.query.get("limit", 200))
        return web.json_response(app.events.recent(limit))

    async def get_flow(request):
        try:
            since = max(0, int(request.query.get("since", 0)))
        except ValueError:
            since = 0
        metrics = app.gateway.metrics
        # 2Hz 轮询不再额外读上游/Key 表；前端只按 topology owner 取对应指标。
        snap = metrics.snapshot()
        events, last_seq = metrics.flow_since(since, 300)
        return web.json_response(
            {
                "metrics": snap,
                "events": events,
                "last_seq": last_seq,
            }
        )

    async def get_usage(request):
        """用量历史统计（按天 / 按上游）。"""
        try:
            days = max(1, min(365, int(request.query.get("days", 7))))
        except ValueError:
            days = 7
        return web.json_response(app.storage.usage_summary(days))

    # ---------- 上游凭据（按协议通道拆成多条协议口记录） ----------

    async def add_upstream(request):
        data = await request.json()
        if not data.get("name") or not data.get("base_url"):
            raise web.HTTPBadRequest(reason="name and base_url required")
        protocols = _clean_protocols(
            data.get("protocols")
            if data.get("protocols") is not None
            else ([data["protocol"]] if data.get("protocol") else [app.settings.protocol])
        )
        if not protocols:
            protocols = [app.settings.protocol]
        base_url, note = normalize_base_url(data["base_url"], protocols[0])
        provider = (data.get("provider") or "").strip() or provider_from_base_url(base_url)
        api_key = data.get("api_key") or ""
        model = str(data.get("model") or "").strip()
        created: list[Upstream] = []
        for proto in protocols:
            u = app.storage.add_upstream(
                Upstream(
                    id="",
                    name=data["name"],
                    provider=provider,
                    base_url=base_url,
                    api_key=api_key,
                    protocol=proto,
                    model=model,
                )
            )
            created.append(u)
        app.storage.migrate_routes({x.id for x in app.upstreams()})
        return web.json_response(
            {
                "ok": True,
                "id": created[0].id,
                "ids": [u.id for u in created],
                "protocols": [u.protocol for u in created],
                "base_url": base_url,
                "provider": provider,
                "note": note,
            }
        )

    async def update_upstream(request):
        uid = request.match_info["id"]
        data = await request.json()
        all_ups = app.upstreams()
        u = next((x for x in all_ups if x.id == uid), None)
        if u is None:
            raise web.HTTPNotFound()
        old_group = group_key(u.base_url, u.api_key)
        group = (
            [x for x in all_ups if group_key(x.base_url, x.api_key) == old_group]
            if old_group
            else [u]
        )
        # 协议归属只读：不接受改 protocol；按通道勾选由 protocols 列表增删协议口
        note = ""
        new_base = u.base_url
        if "base_url" in data:
            new_base, note = normalize_base_url(data["base_url"], u.protocol)
        new_name = data["name"] if "name" in data else u.name
        new_provider = (
            (data["provider"] or "").strip()
            if "provider" in data
            else u.provider
        )
        if not new_provider:
            new_provider = provider_from_base_url(new_base)
        new_key = data.get("api_key") or u.api_key
        new_model = str(data.get("model") or "").strip() if "model" in data else u.model
        # 同源组联动：端址根 / key / 名称 / Provider / 探测模型 同步到整组
        for row in group:
            row.name = new_name
            row.provider = new_provider
            row.base_url = new_base
            row.api_key = new_key
            row.model = new_model
            if row.id == uid and "enabled" in data:
                row.enabled = bool(data["enabled"])
            app.storage.update_upstream(row)
        # 通道勾选：增删协议口
        if "protocols" in data and data["protocols"] is not None:
            desired = _clean_protocols(data["protocols"])
            if desired:
                have = {row.protocol: row for row in group}
                for proto in desired:
                    if proto not in have:
                        app.storage.add_upstream(
                            Upstream(
                                id="",
                                name=new_name,
                                provider=new_provider,
                                base_url=new_base,
                                api_key=new_key,
                                protocol=proto,
                                model=new_model,
                            )
                        )
                for proto, row in have.items():
                    if proto not in desired:
                        app.storage.delete_upstream(row.id)
                        app.health.drop(row.id)
        app.storage.migrate_routes({x.id for x in app.upstreams()})
        # 取更新后的代表行（若当前口被删，取剩余组内任意一条）
        remain = app.upstreams()
        new_group = group_key(new_base, new_key)
        members = (
            [x for x in remain if group_key(x.base_url, x.api_key) == new_group]
            if new_group
            else [x for x in remain if x.id == uid]
        )
        cur = next((x for x in members if x.id == uid), None) or (members[0] if members else None)
        return web.json_response(
            {
                "ok": True,
                "id": cur.id if cur else "",
                "ids": [x.id for x in members],
                "protocols": [x.protocol for x in members],
                "base_url": cur.base_url if cur else new_base,
                "provider": cur.provider if cur else new_provider,
                "note": note,
            }
        )

    async def delete_upstream(request):
        uid = request.match_info["id"]
        removed: set[str] = set()
        if request.query.get("group") == "1":
            all_ups = app.upstreams()
            u = next((x for x in all_ups if x.id == uid), None)
            if u is not None:
                gk = group_key(u.base_url, u.api_key)
                targets = (
                    [row for row in all_ups if group_key(row.base_url, row.api_key) == gk]
                    if gk
                    else [u]
                )
                for row in targets:
                    app.storage.delete_upstream(row.id)
                    app.health.drop(row.id)
                    removed.add(row.id)
        else:
            app.storage.delete_upstream(uid)
            app.health.drop(uid)
            removed.add(uid)
        # 清掉指向已删协议口的锁定/排除引用，避免泳道遗留幽灵锁定
        if removed:
            s = app.settings
            changed = False
            for proto, fid in list((s.forced_upstream_by_protocol or {}).items()):
                if fid in removed:
                    s.forced_upstream_by_protocol.pop(proto, None)
                    changed = True
            for proto, ids in list((s.excluded_upstreams_by_protocol or {}).items()):
                left = [x for x in (ids or []) if x not in removed]
                if left != list(ids or []):
                    if left:
                        s.excluded_upstreams_by_protocol[proto] = left
                    else:
                        s.excluded_upstreams_by_protocol.pop(proto, None)
                    changed = True
            if changed:
                _summarize_locks(s)
                app.save_settings(s)
        return web.json_response({"ok": True})

    async def probe_upstream(request):
        uid = request.match_info["id"]
        try:
            data = await request.json()
        except Exception:
            data = {}
        model = str((data or {}).get("model") or "").strip()
        res = await app.probe_upstream_async(uid, model)
        return web.json_response(res)

    async def list_upstream_models(request):
        uid = request.match_info["id"]
        res = await app.list_models_async(uid)
        return web.json_response(res)

    async def reveal_upstream_key(request):
        """仅本机管理页：按需取回单条上游凭据的完整 key（默认只下发掩码）。"""
        uid = request.match_info["id"]
        u = next((x for x in app.upstreams() if x.id == uid), None)
        if u is None:
            raise web.HTTPNotFound()
        return web.json_response({"ok": True, "id": uid, "key": u.api_key or ""})

    async def get_upstream_catalog(request):
        """这条上游的模型清单缓存状态（不发起上游请求）。"""
        uid = request.match_info["id"]
        cat = None
        try:
            cat = app.storage.get_catalog(uid)
        except Exception:
            cat = None
        models = []
        try:
            models = app.storage.models_of(uid)
        except Exception:
            models = []
        return web.json_response(
            {
                "ok": True,
                "catalog": cat,
                "models": models,
                "absent": app.storage.absent_models_of(uid),
            }
        )

    # ---------- 下游 Key ----------

    async def add_key(request):
        data = await request.json()
        allowed = _clean_protocols(data.get("allowed_protocols"))
        pasted = str(data.get("key") or "").strip()
        if pasted:
            if len(pasted) < 8:
                raise web.HTTPBadRequest(reason="key too short (>=8 chars)")
            digest = hashlib.sha256(pasted.encode("utf-8")).hexdigest()
            if app.storage.client_key_by_hash(digest) is not None:
                raise web.HTTPConflict(reason="key already exists")
        raw = app.new_client_key(
            data.get("label") or "client",
            allowed if data.get("allowed_protocols") is not None else None,
            pasted,
        )
        k = next((x for x in app.storage.list_client_keys() if x.key == raw), None)
        return web.json_response(
            {
                "ok": True,
                "key": raw,
                "id": k.id if k else "",
                "allowed_protocols": list(k.allowed_protocols) if k else PROTOCOLS,
            }
        )

    async def delete_key(request):
        app.storage.delete_client_key(request.match_info["id"])
        return web.json_response({"ok": True})

    async def update_key(request):
        uid = request.match_info["id"]
        data = await request.json()
        label = (data.get("label") or "").strip()
        if label:
            app.storage.update_client_key_label(uid, label)
        elif "label" in data:
            raise web.HTTPBadRequest(reason="label required")
        if "allowed_protocols" in data:
            allowed = _clean_protocols(data.get("allowed_protocols"))
            if allowed:
                app.storage.update_client_key_protocols(uid, allowed)
        k = app.storage.get_client_key(uid)
        return web.json_response(
            {
                "ok": True,
                "allowed_protocols": list(k.allowed_protocols) if k else PROTOCOLS,
            }
        )

    # ---------- 设置 / 路由模式 ----------

    async def put_settings(request):
        data = await request.json()
        s = app.settings
        for key in (
            "protocol",
            "listen_host",
            "listen_port",
            "max_switches_per_request",
            "max_switches_per_minute",
            "min_residency_s",
            "precommit_budget_s",
            "retry_after_commit",
        ):
            if key in data:
                setattr(s, key, data[key])
        if "protocols" in data:
            cleaned = _clean_protocols(data["protocols"])
            if cleaned:
                s.protocols = cleaned
        if s.protocol not in s.protocols:
            s.protocol = s.protocols[0]
        app.save_settings(s)
        return web.json_response(
            {
                "ok": True,
                "protocol": s.protocol,
                "protocols": list(s.protocols),
            }
        )

    def _protocol_for(data: dict, uid: str = "") -> str:
        proto = str(data.get("protocol") or "").strip()
        if proto in PROTOCOLS:
            return proto
        if uid:
            u = next((x for x in app.upstreams() if x.id == uid), None)
            if u is not None:
                return u.protocol
        return app.settings.protocol

    async def set_forced(request):
        """手动锁定路由（按协议泳道独立）：指定上游 id，或传空串恢复自动。"""
        data = await request.json()
        uid = (data.get("id") or "").strip()
        if uid and not any(u.id == uid for u in app.upstreams()):
            raise web.HTTPNotFound()
        s = app.settings
        protocol = _protocol_for(data, uid)
        s.forced_upstream_by_protocol = dict(s.forced_upstream_by_protocol or {})
        s.excluded_upstreams_by_protocol = {
            k: list(v) for k, v in (s.excluded_upstreams_by_protocol or {}).items()
        }
        excluded_before = list(s.excluded_upstreams_by_protocol.get(protocol, []) or [])
        if uid:
            s.forced_upstream_by_protocol[protocol] = uid
            s.excluded_upstreams_by_protocol[protocol] = [
                x for x in excluded_before if x != uid
            ]
        else:
            s.forced_upstream_by_protocol.pop(protocol, None)
        _summarize_locks(s)
        app.save_settings(s)
        name = next((u.name for u in app.upstreams() if u.id == uid), "")
        released = uid and uid in excluded_before
        app._log(
            "info",
            "route",
            (
                f"[{protocol}] 手动锁定通道 {name or uid}"
                + ("（已解除该通道的排除状态）" if released else "")
            )
            if uid
            else f"[{protocol}] 恢复自动路由",
            protocol=protocol,
        )
        return web.json_response(
            {
                "ok": True,
                "protocol": protocol,
                "forced_upstream_id": uid,
                "forced_upstream_by_protocol": dict(s.forced_upstream_by_protocol),
                "excluded_upstream_ids": list(s.excluded_upstream_ids),
                "excluded_upstreams_by_protocol": {
                    k: list(v) for k, v in s.excluded_upstreams_by_protocol.items()
                },
            }
        )

    async def set_excluded(request):
        """排除模式（按协议泳道独立）：把指定通道移出该泳道自动路由候选池。"""
        data = await request.json()
        s = app.settings
        s.forced_upstream_by_protocol = dict(s.forced_upstream_by_protocol or {})
        s.excluded_upstreams_by_protocol = {
            k: list(v) for k, v in (s.excluded_upstreams_by_protocol or {}).items()
        }
        ids = data.get("ids")
        protocol = str(data.get("protocol") or "").strip()
        if protocol not in PROTOCOLS:
            protocol = ""
        if ids is None:
            uid = (data.get("id") or "").strip()
            if not protocol:
                protocol = _protocol_for(data, uid)
            cur = list(s.excluded_upstreams_by_protocol.get(protocol, []) or [])
            if uid:
                ids = [x for x in cur if x != uid] + ([uid] if uid not in cur else [])
            else:
                ids = []
        ids = [str(x) for x in ids if x]
        known = {u.id for u in app.upstreams()}
        ids = [x for x in ids if x in known]
        if not protocol:
            # 未指定泳道：按第一条 id 所属协议推导（旧接口兼容）
            first = next((u for u in app.upstreams() if u.id in ids), None)
            protocol = first.protocol if first else app.settings.protocol
            ids = [x for x in ids if any(u.id == x and u.protocol == protocol for u in app.upstreams())]
        unlocked = ""
        forced = s.forced_upstream_by_protocol.get(protocol, "")
        if forced and forced in ids:
            unlocked = forced
            s.forced_upstream_by_protocol.pop(protocol, None)
        if ids:
            s.excluded_upstreams_by_protocol[protocol] = ids
        else:
            s.excluded_upstreams_by_protocol.pop(protocol, None)
        _summarize_locks(s)
        app.save_settings(s)
        names = [u.name for u in app.upstreams() if u.id in ids]
        app._log(
            "info",
            "route",
            (
                f"[{protocol}] 排除通道：{'、'.join(names)}"
                + ("（已解除锁定）" if unlocked else "")
            )
            if names
            else f"[{protocol}] 清除排除，恢复全部通道参与路由",
            protocol=protocol,
        )
        return web.json_response(
            {
                "ok": True,
                "protocol": protocol,
                "excluded_upstream_ids": list(s.excluded_upstream_ids),
                "forced_upstream_id": s.forced_upstream_id,
                "excluded_upstreams_by_protocol": {
                    k: list(v) for k, v in s.excluded_upstreams_by_protocol.items()
                },
                "forced_upstream_by_protocol": dict(s.forced_upstream_by_protocol),
            }
        )

    async def put_rules(request):
        data = await request.json()
        s = app.settings
        for k, v in (data.get("rules") or {}).items():
            try:
                s.rules[Rule(k)] = bool(v)
            except ValueError:
                continue
        if "retry_after_commit" in data:
            s.retry_after_commit = bool(data["retry_after_commit"])
        app.save_settings(s)
        return web.json_response({"ok": True})

    routes.get("/")(index)
    routes.get("/{name}")(static_file)
    routes.get("/api/state")(get_state)
    routes.get("/api/events")(get_events)
    routes.get("/api/flow")(get_flow)
    routes.get("/api/usage")(get_usage)
    routes.post("/api/upstreams")(add_upstream)
    routes.put("/api/upstreams/{id}")(update_upstream)
    routes.delete("/api/upstreams/{id}")(delete_upstream)
    routes.post("/api/upstreams/{id}/probe")(probe_upstream)
    routes.post("/api/upstreams/{id}/models")(list_upstream_models)
    routes.get("/api/upstreams/{id}/catalog")(get_upstream_catalog)
    routes.get("/api/upstreams/{id}/key")(reveal_upstream_key)
    routes.post("/api/keys")(add_key)
    routes.put("/api/keys/{id}")(update_key)
    routes.delete("/api/keys/{id}")(delete_key)
    routes.put("/api/settings")(put_settings)
    routes.post("/api/force")(set_forced)
    routes.post("/api/exclude")(set_excluded)
    routes.put("/api/rules")(put_rules)

    web_app = web.Application()
    web_app.add_routes(routes)
    return web_app
