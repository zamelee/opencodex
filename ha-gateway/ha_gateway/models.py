"""数据模型。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum

# 三条协议泳道的固定顺序（UI 从上到下、路由注册表顺序一致）
PROTOCOLS: list[str] = ["openai-responses", "openai-chat", "anthropic"]

PROTOCOL_LABELS: dict[str, str] = {
    "openai-responses": "responses",
    "openai-chat": "chat",
    "anthropic": "anthropic",
}

PROTOCOL_PATHS: dict[str, str] = {
    "openai-responses": "/v1/responses",
    "openai-chat": "/v1/chat/completions",
    "anthropic": "/v1/messages",
}


class Health(str, Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    DOWN = "down"


class Phase(str, Enum):
    """一次上游尝试所处的传输阶段。"""

    NOT_SENT = "not_sent"
    PARTIALLY_SENT = "partially_sent"
    FULLY_SENT = "fully_sent"
    UPSTREAM_RESPONSE_STARTED = "upstream_response_started"
    DOWNSTREAM_COMMITTED = "downstream_committed"


class Rule(str, Enum):
    """参与自动切换的状态组。"""

    CONNECT_FAIL = "connect_fail"
    UPSTREAM_5XX = "upstream_5xx"
    UPSTREAM_429 = "upstream_429"
    UPSTREAM_4XX = "upstream_4xx"
    MODEL_NOT_FOUND = "model_not_found"
    POST_COMMIT_BREAK = "post_commit_break"


DEFAULT_RULES: dict[Rule, bool] = {
    Rule.CONNECT_FAIL: True,
    Rule.UPSTREAM_5XX: True,
    Rule.UPSTREAM_429: True,
    Rule.UPSTREAM_4XX: False,
    # 「这条上游没有这个模型」不是通道坏了，是选错了人——换一条就行。
    Rule.MODEL_NOT_FOUND: True,
    Rule.POST_COMMIT_BREAK: False,
}


RULE_LABELS: dict[Rule, str] = {
    Rule.CONNECT_FAIL: "连接失败 / DNS 失败",
    Rule.UPSTREAM_5XX: "上游 5xx",
    Rule.UPSTREAM_429: "上游 429（限流）",
    Rule.UPSTREAM_4XX: "上游 4xx（除 429）",
    Rule.MODEL_NOT_FOUND: "上游没有这个模型",
    Rule.POST_COMMIT_BREAK: "已提交后断流",
}


@dataclass
class Upstream:
    id: str
    name: str
    provider: str
    base_url: str
    api_key: str = ""  # 内存中的明文，落库时加密
    protocol: str = "openai-responses"
    enabled: bool = True
    weight: int = 1
    model: str = ""  # 探测用的模型名（探测前先从上游拉模型列表选一个）


@dataclass
class ClientKey:
    id: str
    label: str
    key: str  # 明文，仅内存；落库用 hash
    enabled: bool = True
    # 允许调用的协议通道；默认三路全通（兼容旧数据与"一把 key 通用"）
    allowed_protocols: list[str] = field(default_factory=lambda: list(PROTOCOLS))


@dataclass
class Settings:
    protocol: str = "openai-responses"  # 主协议（兼容旧接口与 /v1/models 默认）
    protocols: list[str] = field(default_factory=lambda: ["openai-responses"])
    listen_host: str = "127.0.0.1"
    listen_port: int = 10110
    web_host: str = "127.0.0.1"
    web_port: int = 10111
    precommit_budget_s: float = 15.0
    upstream_read_timeout_s: float = 300.0
    upstream_connect_timeout_s: float = 10.0
    max_switches_per_request: int = 2
    max_switches_per_minute: int = 5
    min_residency_s: float = 30.0
    probe_interval_s: float = 3.0
    probe_timeout_s: float = 2.0
    fail_threshold: int = 3
    recover_threshold: int = 5
    sticky_ttl_s: float = 24 * 3600
    retry_after_commit: bool = False
    # 手动锁定 / 排除：按协议泳道独立（新结构），旧单值字段保留为汇总视图
    forced_upstream_by_protocol: dict[str, str] = field(default_factory=dict)
    excluded_upstreams_by_protocol: dict[str, list[str]] = field(default_factory=dict)
    forced_upstream_id: str = ""  # 旧字段：主协议/唯一锁定的汇总
    excluded_upstream_ids: list[str] = field(default_factory=list)
    rules: dict[Rule, bool] = field(default_factory=lambda: dict(DEFAULT_RULES))
    # 「这条上游没有这个模型」的否定缓存时长（秒）
    model_absence_ttl_s: float = 900.0
    # 模型清单的可用期（秒）：超过就重新拉
    model_catalog_ttl_s: float = 600.0
    # 后台刷新模型清单的间隔（秒）
    model_catalog_refresh_s: float = 300.0
    # 上游没有 /v1/models 端点时的负缓存时长（秒）：别反复去戳
    model_catalog_missing_ttl_s: float = 3600.0
    # 是否启用模型清单缓存与后台刷新
    model_catalog_enabled: bool = True
    # 上游清单里只有短名（如 MiniMax-M3.1-Flash）时，把带供应商前缀的
    # 请求模型名（如 m.aiio.chat/MiniMax-M3.1-Flash）按清单改写后再发。
    # 只有"原样发不过去、短名能对上"才会改写，清单里有原样名则不动。
    model_name_compat: bool = True


@dataclass
class HealthState:
    upstream_id: str
    health: Health = Health.HEALTHY
    consecutive_fail: int = 0
    consecutive_ok: int = 0
    last_error: str = ""
    last_ok_at: float = 0.0  # monotonic
    last_change_at: float = 0.0  # monotonic，最小驻留计时用
    down_since: float = 0.0

    def snapshot(self) -> dict:
        return {
            "upstream_id": self.upstream_id,
            "health": self.health.value,
            "consecutive_fail": self.consecutive_fail,
            "consecutive_ok": self.consecutive_ok,
            "last_error": self.last_error,
        }


@dataclass
class Attempt:
    """一次上游尝试的结果。"""

    upstream_id: str
    phase: Phase
    status: int | None = None
    error: str = ""
    rule: Rule | None = None
    switchable: bool = False


def now_mono() -> float:
    return time.monotonic()
