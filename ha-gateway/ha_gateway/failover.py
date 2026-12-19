"""故障转移选择逻辑（纯逻辑，便于单测）。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from .models import Health, Phase, Rule, Upstream


def classify_status(status: int | None) -> Rule | None:
    """把上游 HTTP 状态码映射到规则组。"""
    if status is None:
        return Rule.CONNECT_FAIL
    if status == 429:
        return Rule.UPSTREAM_429
    if 500 <= status < 600:
        return Rule.UPSTREAM_5XX
    if 400 <= status < 500:
        return Rule.UPSTREAM_4XX
    return None


def classify_exception(exc: BaseException) -> Rule:
    return Rule.CONNECT_FAIL


@dataclass
class RequestPlan:
    """一次下游请求的上游尝试计划。"""

    candidates: list[Upstream] = field(default_factory=list)
    sticky_id: str | None = None
    switched: int = 0
    excluded: set[str] = field(default_factory=set)
    session_key: str | None = None

    def next_upstream(self) -> Upstream | None:
        for c in self.candidates:
            if c.id not in self.excluded:
                return c
        return None

    def can_switch(self) -> bool:
        return self.switched < self.max_switches

    max_switches: int = 2

    def mark_failed(self, upstream_id: str) -> None:
        self.excluded.add(upstream_id)
        self.switched += 1

    def remaining(self) -> list[Upstream]:
        return [c for c in self.candidates if c.id not in self.excluded]


class UpstreamSelector:
    """根据粘性、健康、驻留与预算排出候选顺序。"""

    def __init__(self, settings, health, session_router=None) -> None:
        self.settings = settings
        self.health = health
        self.session_router = session_router
        self._rr = 0
        self._cool_until: dict[str, float] = {}

    def mark_failure(self, upstream_id: str) -> None:
        """刚失败的上下游一个最小驻留窗口内不再被选中（防横跳）。"""
        self._cool_until[upstream_id] = time.monotonic() + self.settings.min_residency_s

    def cool_remaining(self, upstream_id: str) -> float:
        """该通道还剩多少秒处于失败冷却期（无冷却返回 0）。"""
        until = self._cool_until.get(upstream_id)
        if not until:
            return 0.0
        return max(0.0, until - time.monotonic())

    def plan(
        self,
        upstreams: list[Upstream],
        session_key: str | None,
        absent_models: set[str] | None = None,
        demoted_models: set[str] | None = None,
        protocol: str | None = None,
    ) -> RequestPlan:
        """排候选顺序。

        ``absent_models`` 是「已知没有这个模型」的上游 id 集合：
        这些通道直接不进候选，请求一个都不发。
        ``demoted_models`` 是「清单里查不到这个模型」的上游 id 集合：
        它们排在最后——清单可能不全，所以只是降级，不是排除。
        但如果全被排空了，就退回完整名单（fail-open）——
        宁可多失败一次，也不能让请求无处可去。

        ``protocol`` 不为空时，锁定/排除只读取该协议泳道自己的配置；
        为空时（旧调用方式）沿用全局旧字段。
        """
        pool_ids = {u.id for u in upstreams}
        if protocol:
            forced_map = getattr(self.settings, "forced_upstream_by_protocol", {}) or {}
            excluded_map = getattr(self.settings, "excluded_upstreams_by_protocol", {}) or {}
            excluded = set(excluded_map.get(protocol, []) or [])
            forced_id = forced_map.get(protocol, "") or ""
            # 兼容直接写旧字段的旧数据/旧调用：只认属于本泳道的 id
            if not forced_id:
                legacy_forced = getattr(self.settings, "forced_upstream_id", "") or ""
                if legacy_forced in pool_ids:
                    forced_id = legacy_forced
            legacy_ex = getattr(self.settings, "excluded_upstream_ids", []) or []
            if legacy_ex:
                excluded |= {x for x in legacy_ex if x in pool_ids}
        else:
            excluded = set(getattr(self.settings, "excluded_upstream_ids", []) or [])
            forced_id = getattr(self.settings, "forced_upstream_id", "") or ""
        alive = [u for u in upstreams if u.enabled and u.id not in excluded]
        absent = absent_models or set()
        demoted = demoted_models or set()
        if absent:
            trimmed = [u for u in alive if u.id not in absent]
            if trimmed:
                alive = trimmed
        enabled_all = [u for u in upstreams if u.enabled]
        now = time.monotonic()
        cooled = {uid for uid, until in self._cool_until.items() if until > now}
        if len(alive) > len(cooled & {u.id for u in alive}):
            fresh = [u for u in alive if u.id not in cooled]
        else:
            fresh = list(alive)
        sticky_id: str | None = None
        if session_key and self.session_router is not None:
            sticky_id = self.session_router.lookup(session_key, {u.id for u in alive})

        ordered: list[Upstream] = []
        # 手动锁定的通道优先（健康可用时）
        # 锁定与排除在设置层互斥（写入时互相摘除），这里不再需要覆盖逻辑
        if forced_id:
            # 手动锁定的通道如果已知没有这个模型，也不硬塞（除非只剩它）
            forced_pool = [u for u in enabled_all if u.id not in absent] or enabled_all
            for u in forced_pool:
                if u.id == forced_id and self.health.usable(u.id):
                    ordered.append(u)
                    break
        if sticky_id:
            for u in fresh:
                if (
                    u.id == sticky_id
                    and self.health.usable(u.id)
                    and u.id not in demoted
                    and u.id not in {x.id for x in ordered}
                ):
                    ordered.append(u)
        rest = [u for u in fresh if u.id != sticky_id and u.id not in {x.id for x in ordered}]
        # 健康优先，然后轮转，避免总是压同一台
        rest.sort(key=lambda u: (self.health.health_of(u.id) is Health.DOWN, -u.weight))
        if rest:
            k = self._rr % len(rest)
            self._rr += 1
            rest = rest[k:] + rest[:k]
        # 清单里查不到这个模型的，排到最后（降级不是排除）
        head = [u for u in rest if u.id not in demoted]
        tail = [u for u in rest if u.id in demoted]
        ordered.extend(head)
        ordered.extend(tail)

        return RequestPlan(
            candidates=ordered,
            sticky_id=sticky_id,
            max_switches=self.settings.max_switches_per_request,
            session_key=session_key,
        )

    def switch_allowed(self, rule: Rule | None) -> bool:
        if rule is None:
            return False
        return bool(self.settings.rules.get(rule, False))

    def should_switch(self, plan: RequestPlan, rule: Rule | None, phase: Phase) -> bool:
        """是否可以换上游继续尝试。"""
        if phase is Phase.DOWNSTREAM_COMMITTED:
            return False
        if not plan.can_switch():
            return False
        if not plan.remaining():
            return False
        if rule is None:
            return False
        # 短时间来回横跳兜底：同一会话在窗口内切换过多就不再切
        if (
            self.session_router is not None
            and plan.session_key
            and self.session_router.switch_count(plan.session_key)
            >= self.settings.max_switches_per_minute
        ):
            return False
        return self.switch_allowed(rule)

    def note_switch(self, plan: RequestPlan) -> None:
        """记录一次真实发生的切换（用于短时间横跳兜底）。"""
        if self.session_router is not None and plan.session_key:
            self.session_router.note_switch(plan.session_key)

    def prefer_sticky(self, plan: RequestPlan) -> bool:
        return plan.sticky_id is not None and plan.sticky_id not in plan.excluded
