"""HTTP 服务：协议注册表 + 下游鉴权 + 预提交缓冲 + 流式透传 + 故障转移。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from typing import Callable

import aiohttp
from aiohttp import web

from .failover import UpstreamSelector, classify_exception, classify_status
from .labels import upstream_label
from .metrics import Metrics
from .model_catalog import classify_model_error, model_matches
from .models import PROTOCOLS, Phase, Rule
from .session import session_key as make_session_key

HOP_BY_HOP = {
    "host",
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "content-length",
}

# endpoint registry：精确路径 -> 上游等价路径
REGISTRY: dict[str, dict[str, str]] = {
    "openai-responses": {
        "POST /v1/responses": "POST /v1/responses",
        "GET /v1/responses/{id}": "GET /v1/responses/{id}",
        "DELETE /v1/responses/{id}": "DELETE /v1/responses/{id}",
        "POST /v1/responses/compact": "POST /v1/responses/compact",
    },
    "openai-chat": {
        "POST /v1/chat/completions": "POST /v1/chat/completions",
        "GET /v1/models": "GET /v1/models",
    },
    "anthropic": {
        "POST /v1/messages": "POST /v1/messages",
        "POST /v1/messages/count_tokens": "POST /v1/messages/count_tokens",
        "POST /v1/messages/batches": "POST /v1/messages/batches",
        "GET /v1/messages/batches/{id}": "GET /v1/messages/batches/{id}",
    },
}


def resolve_endpoint(protocol: str, method: str, path: str) -> str | None:
    """按注册表精确匹配，返回上游等价路径描述。找不到返回 None。"""
    table = REGISTRY.get(protocol, {})
    key = f"{method} {path}"
    if key in table:
        return table[key]
    # 只有 {id} 这类单段占位符才允许模板匹配
    for tmpl, up in table.items():
        tmpl_method, tmpl_path = tmpl.split(" ", 1)
        if tmpl_method != method:
            continue
        tparts = tmpl_path.strip("/").split("/")
        pparts = path.strip("/").split("/")
        if len(tparts) != len(pparts):
            continue
        ok = True
        for t, p in zip(tparts, pparts):
            if t.startswith("{") and t.endswith("}"):
                if not p:
                    ok = False
                    break
            elif t != p:
                ok = False
                break
        if ok:
            return up
    return None


def detect_protocol(method: str, path: str) -> str | None:
    """按请求路径判定所属协议泳道（三张注册表精确匹配，禁止前缀通配）。

    GET /v1/models 不在这里判定：它是三条协议共用的路径，由
    ``_models_protocol`` 按请求头与启用/授权情况单独决定。
    """
    for proto in PROTOCOLS:
        if resolve_endpoint(proto, method, path) is not None:
            return proto
    return None


_ANTHROPIC_ERROR_TYPES = {
    400: "invalid_request_error",
    401: "authentication_error",
    403: "permission_error",
    404: "not_found_error",
    413: "request_too_large",
    429: "rate_limit_error",
    500: "api_error",
    502: "api_error",
    504: "api_error",
}


def _error_payload(status: int, message: str, code: str, protocol: str | None) -> dict:
    if protocol == "anthropic":
        etype = _ANTHROPIC_ERROR_TYPES.get(status, "api_error" if status >= 500 else "invalid_request_error")
        return {"type": "error", "error": {"type": etype, "message": message}}
    return {"error": {"type": "upstream_error", "message": message, "code": code}}


def _error_response(
    status: int, message: str, code: str, protocol: str | None = None
) -> web.Response:
    return web.json_response(_error_payload(status, message, code, protocol), status=status)


def _normalize_error(
    status: int, body: bytes, code: str, protocol: str | None = None
) -> web.Response:
    """把上游错误归一化成下游可见的错误体（anthropic 泳道用 Anthropic 形状）。"""
    message = body.decode("utf-8", "replace")[:2000]
    try:
        parsed = json.loads(message)
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict) and err.get("message"):
                message = str(err["message"])[:2000]
            elif isinstance(err, str):
                message = err[:2000]
    except (ValueError, TypeError):
        pass
    if protocol == "anthropic":
        etype = _ANTHROPIC_ERROR_TYPES.get(
            status, "api_error" if status >= 500 else "invalid_request_error"
        )
        return web.json_response(
            {"type": "error", "error": {"type": etype, "message": message}},
            status=status,
        )
    return web.json_response(
        {"error": {"type": "upstream_error", "message": message, "code": code}},
        status=status,
    )


def _host_of(base_url: str) -> str:
    from urllib.parse import urlsplit

    try:
        p = urlsplit(base_url)
        if p.port:
            return f"{p.hostname}:{p.port}"
        return p.hostname or ""
    except ValueError:
        return ""


_RESP_ID_RE = re.compile(rb'"id"\s*:\s*"((?:resp|chatcmpl|msg)_[A-Za-z0-9_\-]{6,})"')
_REQ_ID_RE = re.compile(
    rb'"(?:request_id|requestId|request-id|x-request-id)"\s*:\s*"([^"]{4,200})"'
)
_REQ_ID_TEXT_RE = re.compile(rb"request[ _-]?id[:=]\s*([A-Za-z0-9_\-]{6,200})", re.I)
_USAGE_RE = re.compile(rb'"usage"\s*:\s*(\{[^{}]{0,600}\})')


def _extract_response_id(chunk: bytes) -> str:
    """从首个数据块里捞出上游的 response/chat id（尽力而为，失败就跳过）。"""
    if not chunk or len(chunk) > 512 * 1024:
        return ""
    m = _RESP_ID_RE.search(chunk)
    return m.group(1).decode("ascii", "ignore") if m else ""


def _extract_request_id(body: bytes) -> str:
    """从上游错误体里捞出 request id（没有就返回空串）。"""
    if not body or len(body) > 256 * 1024:
        return ""
    m = _REQ_ID_RE.search(body)
    if not m:
        m = _REQ_ID_TEXT_RE.search(body)
    return m.group(1).decode("utf-8", "ignore") if m else ""


def _extract_model(body: bytes) -> str:
    """从请求体里取 model 名（只取元信息，绝不记录对话内容）。"""
    if not body or len(body) > 4 * 1024 * 1024:
        return ""
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return ""
    if isinstance(data, dict):
        model = data.get("model")
        if isinstance(model, str):
            return model[:80]
    return ""


def _is_streaming_response(content_type: str) -> bool:
    """明确的 SSE 才认定为流体；普通 JSON 不凭 chunked 猜。"""
    return "text/event-stream" in (content_type or "").lower()


def _is_json_response(content_type: str) -> bool:
    low = (content_type or "").lower()
    return "application/json" in low or "+json" in low


def _wants_stream(body: bytes) -> bool:
    """请求体声明 stream=true 时，交给流体覆盖整个回包周期。

    有些兼容上游不返回 SSE Content-Type，但客户端明确要流式时，
    用请求意图兜底；未知格式仍按普通 JSON 处理。
    """
    if not body or len(body) > 4 * 1024 * 1024:
        return False
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return False
    return bool(isinstance(data, dict) and data.get("stream") is True)


def _extract_usage(chunk: bytes) -> dict | None:
    """从流式数据块里捞 usage（token 计数）。

    三种协议都带 usage，字段名不一样：
      openai-responses: response.completed 事件 -> response.usage
      openai-chat:     最后一个 chunk -> usage
      anthropic:       message_start (input_tokens) / message_delta (output_tokens)
    这里只认「顶层 usage 对象」，取到就合并；取不到就返回 None。
    """
    if not chunk or len(chunk) > 1024 * 1024:
        return None
    matches = list(_USAGE_RE.finditer(chunk))
    if not matches:
        return None
    # 取最后一个：同一个块里若出现多次 usage，最后一个才是最新的计数
    m = matches[-1]
    try:
        obj = json.loads(m.group(1))
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict):
        return None
    out = {
        "in": obj.get("input_tokens") or obj.get("prompt_tokens"),
        "out": obj.get("output_tokens") or obj.get("completion_tokens"),
        "total": obj.get("total_tokens"),
    }
    out = {k: v for k, v in out.items() if isinstance(v, int)}
    return out or None


def _merge_usage(acc: dict | None, part: dict | None) -> dict | None:
    """把多段 usage 合并成一份（后到的字段覆盖，缺失的保留）。"""
    if not part:
        return acc
    if acc is None:
        acc = {}
    for k, v in part.items():
        if v is not None:
            acc[k] = v
    return acc


def _probe_payload(protocol: str, model: str) -> dict:
    """按协议拼一个最小的探测请求体。

    之前三种协议都用 chat 的 messages 格式，openai-responses 那边认不出来，
    会报"找不到 provider"这种看起来像通道坏了的错。
    """
    if protocol == "anthropic":
        return {
            "model": model,
            "max_tokens": 1,
            "messages": [{"role": "user", "content": "ping"}],
        }
    if protocol == "openai-chat":
        return {
            "model": model,
            "max_tokens": 1,
            "messages": [{"role": "user", "content": "ping"}],
        }
    # openai-responses：用 input
    return {
        "model": model,
        "max_output_tokens": 16,
        "input": "ping",
    }


def _parse_models(body: str) -> list[str]:
    """从 /v1/models 的响应里抽出模型名列表。"""
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return []
    if not isinstance(data, dict):
        return []
    items = data.get("data")
    if not isinstance(items, list):
        items = data.get("models")
    if not isinstance(items, list):
        return []
    out: list[str] = []
    for it in items:
        if isinstance(it, str):
            name = it
        elif isinstance(it, dict):
            name = str(it.get("id") or it.get("name") or "")
        else:
            continue
        name = name.strip()
        if name and name not in out:
            out.append(name)
    return out


class UsageCollector:
    """跨块收集 usage。

    usage 往往出现在流的最后一块（openai-responses 的 response.completed、
    anthropic 的 message_delta），而 SSE 的分块边界经常把 "usage" 这个词切成
    两半，单块正则匹配不到。这里留一个尾巴缓冲，跨块再匹配一次。
    """

    def __init__(self, keep: int = 8192) -> None:
        self.keep = keep
        self.tail = b""
        self.usage: dict = {}

    def feed(self, chunk: bytes) -> None:
        if not chunk:
            return
        buf = self.tail + chunk
        _merge_usage(self.usage, _extract_usage(buf))
        self.tail = buf[-self.keep :]

    def snapshot(self) -> dict:
        return dict(self.usage)


class Gateway:
    def __init__(
        self,
        storage,
        settings,
        health,
        session_router,
        log: Callable[[str, str, str], None] | None = None,
        on_route: Callable[[str], None] | None = None,
    ) -> None:
        self.storage = storage
        self.settings = settings
        self.health = health
        self.session_router = session_router
        self.log = log or (lambda level, kind, msg, protocol="": None)
        self.on_route = on_route or (lambda upstream_id: None)
        self.selector = UpstreamSelector(settings, health, session_router)
        self.client: aiohttp.ClientSession | None = None
        self._client_loop: asyncio.AbstractEventLoop | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self.metrics = Metrics()
        self.active = 0
        self.last_error = ""
        # 每条上游一把锁：并发触发刷新时合并成一次拉取
        self._catalog_locks: dict[str, asyncio.Lock] = {}
        # 后台任务的强引用，防止被 GC 掉
        self._bg_tasks: set[asyncio.Task] = set()

    def _spawn(self, coro) -> None:
        """起一个后台任务并持有引用（防止中途被 GC）。"""
        try:
            task = asyncio.create_task(coro)
        except Exception:
            return
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def close(self) -> None:
        if self.client is not None:
            await self.client.close()
            self.client = None

    # ---------- 模型清单 ----------

    async def refresh_catalog(self, upstream) -> dict:
        """拉一次上游的模型清单，存进缓存。

        只在后台调用（定时刷新 / 出错后纠偏），请求路径上绝不拉。
        """
        lock = self._catalog_locks.setdefault(upstream.id, asyncio.Lock())
        if lock.locked():
            # 已经有一次在拉了，这次不重复打上游
            return {"ok": False, "models": [], "skipped": True}
        async with lock:
            res = await self.list_models(upstream)
            ok = bool(res.get("ok"))
            models = res.get("models") or []
            try:
                if ok:
                    self.storage.replace_upstream_models(upstream.id, models)
                    self.storage.save_catalog(
                        upstream.id, True, models, res.get("raw_body") or ""
                    )
                    # 清单里既然有了，之前"没有这个模型"的判定就该作废
                    for m in models:
                        self.storage.clear_model_absent(upstream.id, m)
                else:
                    self.storage.save_catalog(upstream.id, False, [], "")
            except Exception:
                pass
            return res

    async def ensure_client(self) -> aiohttp.ClientSession:
        """连接池必须与当前事件循环同属一个线程，否则请求会挂死。"""
        loop = asyncio.get_running_loop()
        self._loop = loop
        if self.client is None or self._client_loop is not loop:
            if self.client is not None:
                try:
                    await self.client.close()
                except Exception:
                    pass
            self.client = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(
                    total=None,
                    sock_connect=self.settings.upstream_connect_timeout_s,
                    sock_read=self.settings.upstream_read_timeout_s,
                )
            )
            self._client_loop = loop
        return self.client

    # ---------- 下游鉴权（Bearer 与 x-api-key 双载体） ----------

    @staticmethod
    def _bearer_token(request: web.Request) -> str:
        auth = request.headers.get("authorization", "")
        return auth[7:].strip() if auth.lower().startswith("bearer ") else ""

    def downstream_key(self, request: web.Request) -> tuple[str, bool]:
        """返回 (实际生效的下游凭据原文, 是否双头冲突)。

        同时接受 Authorization: Bearer 与 x-api-key；两者都存在且不一致时
        视为冲突（401），不猜测、不回落。
        """
        bearer = self._bearer_token(request)
        xkey = (request.headers.get("x-api-key") or "").strip()
        if bearer and xkey and bearer != xkey:
            return "", True
        return (bearer or xkey), False

    def authorize(self, request: web.Request) -> bool:
        raw, conflict = self.downstream_key(request)
        if conflict or not raw:
            return False
        h = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        return h in self.storage.client_key_hashes()

    def client_key_id(self, request: web.Request) -> str:
        """下游 key 的 id（会话键材料之一）。取不到就退回 key 前缀的哈希。"""
        raw, conflict = self.downstream_key(request)
        if conflict or not raw:
            return ""
        h = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        return self.storage.client_key_id_by_hash(h) or h[:12]

    def _record_usage(
        self,
        *,
        rid: str,
        upstream_id: str,
        upstream_name: str,
        model: str,
        status: int,
        usage: dict | None,
        ttfb_ms: float | None,
    ) -> None:
        """把一次请求的用量写进 SQLite（用于历史统计）。写库失败不影响主流程。"""
        try:
            self.storage.add_usage_record(
                rid=rid,
                upstream_id=upstream_id,
                upstream_name=upstream_name,
                model=model,
                status=status,
                input_tokens=(usage or {}).get("in"),
                output_tokens=(usage or {}).get("out"),
                total_tokens=(usage or {}).get("total"),
                ttfb_ms=ttfb_ms,
            )
        except Exception:
            pass

    @staticmethod
    def _apply_upstream_auth(
        headers: dict[str, str], upstream, client_headers: dict[str, str] | None = None
    ) -> None:
        """统一的上游鉴权头改写（主转发 / 模型清单 / 探测共用）。

        - 无论哪条泳道，先剥掉下游的 authorization 与 x-api-key；
        - anthropic 泳道发 x-api-key，并补/透传 anthropic-version、anthropic-beta；
        - OpenAI 泳道发 Authorization: Bearer。
        """
        for k in list(headers.keys()):
            if k.lower() in ("authorization", "x-api-key"):
                headers.pop(k, None)
        protocol = getattr(upstream, "protocol", "") or "openai-responses"
        if protocol == "anthropic":
            headers["x-api-key"] = upstream.api_key or ""
            src = {k.lower(): v for k, v in (client_headers or {}).items()}
            version = src.get("anthropic-version") or headers.get("anthropic-version") or ""
            if not version:
                version = "2023-06-01"
            headers["anthropic-version"] = version
            beta = src.get("anthropic-beta") or headers.get("anthropic-beta") or ""
            if beta:
                headers["anthropic-beta"] = beta
        else:
            headers["authorization"] = f"Bearer {upstream.api_key}"
            headers.pop("x-api-key", None)

    def build_headers(self, request: web.Request, upstream) -> dict[str, str]:
        headers: dict[str, str] = {}
        for k, v in request.headers.items():
            low = k.lower()
            if low in HOP_BY_HOP or low in ("authorization", "x-api-key"):
                continue
            headers[k] = v
        self._apply_upstream_auth(headers, upstream, dict(request.headers))
        headers["host"] = _host_of(upstream.base_url)
        return headers

    def upstream_auth_headers(
        self, upstream, client_headers: dict[str, str] | None = None
    ) -> dict[str, str]:
        """非转发场景（拉模型 / 手动探测 / /v1/models）用的上游鉴权头。"""
        headers: dict[str, str] = {}
        self._apply_upstream_auth(headers, upstream, client_headers or {})
        return headers

    async def handle(self, request: web.Request) -> web.StreamResponse:
        path = request.path
        raw, conflict = self.downstream_key(request)
        shape_proto = "anthropic" if path.startswith("/v1/messages") else None
        if conflict or not raw:
            return _error_response(401, "invalid downstream key", "invalid_api_key", shape_proto)
        key_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        client_key = self.storage.client_key_by_hash(key_hash)
        if client_key is None:
            return _error_response(401, "invalid downstream key", "invalid_api_key", shape_proto)
        client_id = client_key.id or key_hash[:12]

        # 下游（Codex / SDK 等）拉模型列表：三条协议共用路径，单独判定泳道。
        if request.method == "GET" and path.rstrip("/") == "/v1/models":
            self.metrics.downstream_start(client_id)
            closed_m = False

            def close_models(ttfb_ms: float | None = None) -> None:
                nonlocal closed_m
                if closed_m:
                    return
                closed_m = True
                self.metrics.downstream_end(ttfb_ms, client_id=client_id)

            try:
                return await self._handle_models(request, raw, client_key)
            finally:
                close_models()

        protocol = detect_protocol(request.method, path)
        if protocol is None:
            self.metrics.downstream_start(client_id)
            self.metrics.downstream_end(client_id=client_id)
            return _error_response(
                404, f"no route for {request.method} {path}", "not_found", shape_proto
            )
        enabled = list(getattr(self.settings, "protocols", []) or [])
        if protocol not in enabled:
            self.metrics.downstream_start(client_id, protocol)
            self.metrics.downstream_end(client_id=client_id, protocol=protocol)
            return _error_response(
                404,
                f"protocol {protocol} is not enabled",
                "protocol_disabled",
                protocol,
            )
        allowed = list(getattr(client_key, "allowed_protocols", PROTOCOLS) or PROTOCOLS)
        if protocol not in allowed:
            self.metrics.downstream_start(client_id, protocol)
            self.metrics.downstream_end(client_id=client_id, protocol=protocol)
            return _error_response(
                403,
                f"downstream key is not allowed to use protocol {protocol}",
                "protocol_forbidden",
                protocol,
            )

        self.metrics.downstream_start(client_id, protocol)
        closed = False

        def close_downstream(ttfb_ms: float | None = None) -> None:
            """本次请求的下游在途只结算一次。

            请求可能从任意一处提前返回，也可能被取消（客户端断开）。
            靠各个 return 前手动配对很容易漏，这里统一兜底：漏掉的计数
            会让拓扑图上留一颗永不消失的小球。
            """
            nonlocal closed
            if closed:
                return
            closed = True
            self.metrics.downstream_end(ttfb_ms, client_id=client_id, protocol=protocol)

        try:
            return await self._handle_routed(
                request, client_id, protocol, raw, client_key, close_downstream
            )
        finally:
            close_downstream()

    async def _handle_routed(
        self,
        request: web.Request,
        client_id: str,
        protocol: str,
        raw_key: str,
        client_key,
        close_downstream,
    ) -> web.StreamResponse:
        path = request.path
        req_started = time.monotonic()

        def elapsed_ms() -> float:
            return (time.monotonic() - req_started) * 1000.0

        def log(level: str, kind: str, msg: str) -> None:
            self.log(level, kind, msg, protocol=protocol)

        upstream_desc = resolve_endpoint(protocol, request.method, path)
        if upstream_desc is None:
            self.metrics.flow_event(
                "fail", client_id=client_id, reason="route", protocol=protocol
            )
            close_downstream()
            return _error_response(
                404, f"no route for {request.method} {path}", "not_found", protocol
            )

        body = await request.read()
        skey = make_session_key(
            protocol,
            dict(request.headers),
            getattr(client_key, "id", "") or client_id,
            raw_key,
        )
        # 候选池严格按协议泳道过滤：绝不拿其他协议的通道顶替
        upstreams = [u for u in self.storage.list_upstreams() if u.protocol == protocol]
        if not upstreams:
            self.metrics.flow_event(
                "fail", client_id=client_id, reason="no_upstream", protocol=protocol
            )
            close_downstream()
            return _normalize_error(
                502, b"no upstream configured for this protocol", "no_upstream", protocol
            )

        # 一次下游请求一个短 rid，把这次请求牵出的所有日志行串起来。
        # resp_id 只有成功响应才有；失败行靠 rid + request_id 对账。
        rid = os.urandom(4).hex()
        labels = {u.id: upstream_label(upstreams, u.id) for u in upstreams}
        model_name = _extract_model(body)
        # 已知「没有这个模型」的通道：直接不进候选，一个请求都不发。
        absent = set()
        demoted = set()
        if model_name:
            try:
                absent = self.storage.absent_upstreams_for_model(model_name)
            except Exception:
                absent = set()
            # 清单是快照，可能不全：清单里查不到只降级，不排除
            try:
                for u in upstreams:
                    if u.id in absent:
                        continue
                    cat = self.storage.get_catalog(u.id)
                    if not cat or not cat.get("ok"):
                        continue
                    if cat.get("age_s", 1e9) > self.settings.model_catalog_ttl_s:
                        continue
                    models = self.storage.models_of(u.id)
                    if not models:
                        continue
                    if not model_matches(models, model_name):
                        demoted.add(u.id)
            except Exception:
                demoted = set()
        log(
            "info",
            "request",
            f"请求 ｜ rid={rid} ｜ {request.method} {path} ｜ "
            f"model={model_name or '-'} ｜ body={len(body)}B",
        )

        plan = self.selector.plan(
            upstreams,
            skey,
            absent_models=absent,
            demoted_models=demoted,
            protocol=protocol,
        )
        cand = [labels.get(u.id, u.name) for u in plan.candidates]
        sticky = labels.get(plan.sticky_id, "") if plan.sticky_id else ""
        skipped = [
            labels.get(uid, uid) for uid in absent if any(u.id == uid for u in upstreams)
        ]
        demoted_names = [
            labels.get(uid, uid) for uid in demoted if any(u.id == uid for u in upstreams)
        ]
        log(
            "info",
            "plan",
            f"候选 ｜ 顺序 {'→'.join(cand) if cand else '无'} ｜ 粘性={sticky or '无'}"
            + (f" ｜ 跳过(无此模型)={','.join(skipped)}" if skipped else "")
            + (f" ｜ 降级(清单里没有)={','.join(demoted_names)}" if demoted_names else ""),
        )
        last_body = b""
        last_code = "upstream_unavailable"

        while True:
            upstream = plan.next_upstream()
            if upstream is None:
                self.metrics.flow_event(
                    "fail", client_id=client_id, reason="all_upstreams_failed", protocol=protocol)
                close_downstream()
                return _normalize_error(502, last_body or b"all upstreams failed", last_code, protocol)

            phase = Phase.NOT_SENT
            attempt_started = time.monotonic()
            upstream_open = False

            def settle_upstream(
                *,
                ttfb_ms: float | None = None,
                ok: bool = True,
                cancel: bool = False,
            ) -> None:
                """本次上游尝试只结算一次，避免读首包阶段取消后留下幽灵计数。"""
                nonlocal upstream_open
                if not upstream_open:
                    return
                upstream_open = False
                if cancel:
                    self.metrics.upstream_abort(upstream.id)
                    return
                elapsed = (
                    ttfb_ms
                    if ttfb_ms is not None
                    else (time.monotonic() - attempt_started) * 1000
                )
                self.metrics.upstream_end(upstream.id, elapsed, ok=ok)

            try:
                client = await self.ensure_client()
                self.metrics.upstream_start(upstream.id)
                upstream_open = True
                resp = await client.request(
                    request.method,
                    upstream.base_url.rstrip("/") + upstream_desc.split(" ", 1)[1],
                    headers=self.build_headers(request, upstream),
                    data=body if body else None,
                    allow_redirects=False,
                )
            except asyncio.CancelledError:
                settle_upstream(cancel=True)
                self.metrics.flow_event(
                    "cancel", upstream.id, client_id, reason="cancelled", protocol=protocol)
                raise
            except Exception as exc:  # noqa: BLE001
                settle_upstream(ok=False)
                self.metrics.flow_event(
                    "fail", upstream.id, client_id, reason="connect_fail", protocol=protocol)
                rule = classify_exception(exc)
                self.health.record_failure(upstream.id, str(exc))
                self.selector.mark_failure(upstream.id)
                log(
                    "warn",
                    "upstream",
                    f"✗ {labels.get(upstream.id, upstream.name)} ｜ rid={rid} ｜ "
                    f"连接失败 ｜ rule=connect_fail ｜ {exc}",
                )
                if self.selector.should_switch(plan, rule, phase):
                    plan.mark_failed(upstream.id)
                    self.selector.note_switch(plan)
                    nxt = plan.next_upstream()
                    self.metrics.flow_event(
                        "switch", upstream.id, client_id, reason="connect_fail", protocol=protocol,
                        to=nxt.id if nxt else "", ms=elapsed_ms(),
                    )
                    log(
                        "info",
                        "switch",
                        f"切换 ｜ rid={rid} ｜ {labels.get(upstream.id, upstream.name)}"
                        + (f" → {labels.get(nxt.id, nxt.name)}" if nxt else " → 无候选"),
                    )
                    continue
                close_downstream()
                return _normalize_error(502, str(exc).encode("utf-8"), "connect_failed", protocol)

            status = resp.status
            if 200 <= status < 300:
                # 预提交缓冲：在预算内等首块；超首块预算视为该上游响应过慢，可换人
                try:
                    # readany() waits for actual payload bytes. read() may return
                    # an empty byte string as soon as headers arrive, which used
                    # to end the waiting phase before the first model event.
                    first = await asyncio.wait_for(
                        resp.content.readany(),
                        timeout=self.settings.precommit_budget_s,
                    )
                except asyncio.TimeoutError:
                    resp.close()
                    settle_upstream(ok=False)
                    self.metrics.flow_event(
                        "fail", upstream.id, client_id, reason="precommit_timeout", protocol=protocol)
                    self.health.record_failure(upstream.id, "precommit budget exceeded")
                    log(
                        "warn",
                        "upstream",
                        f"✗ {labels.get(upstream.id, upstream.name)} ｜ rid={rid} ｜ "
                        f"预提交等待超过 {self.settings.precommit_budget_s}s ｜ "
                        f"判定过慢 ｜ rule=connect_fail",
                    )
                    if self.selector.should_switch(plan, Rule.CONNECT_FAIL, phase):
                        plan.mark_failed(upstream.id)
                        self.selector.note_switch(plan)
                        nxt = plan.next_upstream()
                        self.metrics.flow_event(
                            "switch", upstream.id, client_id, reason="precommit_timeout", protocol=protocol,
                            to=nxt.id if nxt else "", ms=elapsed_ms(),
                        )
                        continue
                    close_downstream()
                    return _normalize_error(
                        504,
                        b"upstream did not send first chunk in time",
                        "precommit_timeout",
                        protocol,
                    )
                except asyncio.CancelledError:
                    resp.close()
                    settle_upstream(cancel=True)
                    self.metrics.flow_event(
                        "cancel", upstream.id, client_id, reason="cancelled", protocol=protocol)
                    raise
                except Exception as exc:  # noqa: BLE001
                    resp.close()
                    settle_upstream(ok=False)
                    self.metrics.flow_event(
                        "fail", upstream.id, client_id, reason="precommit_read_fail", protocol=protocol)
                    rule = classify_exception(exc)
                    self.health.record_failure(upstream.id, str(exc))
                    self.selector.mark_failure(upstream.id)
                    log(
                        "warn",
                        "upstream",
                        f"✗ {labels.get(upstream.id, upstream.name)} ｜ rid={rid} ｜ "
                        f"读取首包失败 ｜ rule=connect_fail ｜ {exc}",
                    )
                    if self.selector.should_switch(plan, rule, phase):
                        plan.mark_failed(upstream.id)
                        self.selector.note_switch(plan)
                        nxt = plan.next_upstream()
                        self.metrics.flow_event(
                            "switch", upstream.id, client_id, reason="precommit_read_fail", protocol=protocol,
                            to=nxt.id if nxt else "", ms=elapsed_ms(),
                        )
                        log(
                            "info",
                            "switch",
                            f"切换 ｜ rid={rid} ｜ {labels.get(upstream.id, upstream.name)}"
                            + (f" → {labels.get(nxt.id, nxt.name)}" if nxt else " → 无候选"),
                        )
                        continue
                    close_downstream()
                    return _normalize_error(
                        502, str(exc).encode("utf-8"), "precommit_read_failed", protocol
                    )
                phase = Phase.UPSTREAM_RESPONSE_STARTED
                ttfb_ms = (time.monotonic() - attempt_started) * 1000
                settle_upstream(ttfb_ms=ttfb_ms, ok=True)
                self.health.record_success(upstream.id)
                self.session_router.bind(skey, upstream.id)
                self.on_route(upstream.id)
                resp_id = _extract_response_id(first)
                usage_box: dict = {}
                stream = await self._commit_stream(
                    request,
                    resp,
                    first,
                    upstream.id,
                    resp_id,
                    usage_box,
                    client_id=client_id,
                    stream_hint=_wants_stream(body),
                    protocol=protocol,
                    started_at=req_started,
                )
                close_downstream(ttfb_ms)
                total_ms = (time.monotonic() - attempt_started) * 1000
                usage_txt = ""
                if usage_box:
                    usage_txt = (
                        f" usage=入{usage_box.get('in', '-')}"
                        f"/出{usage_box.get('out', '-')}"
                        f"/总{usage_box.get('total', '-')}"
                    )
                self._record_usage(
                    rid=rid,
                    upstream_id=upstream.id,
                    upstream_name=labels.get(upstream.id, upstream.name),
                    model=model_name,
                    status=status,
                    usage=usage_box,
                    ttfb_ms=ttfb_ms,
                )
                log(
                    "info",
                    "route",
                    f"✓ {labels.get(upstream.id, upstream.name)} ｜ rid={rid} ｜ {status} ｜ "
                    f"ttfb={ttfb_ms:.0f}ms ｜ 总={total_ms:.0f}ms ｜ "
                    f"resp_id={resp_id or '-'}{usage_txt}",
                )
                return stream

            try:
                body_bytes = await resp.read()
                await resp.release()
            except asyncio.CancelledError:
                resp.close()
                settle_upstream(cancel=True)
                self.metrics.flow_event(
                    "cancel", upstream.id, client_id, reason="cancelled", protocol=protocol)
                raise
            except Exception as exc:  # noqa: BLE001
                resp.close()
                settle_upstream(ok=False)
                self.metrics.flow_event(
                    "fail", upstream.id, client_id, reason="body_read_fail", protocol=protocol)
                log(
                    "warn",
                    "upstream",
                    f"✗ {labels.get(upstream.id, upstream.name)} ｜ rid={rid} ｜ "
                    f"读取错误响应失败 ｜ {exc}",
                )
                close_downstream()
                return _normalize_error(
                    502, b"upstream response read failed", "body_read_failed", protocol
                )
            settle_upstream(ok=False)
            self.metrics.flow_event(
                "fail", upstream.id, client_id, reason=f"http_{status}", protocol=protocol)
            # 「这条上游没有这个模型」跟「这条上游坏了」是两回事：
            # 前者换条通道就行，不该进健康度、不该把它拖进冷却。
            model_error = classify_model_error(body_bytes, status)
            if model_error:
                rule = Rule.MODEL_NOT_FOUND
            else:
                rule = classify_status(status)
            if rule is Rule.MODEL_NOT_FOUND:
                if model_name:
                    try:
                        self.storage.mark_model_absent(
                            upstream.id, model_name, self.settings.model_absence_ttl_s
                        )
                    except Exception:
                        pass
                # 后台纠偏：拉一次清单，看看到底支持哪些模型（不阻塞本次请求）
                try:
                    self._spawn(self.refresh_catalog(upstream))
                except Exception:
                    pass
            else:
                self.health.record_failure(upstream.id, f"HTTP {status}")
                self.selector.mark_failure(upstream.id)
            last_body = body_bytes
            last_code = {
                Rule.UPSTREAM_429: "upstream_429",
                Rule.UPSTREAM_5XX: "upstream_5xx",
                Rule.UPSTREAM_4XX: "upstream_4xx",
                Rule.MODEL_NOT_FOUND: "model_not_found",
            }.get(rule, "upstream_error")
            req_id = _extract_request_id(body_bytes)
            # 提示词过长这类错误，日志里点出来，省得再去翻原始报文
            low = body_bytes[:4000].lower()
            too_long = (
                b"prompt_too_long" in low
                or b"too many tokens" in low
                or b"maximum context length" in low
                or b"context_length_exceeded" in low
            )
            will_switch = self.selector.should_switch(plan, rule, phase)
            nxt = None
            if will_switch:
                plan.mark_failed(upstream.id)
                nxt = plan.next_upstream()
            self._record_usage(
                rid=rid,
                upstream_id=upstream.id,
                upstream_name=labels.get(upstream.id, upstream.name),
                model=model_name,
                status=status,
                usage=None,
                ttfb_ms=(time.monotonic() - attempt_started) * 1000,
            )
            log(
                "warn",
                "upstream",
                f"✗ {labels.get(upstream.id, upstream.name)} ｜ rid={rid} ｜ {status} ｜ "
                f"规则={last_code} ｜ request_id={req_id or '-'}"
                + (f" ｜ 提示=该上游没有这个模型({model_error})" if model_error else "")
                + (" ｜ 提示=疑似提示词超长" if too_long else "")
                + (f" ｜ → {labels.get(nxt.id, nxt.name)}" if nxt else ""),
            )
            if will_switch:
                self.selector.note_switch(plan)
                self.metrics.flow_event(
                    "switch", upstream.id, client_id, reason=last_code, protocol=protocol,
                    to=nxt.id if nxt else "", ms=elapsed_ms(),
                )
                continue
            close_downstream()
            return _normalize_error(502, last_body, last_code, protocol)

    async def _commit_stream(
        self,
        request: web.Request,
        resp,
        first: bytes,
        upstream_id: str = "",
        resp_id: str = "",
        usage_box: dict | None = None,
        client_id: str = "",
        stream_hint: bool = False,
        protocol: str = "",
        started_at: float | None = None,
    ) -> web.StreamResponse:
        """把上游响应提交给下游并透传剩余数据。"""

        def elapsed_ms() -> float | None:
            return (time.monotonic() - started_at) * 1000.0 if started_at else None

        ctype = resp.headers.get("Content-Type", "")
        streaming = _is_streaming_response(ctype) or (
            stream_hint and not _is_json_response(ctype)
        )
        if not ctype:
            ctype = "text/event-stream" if streaming else "application/json"
        encoding = resp.headers.get("Content-Encoding")
        headers = {"Content-Type": ctype, "Cache-Control": "no-cache"}
        if encoding:
            headers["Content-Encoding"] = encoding
        stream = web.StreamResponse(status=resp.status, headers=headers)
        ttfb_ms = None
        collector = UsageCollector()
        stream_started = False
        stream_closed = False
        completed = False

        def mark_streaming() -> None:
            nonlocal stream_started
            if not streaming or stream_started:
                return
            self.metrics.streaming_start(upstream_id, client_id, protocol=protocol)
            stream_started = True

        try:
            await stream.prepare(request)
            if first:
                # 首包到达后才从“等待小球”切换成“回包流体”；之前的等待
                # 阶段仍由 upstream inflight 计数驱动小球。
                mark_streaming()
                ttfb_ms = 0.0
                if resp_id:
                    self.session_router.bind_response(resp_id, upstream_id)
                if usage_box is not None:
                    collector.feed(first)
                    usage_box.update(collector.snapshot())
                await stream.write(first)
            async for chunk in resp.content.iter_any():
                if chunk:
                    mark_streaming()
                    if usage_box is not None:
                        collector.feed(chunk)
                        usage_box.update(collector.snapshot())
                    await stream.write(chunk)
            await stream.write_eof()
            completed = True
        except (ConnectionResetError, asyncio.CancelledError):
            if stream_started:
                self.metrics.streaming_end(upstream_id, client_id, protocol=protocol,
                    kind="cancel",
                    reason="cancelled",
                    ms=elapsed_ms(),
                )
                stream_closed = True
            else:
                self.metrics.flow_event(
                    "cancel", upstream_id, client_id, reason="cancelled", protocol=protocol,
                    ms=elapsed_ms(),
                )
            raise
        except Exception:
            if stream_started:
                self.metrics.streaming_end(upstream_id, client_id, protocol=protocol,
                    kind="fail",
                    reason="stream_break",
                    ms=elapsed_ms(),
                )
                stream_closed = True
            else:
                self.metrics.flow_event(
                    "fail", upstream_id, client_id, reason="stream_break", protocol=protocol,
                    ms=elapsed_ms(),
                )
            pass
        finally:
            resp.close()
            if stream_started and not stream_closed:
                self.metrics.streaming_end(
                    upstream_id, client_id, protocol=protocol, kind="done", ms=elapsed_ms()
                )
            elif completed:
                self.metrics.flow_event(
                    "done", upstream_id, client_id, reason="response", protocol=protocol,
                    ms=elapsed_ms(),
                )
        return stream

    def _models_protocol(self, request: web.Request, client_key):
        """GET /v1/models 的协议归属判定（§2.4）。

        不按 /v1 归组、不合并三路清单：选一条泳道，只给这条泳道的模型清单。
        返回 (protocol, error_response)。
        """
        headers = {k.lower(): v for k, v in request.headers.items()}
        bearer = self._bearer_token(request)
        xkey = (headers.get("x-api-key") or "").strip()
        enabled = list(getattr(self.settings, "protocols", []) or [])
        allowed = list(getattr(client_key, "allowed_protocols", PROTOCOLS) or PROTOCOLS)

        if headers.get("anthropic-version") or (xkey and not bearer):
            protocol = "anthropic"
        else:
            openai_enabled = [
                p for p in ("openai-responses", "openai-chat") if p in enabled
            ]
            if not openai_enabled:
                return None, _error_response(
                    404,
                    "no OpenAI protocol is enabled for /v1/models",
                    "protocol_disabled",
                    None,
                )
            candidates = [p for p in openai_enabled if p in allowed]
            if not candidates:
                return None, _error_response(
                    403,
                    "downstream key is not allowed to use OpenAI protocols",
                    "protocol_forbidden",
                    None,
                )
            if len(candidates) == 1:
                protocol = candidates[0]
            else:
                primary = self.settings.protocol
                if primary in candidates:
                    protocol = primary
                elif "openai-chat" in candidates:
                    protocol = "openai-chat"
                else:
                    protocol = "openai-responses"

        if protocol not in enabled:
            return None, _error_response(
                404,
                f"protocol {protocol} is not enabled",
                "protocol_disabled",
                protocol,
            )
        if protocol not in allowed:
            return None, _error_response(
                403,
                f"downstream key is not allowed to use protocol {protocol}",
                "protocol_forbidden",
                protocol,
            )
        return protocol, None

    async def _handle_models(
        self, request: web.Request, raw_key: str = "", client_key=None
    ) -> web.StreamResponse:
        """下游的 GET /v1/models。

        语义要跟真实请求一致：这次会走哪条泳道的哪条上游，就给那条上游的
        模型清单（按 §2.4 判定协议）。各上游清单可能不同，给并集会让下游
        选中别的通道才有的模型；缓存兜底也只限本泳道。
        """
        if client_key is None:
            raw_key, conflict = self.downstream_key(request)
            if conflict or not raw_key:
                return _error_response(401, "invalid downstream key", "invalid_api_key", None)
            h = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
            client_key = self.storage.client_key_by_hash(h)
            if client_key is None:
                return _error_response(401, "invalid downstream key", "invalid_api_key", None)
        protocol, err = self._models_protocol(request, client_key)
        if err is not None:
            return err
        skey = make_session_key(
            protocol,
            dict(request.headers),
            getattr(client_key, "id", "") or "",
            raw_key,
        )
        upstreams = [u for u in self.storage.list_upstreams() if u.protocol == protocol]
        plan = self.selector.plan(upstreams, skey, protocol=protocol)
        client = await self.ensure_client()
        while True:
            upstream = plan.next_upstream()
            if upstream is None:
                break
            # 缓存优先：这条上游的清单还在有效期内就直接用缓存，
            # 不去戳上游——否则下游每问一次清单，上游就被拉一次。
            cat = None
            try:
                cat = self.storage.get_catalog(upstream.id)
            except Exception:
                cat = None
            if (
                cat
                and cat.get("ok")
                and cat.get("body")
                and cat.get("age_s", 1e9) <= self.settings.model_catalog_ttl_s
            ):
                self.log(
                    "info",
                    "models",
                    f"下游 /v1/models ｜ {protocol} ｜ {self._up_label(upstream.id, upstream.name)} ｜ "
                    f"命中缓存 ｜ {cat.get('models_count')} 个 ｜ "
                    f"{cat.get('age_s', 0):.0f}s 前",
                    protocol=protocol,
                )
                return web.Response(
                    body=cat["body"].encode("utf-8"),
                    status=200,
                    content_type="application/json",
                    headers={"Cache-Control": "no-cache"},
                )
            for path in ("/v1/models", "/models"):
                try:
                    headers = self.upstream_auth_headers(upstream, dict(request.headers))
                    headers["accept"] = "application/json"
                    resp = await client.get(
                        upstream.base_url.rstrip("/") + path,
                        headers=headers,
                    )
                    body = await resp.read()
                    await resp.release()
                except Exception as exc:  # noqa: BLE001
                    # 读操作失败只记日志，不计入通道健康度（上游可能只是没这个端点）
                    self.log(
                        "warn",
                        "models",
                        f"下游 /v1/models ｜ {protocol} ｜ {self._up_label(upstream.id, upstream.name)} ｜ {path} 失败 ｜ {str(exc)[:120]}",
                        protocol=protocol,
                    )
                    continue
                if 200 <= resp.status < 300:
                    self.health.record_success(upstream.id)
                    # 顺手把这份清单存下来：请求路径上就不用再拉了
                    try:
                        text = body.decode("utf-8", "replace")
                        models = _parse_models(text)
                        self.storage.replace_upstream_models(upstream.id, models)
                        self.storage.save_catalog(
                            upstream.id, True, models, text[:1024 * 1024]
                        )
                        for m in models:
                            self.storage.clear_model_absent(upstream.id, m)
                    except Exception:
                        pass
                    self.log(
                        "info",
                        "models",
                        f"下游 /v1/models ｜ {protocol} ｜ {self._up_label(upstream.id, upstream.name)} ｜ "
                        f"转发成功 ｜ {path} ｜ 已缓存",
                        protocol=protocol,
                    )
                    return web.Response(
                        body=body,
                        status=200,
                        content_type="application/json",
                        headers={"Cache-Control": "no-cache"},
                    )
                self.log(
                    "warn",
                    "models",
                    f"下游 /v1/models ｜ {protocol} ｜ {self._up_label(upstream.id, upstream.name)} ｜ {path} HTTP {resp.status}",
                    protocol=protocol,
                )
            # 这条上游不支持清单端点：本次请求跳过它，但不计入健康度
            plan.mark_failed(upstream.id)
            try:
                self.storage.save_catalog(upstream.id, False, [], "")
            except Exception:
                pass

        # 兜底：只使用选中泳道的本地缓存清单，绝不使用三路并集
        known: list[str] = []
        try:
            known = self.storage.known_models([u.id for u in upstreams])
        except Exception:
            known = []
        if known:
            self.log(
                "info",
                "models",
                f"下游 /v1/models ｜ {protocol} ｜ 本地缓存兜底 ｜ {len(known)} 个",
                protocol=protocol,
            )
            if protocol == "anthropic":
                return web.json_response(
                    {
                        "data": [{"id": m, "type": "model"} for m in known],
                        "has_more": False,
                        "first_id": known[0],
                        "last_id": known[-1],
                    }
                )
            return web.json_response(
                {
                    "object": "list",
                    "data": [{"id": m, "object": "model"} for m in known],
                }
            )
        return _error_response(
            502,
            "no upstream can serve /v1/models",
            "models_unavailable",
            protocol,
        )

    def _up_label(self, upstream_id: str, fallback: str = "") -> str:
        """「槽位 通道名」，取不到就退回原名。"""
        try:
            ups = self.storage.list_upstreams()
        except Exception:
            ups = []
        return upstream_label(ups, upstream_id) or fallback

    async def manual_probe(self, upstream, model: str = "gpt-4o-mini") -> dict:
        """手动探测：发一个最小请求。可能计费，UI 需明示。

        协议、路径、请求体与鉴权头都读取上游自己的 protocol，不读全局主协议。
        """
        client = await self.ensure_client()
        model = (model or upstream.model or "").strip()
        if not model:
            return {
                "ok": False,
                "status": None,
                "ms": 0,
                "body": "先从上游拉取模型列表并选择一个模型，再探测",
            }
        proto = getattr(upstream, "protocol", "") or self.settings.protocol
        payload = _probe_payload(proto, model)
        path = {
            "openai-responses": "/v1/responses",
            "openai-chat": "/v1/chat/completions",
            "anthropic": "/v1/messages",
        }.get(proto, "/v1/responses")
        started = time.monotonic()
        try:
            headers = self.upstream_auth_headers(upstream)
            headers["content-type"] = "application/json"
            resp = await client.post(
                upstream.base_url.rstrip("/") + path,
                headers=headers,
                json=payload,
            )
            body = await resp.text()
            return {
                "ok": resp.status < 400,
                "status": resp.status,
                "ms": int((time.monotonic() - started) * 1000),
                "body": body[:400],
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "status": None,
                "ms": int((time.monotonic() - started) * 1000),
                "body": str(exc)[:400],
            }

    async def list_models(self, upstream) -> dict:
        """从上游拉模型清单。只读、不计费。

        路径容错：先试标准的 /v1/models，再试 /models
        （部分中转把清单挂在后者）。任一路径 2xx 即停。
        """
        client = await self.ensure_client()
        started = time.monotonic()
        last: dict = {
            "ok": False,
            "status": None,
            "ms": 0,
            "models": [],
            "body": "",
            "path": None,
        }
        for path in ("/v1/models", "/models"):
            url = upstream.base_url.rstrip("/") + path
            try:
                headers = self.upstream_auth_headers(upstream)
                headers["accept"] = "application/json"
                resp = await client.get(url, headers=headers)
                body = await resp.text()
            except Exception as exc:  # noqa: BLE001
                last = {
                    "ok": False,
                    "status": None,
                    "ms": int((time.monotonic() - started) * 1000),
                    "models": [],
                    "body": str(exc)[:400],
                    "path": path,
                }
                continue
            ms = int((time.monotonic() - started) * 1000)
            if resp.status >= 400:
                last = {
                    "ok": False,
                    "status": resp.status,
                    "ms": ms,
                    "models": [],
                    "body": body[:400],
                    "path": path,
                }
                continue
            models = _parse_models(body)
            return {
                "ok": True,
                "status": resp.status,
                "ms": ms,
                "models": models,
                "body": body[:200] if not models else "",
                # 原样转发用：下游 /v1/models 要的是上游这份清单本身
                "raw_body": body[:1024 * 1024],
                "path": path,
            }
        last["ms"] = int((time.monotonic() - started) * 1000)
        return last

    async def tcp_probe(self, upstream) -> bool:
        """主动探活：只测 TCP 可达性，不发请求、不计费。"""
        from urllib.parse import urlsplit

        p = urlsplit(upstream.base_url)
        host = p.hostname
        port = p.port or (443 if p.scheme == "https" else 80)
        if not host:
            return False
        try:
            conn = asyncio.open_connection(host, port)
            reader, writer = await asyncio.wait_for(conn, timeout=self.settings.probe_timeout_s)
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
            return True
        except Exception:
            return False


def build_app(gateway: Gateway) -> web.Application:
    app = web.Application(client_max_size=512 * 1024 * 1024)
    app.router.add_route("*", "/{tail:.*}", gateway.handle)
    return app
