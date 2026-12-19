"""SQLite 持久化层。"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid

from . import crypto
from .models import (
    DEFAULT_RULES,
    PROTOCOLS,
    ClientKey,
    Rule,
    Settings,
    Upstream,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS upstreams (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    provider TEXT NOT NULL,
    base_url TEXT NOT NULL,
    api_key_enc TEXT NOT NULL,
    protocol TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    weight INTEGER NOT NULL DEFAULT 1,
    model TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS client_keys (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    key_prefix TEXT NOT NULL,
    key_enc TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    allowed_protocols TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS session_routes (
    session_key TEXT PRIMARY KEY,
    upstream_id TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS response_routes (
    response_id TEXT PRIMARY KEY,
    upstream_id TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS rules (
    rule_group TEXT NOT NULL,
    rule_key TEXT NOT NULL,
    enabled INTEGER NOT NULL,
    PRIMARY KEY (rule_group, rule_key)
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    level TEXT NOT NULL,
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    detail TEXT,
    protocol TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS usage_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    rid TEXT NOT NULL DEFAULT '',
    upstream_id TEXT NOT NULL DEFAULT '',
    upstream_name TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    status INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER,
    output_tokens INTEGER,
    total_tokens INTEGER,
    ttfb_ms REAL
);
CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage_records(ts);
CREATE TABLE IF NOT EXISTS upstream_models (
    upstream_id TEXT NOT NULL,
    model TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (upstream_id, model)
);
CREATE TABLE IF NOT EXISTS upstream_model_absent (
    upstream_id TEXT NOT NULL,
    model TEXT NOT NULL,
    absent_until REAL NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (upstream_id, model)
);
CREATE TABLE IF NOT EXISTS upstream_catalog (
    upstream_id TEXT PRIMARY KEY,
    fetched_at REAL NOT NULL,
    ok INTEGER NOT NULL DEFAULT 0,
    models_count INTEGER NOT NULL DEFAULT 0,
    body TEXT NOT NULL DEFAULT ''
);
"""


class Storage:
    def __init__(self, path: str | None = None) -> None:
        self.path = path or os.path.join(crypto.data_dir(), "ha-gateway.db")
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._migrate()
            self._conn.commit()

    def _migrate(self) -> None:
        """老库补列（子项目迭代期间保持向后兼容）。"""
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(client_keys)")}
        if "key_enc" not in cols:
            self._conn.execute(
                "ALTER TABLE client_keys ADD COLUMN key_enc TEXT NOT NULL DEFAULT ''"
            )
        if "allowed_protocols" not in cols:
            self._conn.execute(
                "ALTER TABLE client_keys ADD COLUMN allowed_protocols TEXT NOT NULL DEFAULT ''"
            )
        up_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(upstreams)")}
        if "model" not in up_cols:
            self._conn.execute(
                "ALTER TABLE upstreams ADD COLUMN model TEXT NOT NULL DEFAULT ''"
            )
        ev_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(events)")}
        if "protocol" not in ev_cols:
            self._conn.execute(
                "ALTER TABLE events ADD COLUMN protocol TEXT NOT NULL DEFAULT ''"
            )

    # ---------- settings ----------

    def _upstream_protocol_map(self) -> dict[str, str]:
        rows = self._conn.execute("SELECT id, protocol FROM upstreams").fetchall()
        return {r["id"]: r["protocol"] for r in rows}

    @staticmethod
    def _clean_protocols(value: object) -> list[str]:
        out: list[str] = []
        if isinstance(value, (list, tuple, set)):
            for p in value:
                if isinstance(p, str) and p in PROTOCOLS and p not in out:
                    out.append(p)
        return [p for p in PROTOCOLS if p in out]

    @staticmethod
    def _parse_json(value: str, default):
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            return default

    def _normalize_lock_settings(self, s: Settings, proto_map: dict[str, str]) -> None:
        """把旧全局字段与新 per-protocol 映射对齐，并保证锁定与排除互斥。"""
        forced_map: dict[str, str] = {}
        for p, uid in (s.forced_upstream_by_protocol or {}).items():
            if p in PROTOCOLS and isinstance(uid, str) and uid:
                forced_map[p] = uid
        excluded_map: dict[str, list[str]] = {}
        for p, ids in (s.excluded_upstreams_by_protocol or {}).items():
            if p not in PROTOCOLS or not isinstance(ids, (list, tuple)):
                continue
            clean = []
            for uid in ids:
                if isinstance(uid, str) and uid and uid not in clean:
                    clean.append(uid)
            if clean:
                excluded_map[p] = clean

        # 旧字段兜底：只写旧字段（或旧数据升级）时，按上游所属协议归位
        legacy_forced = (s.forced_upstream_id or "").strip()
        if legacy_forced and legacy_forced not in forced_map.values():
            p = proto_map.get(legacy_forced) or s.protocol
            if p in PROTOCOLS:
                forced_map.setdefault(p, legacy_forced)
        merged_excluded = {uid for ids in excluded_map.values() for uid in ids}
        for uid in s.excluded_upstream_ids or []:
            if not isinstance(uid, str) or not uid or uid in merged_excluded:
                continue
            p = proto_map.get(uid) or s.protocol
            if p in PROTOCOLS:
                excluded_map.setdefault(p, []).append(uid)
                merged_excluded.add(uid)

        # 锁定与排除互斥：同一泳道内以锁定为准
        for p, uid in list(forced_map.items()):
            if uid in excluded_map.get(p, []):
                excluded_map[p] = [x for x in excluded_map[p] if x != uid]
        # 清理空名单
        excluded_map = {p: ids for p, ids in excluded_map.items() if ids}
        # 旧字段改为汇总视图
        s.forced_upstream_by_protocol = forced_map
        s.excluded_upstreams_by_protocol = excluded_map
        s.forced_upstream_id = next(
            (forced_map[p] for p in PROTOCOLS if forced_map.get(p)), ""
        )
        summary: list[str] = []
        for p in PROTOCOLS:
            for uid in excluded_map.get(p, []):
                if uid not in summary:
                    summary.append(uid)
        s.excluded_upstream_ids = summary

    def load_settings(self) -> Settings:
        s = Settings()
        rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
        raw = {r["key"]: r["value"] for r in rows}
        for name in (
            "protocol",
            "listen_host",
            "web_host",
            "forced_upstream_id",
        ):
            if name in raw:
                setattr(s, name, raw[name])
        if "protocols" in raw:
            parsed = self._clean_protocols(self._parse_json(raw["protocols"], []))
            if parsed:
                s.protocols = parsed
        if not s.protocols:
            s.protocols = [s.protocol] if s.protocol in PROTOCOLS else ["openai-responses"]
        if s.protocol not in PROTOCOLS:
            s.protocol = "openai-responses"
        if s.protocol not in s.protocols:
            s.protocols = [s.protocol] + [p for p in s.protocols if p != s.protocol]
        for name in (
            "listen_port",
            "web_port",
            "max_switches_per_request",
            "max_switches_per_minute",
            "fail_threshold",
            "recover_threshold",
        ):
            if name in raw:
                try:
                    setattr(s, name, int(raw[name]))
                except ValueError:
                    pass
        for name in (
            "precommit_budget_s",
            "upstream_read_timeout_s",
            "upstream_connect_timeout_s",
            "min_residency_s",
            "probe_interval_s",
            "probe_timeout_s",
            "sticky_ttl_s",
            "model_absence_ttl_s",
            "model_catalog_ttl_s",
            "model_catalog_refresh_s",
            "model_catalog_missing_ttl_s",
        ):
            if name in raw:
                try:
                    setattr(s, name, float(raw[name]))
                except ValueError:
                    pass
        if "retry_after_commit" in raw:
            s.retry_after_commit = raw["retry_after_commit"] == "1"
        if "model_catalog_enabled" in raw:
            s.model_catalog_enabled = raw["model_catalog_enabled"] == "1"
        if "model_name_compat" in raw:
            s.model_name_compat = raw["model_name_compat"] == "1"
        if "excluded_upstream_ids" in raw:
            parsed = self._parse_json(raw["excluded_upstream_ids"], [])
            if isinstance(parsed, list):
                s.excluded_upstream_ids = [x for x in parsed if isinstance(x, str)]
        if "forced_upstream_by_protocol" in raw:
            parsed = self._parse_json(raw["forced_upstream_by_protocol"], {})
            if isinstance(parsed, dict):
                s.forced_upstream_by_protocol = {
                    str(k): str(v)
                    for k, v in parsed.items()
                    if k in PROTOCOLS and isinstance(v, str) and v
                }
        if "excluded_upstreams_by_protocol" in raw:
            parsed = self._parse_json(raw["excluded_upstreams_by_protocol"], {})
            if isinstance(parsed, dict):
                s.excluded_upstreams_by_protocol = {
                    str(k): [x for x in v if isinstance(x, str)]
                    for k, v in parsed.items()
                    if k in PROTOCOLS and isinstance(v, list)
                }
        proto_map = self._upstream_protocol_map()
        self._normalize_lock_settings(s, proto_map)
        rules = dict(DEFAULT_RULES)
        for r in self._conn.execute("SELECT rule_key, enabled FROM rules"):
            try:
                rules[Rule(r["rule_key"])] = bool(r["enabled"])
            except ValueError:
                continue
        s.rules = rules
        return s

    def save_settings(self, s: Settings) -> None:
        proto_map = self._upstream_protocol_map()
        # 写入前把旧字段归位并保证互斥；同时把规范化结果写回 s
        self._normalize_lock_settings(s, proto_map)
        protocols = self._clean_protocols(s.protocols)
        if not protocols:
            protocols = [s.protocol] if s.protocol in PROTOCOLS else ["openai-responses"]
        s.protocols = protocols
        if s.protocol not in protocols:
            s.protocol = protocols[0]
        data = {
            "protocol": s.protocol,
            "protocols": json.dumps(s.protocols),
            "listen_host": s.listen_host,
            "listen_port": str(s.listen_port),
            "web_host": s.web_host,
            "web_port": str(s.web_port),
            "precommit_budget_s": str(s.precommit_budget_s),
            "upstream_read_timeout_s": str(s.upstream_read_timeout_s),
            "upstream_connect_timeout_s": str(s.upstream_connect_timeout_s),
            "max_switches_per_request": str(s.max_switches_per_request),
            "max_switches_per_minute": str(s.max_switches_per_minute),
            "min_residency_s": str(s.min_residency_s),
            "probe_interval_s": str(s.probe_interval_s),
            "probe_timeout_s": str(s.probe_timeout_s),
            "fail_threshold": str(s.fail_threshold),
            "recover_threshold": str(s.recover_threshold),
            "sticky_ttl_s": str(s.sticky_ttl_s),
            "model_absence_ttl_s": str(s.model_absence_ttl_s),
            "model_catalog_ttl_s": str(s.model_catalog_ttl_s),
            "model_catalog_refresh_s": str(s.model_catalog_refresh_s),
            "model_catalog_missing_ttl_s": str(s.model_catalog_missing_ttl_s),
            "model_catalog_enabled": "1" if s.model_catalog_enabled else "0",
            "model_name_compat": "1" if s.model_name_compat else "0",
            "retry_after_commit": "1" if s.retry_after_commit else "0",
            "forced_upstream_id": s.forced_upstream_id,
            "excluded_upstream_ids": json.dumps(s.excluded_upstream_ids),
            "forced_upstream_by_protocol": json.dumps(s.forced_upstream_by_protocol),
            "excluded_upstreams_by_protocol": json.dumps(s.excluded_upstreams_by_protocol),
        }
        with self._lock:
            self._conn.executemany(
                "INSERT INTO settings(key, value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                list(data.items()),
            )
            self._conn.executemany(
                "INSERT INTO rules(rule_group, rule_key, enabled) VALUES(?,?,?) "
                "ON CONFLICT(rule_group, rule_key) DO UPDATE SET enabled=excluded.enabled",
                [("switch", r.value, "1" if v else "0") for r, v in s.rules.items()],
            )
            self._conn.commit()

    # ---------- upstreams ----------

    def list_upstreams(self) -> list[Upstream]:
        rows = self._conn.execute(
            "SELECT * FROM upstreams ORDER BY created_at"
        ).fetchall()
        out = []
        for r in rows:
            out.append(
                Upstream(
                    id=r["id"],
                    name=r["name"],
                    provider=r["provider"],
                    base_url=r["base_url"],
                    api_key=crypto.decrypt(r["api_key_enc"]),
                    protocol=r["protocol"],
                    enabled=bool(r["enabled"]),
                    weight=r["weight"],
                    model=r["model"] if "model" in r.keys() else "",
                )
            )
        return out

    def add_upstream(self, u: Upstream) -> Upstream:
        if not u.id:
            u.id = uuid.uuid4().hex[:12]
        with self._lock:
            self._conn.execute(
                "INSERT INTO upstreams(id,name,provider,base_url,api_key_enc,protocol,"
                "enabled,weight,model,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    u.id,
                    u.name,
                    u.provider,
                    u.base_url,
                    crypto.encrypt(u.api_key),
                    u.protocol,
                    1 if u.enabled else 0,
                    u.weight,
                    u.model or "",
                    time.time(),
                ),
            )
            self._conn.commit()
        return u

    def update_upstream(self, u: Upstream) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE upstreams SET name=?,provider=?,base_url=?,api_key_enc=?,"
                "protocol=?,enabled=?,weight=?,model=? WHERE id=?",
                (
                    u.name,
                    u.provider,
                    u.base_url,
                    crypto.encrypt(u.api_key),
                    u.protocol,
                    1 if u.enabled else 0,
                    u.weight,
                    u.model or "",
                    u.id,
                ),
            )
            self._conn.commit()

    def delete_upstream(self, upstream_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM upstreams WHERE id=?", (upstream_id,))
            self._conn.execute("DELETE FROM session_routes WHERE upstream_id=?", (upstream_id,))
            self._conn.execute("DELETE FROM response_routes WHERE upstream_id=?", (upstream_id,))
            self._conn.commit()

    # ---------- client keys ----------

    def _row_to_client_key(self, r) -> ClientKey:
        key = r["key_prefix"]
        if r["key_enc"]:
            try:
                key = crypto.decrypt(r["key_enc"])
            except Exception:
                key = r["key_prefix"]
        allowed = PROTOCOLS[:]
        raw_allowed = r["allowed_protocols"] if "allowed_protocols" in r.keys() else ""
        if raw_allowed:
            try:
                parsed = json.loads(raw_allowed)
                cleaned = self._clean_protocols(parsed)
                if cleaned:
                    allowed = cleaned
            except (ValueError, TypeError):
                pass
        return ClientKey(
            id=r["id"],
            label=r["label"],
            key=key,
            enabled=bool(r["enabled"]),
            allowed_protocols=allowed,
        )

    def list_client_keys(self) -> list[ClientKey]:
        rows = self._conn.execute(
            "SELECT * FROM client_keys ORDER BY created_at"
        ).fetchall()
        return [self._row_to_client_key(r) for r in rows]

    def get_client_key(self, key_id: str) -> ClientKey | None:
        row = self._conn.execute(
            "SELECT * FROM client_keys WHERE id=?", (key_id,)
        ).fetchone()
        return self._row_to_client_key(row) if row else None

    def client_key_by_hash(self, key_hash: str) -> ClientKey | None:
        """按 key 的 sha256 查启用中的下游 key（含允许协议）。"""
        row = self._conn.execute(
            "SELECT * FROM client_keys WHERE key_hash=? AND enabled=1", (key_hash,)
        ).fetchone()
        return self._row_to_client_key(row) if row else None

    def add_client_key(
        self, label: str, key: str, allowed_protocols: list[str] | None = None
    ) -> ClientKey:
        import hashlib

        h = hashlib.sha256(key.encode("utf-8")).hexdigest()
        allowed = self._clean_protocols(allowed_protocols) if allowed_protocols is not None else PROTOCOLS[:]
        if not allowed:
            allowed = PROTOCOLS[:]
        ck = ClientKey(
            id=uuid.uuid4().hex[:12], label=label, key=key, allowed_protocols=allowed
        )
        with self._lock:
            self._conn.execute(
                "INSERT INTO client_keys(id,label,key_hash,key_prefix,key_enc,enabled,"
                "allowed_protocols,created_at) VALUES(?,?,?,?,?,1,?,?)",
                (
                    ck.id,
                    label,
                    h,
                    key[:12],
                    crypto.encrypt(key),
                    json.dumps(allowed),
                    time.time(),
                ),
            )
            self._conn.commit()
        return ck

    def delete_client_key(self, key_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM client_keys WHERE id=?", (key_id,))
            self._conn.commit()

    def update_client_key_label(self, key_id: str, label: str) -> None:
        with self._lock:
            self._conn.execute("UPDATE client_keys SET label=? WHERE id=?", (label, key_id))
            self._conn.commit()

    def update_client_key_protocols(self, key_id: str, protocols: list[str]) -> None:
        allowed = self._clean_protocols(protocols)
        if not allowed:
            allowed = PROTOCOLS[:]
        with self._lock:
            self._conn.execute(
                "UPDATE client_keys SET allowed_protocols=? WHERE id=?",
                (json.dumps(allowed), key_id),
            )
            self._conn.commit()

    def client_key_hashes(self) -> set[str]:
        import hashlib

        return {
            r["key_hash"]
            for r in self._conn.execute("SELECT key_hash FROM client_keys WHERE enabled=1")
        }

    def client_key_id_by_hash(self, key_hash: str) -> str | None:
        """按 key 的 sha256 找到 key id（会话键的第三段材料）。"""
        row = self._conn.execute(
            "SELECT id FROM client_keys WHERE key_hash=?", (key_hash,)
        ).fetchone()
        return row["id"] if row else None

    # ---------- routes ----------

    def get_session_route(self, session_key: str) -> str | None:
        row = self._conn.execute(
            "SELECT upstream_id FROM session_routes WHERE session_key=?", (session_key,)
        ).fetchone()
        return row["upstream_id"] if row else None

    def set_session_route(self, session_key: str, upstream_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO session_routes(session_key,upstream_id,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(session_key) DO UPDATE SET "
                "upstream_id=excluded.upstream_id, updated_at=excluded.updated_at",
                (session_key, upstream_id, time.time()),
            )
            self._conn.commit()

    def drop_session_route(self, session_key: str) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM session_routes WHERE session_key=?", (session_key,)
            )
            self._conn.commit()

    def set_response_route(self, response_id: str, upstream_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO response_routes(response_id,upstream_id,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(response_id) DO UPDATE SET "
                "upstream_id=excluded.upstream_id, updated_at=excluded.updated_at",
                (response_id, upstream_id, time.time()),
            )
            self._conn.commit()

    def get_response_route(self, response_id: str) -> str | None:
        row = self._conn.execute(
            "SELECT upstream_id FROM response_routes WHERE response_id=?", (response_id,)
        ).fetchone()
        return row["upstream_id"] if row else None

    def migrate_routes(self, alive_ids: set[str]) -> None:
        """上游集合变化后清理失效绑定（CAS 语义：只删不写）。"""
        with self._lock:
            for table in ("session_routes", "response_routes"):
                for row in self._conn.execute(
                    f"SELECT rowid, upstream_id FROM {table}"
                ).fetchall():
                    if row["upstream_id"] not in alive_ids:
                        self._conn.execute(
                            f"DELETE FROM {table} WHERE rowid=?", (row["rowid"],)
                        )
            self._conn.commit()

    # ---------- events ----------

    def add_event(
        self, level: str, kind: str, message: str, detail: str = "", protocol: str = ""
    ) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO events(ts,level,kind,message,detail,protocol) VALUES(?,?,?,?,?,?)",
                (time.time(), level, kind, message, detail, protocol or ""),
            )
            self._conn.commit()

    def list_events(self, limit: int = 500) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in reversed(rows)]

    # ---------- usage ----------

    def add_usage_record(
        self,
        *,
        rid: str,
        upstream_id: str,
        upstream_name: str,
        model: str,
        status: int,
        input_tokens: int | None,
        output_tokens: int | None,
        total_tokens: int | None,
        ttfb_ms: float | None,
    ) -> None:
        """记一条用量。失败请求也记（status 非 0），token 为空。"""
        with self._lock:
            self._conn.execute(
                "INSERT INTO usage_records(ts,rid,upstream_id,upstream_name,model,status,"
                "input_tokens,output_tokens,total_tokens,ttfb_ms) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    time.time(),
                    rid,
                    upstream_id,
                    upstream_name,
                    model,
                    status,
                    input_tokens,
                    output_tokens,
                    total_tokens,
                    ttfb_ms,
                ),
            )
            self._conn.commit()

    def usage_summary(self, days: int = 7) -> dict:
        """按天 + 按上游汇总用量。"""
        since = time.time() - days * 86400
        with self._lock:
            by_day = [
                dict(r)
                for r in self._conn.execute(
                    "SELECT date(ts,'unixepoch','localtime') AS day, "
                    "COUNT(*) AS requests, "
                    "SUM(COALESCE(input_tokens,0)) AS input_tokens, "
                    "SUM(COALESCE(output_tokens,0)) AS output_tokens, "
                    "SUM(COALESCE(total_tokens,0)) AS total_tokens "
                    "FROM usage_records WHERE ts >= ? GROUP BY day ORDER BY day",
                    (since,),
                )
            ]
            by_upstream = [
                dict(r)
                for r in self._conn.execute(
                    "SELECT upstream_name AS name, COUNT(*) AS requests, "
                    "SUM(COALESCE(input_tokens,0)) AS input_tokens, "
                    "SUM(COALESCE(output_tokens,0)) AS output_tokens, "
                    "SUM(COALESCE(total_tokens,0)) AS total_tokens "
                    "FROM usage_records WHERE ts >= ? AND upstream_name != '' "
                    "GROUP BY upstream_name ORDER BY total_tokens DESC",
                    (since,),
                )
            ]
            total = self._conn.execute(
                "SELECT COUNT(*) AS requests, "
                "SUM(COALESCE(input_tokens,0)) AS input_tokens, "
                "SUM(COALESCE(output_tokens,0)) AS output_tokens, "
                "SUM(COALESCE(total_tokens,0)) AS total_tokens "
                "FROM usage_records WHERE ts >= ?",
                (since,),
            ).fetchone()
        return {
            "days": days,
            "total": dict(total) if total else {},
            "by_day": by_day,
            "by_upstream": by_upstream,
        }

    def prune_usage(self, keep_days: int = 90) -> int:
        """清掉太老的用量记录，避免库无限长。"""
        cutoff = time.time() - keep_days * 86400
        with self._lock:
            cur = self._conn.execute("DELETE FROM usage_records WHERE ts < ?", (cutoff,))
            self._conn.commit()
            return cur.rowcount or 0

    # ---------- 上游模型清单 ----------

    def add_upstream_models(self, upstream_id: str, models: list[str]) -> None:
        """记下这条上游支持哪些模型（用户手动拉取时写入）。"""
        now = time.time()
        with self._lock:
            self._conn.executemany(
                "INSERT INTO upstream_models(upstream_id,model,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(upstream_id,model) DO UPDATE SET updated_at=excluded.updated_at",
                [(upstream_id, m, now) for m in models],
            )
            self._conn.commit()

    def known_models(self, upstream_ids: set[str] | list[str] | None = None) -> list[str]:
        """已知模型的并集（上游不支持 /v1/models 时的兜底）。

        多协议下必须限定在所选泳道的上游集合内，绝不返回三路并集。
        """
        if upstream_ids is None:
            rows = self._conn.execute(
                "SELECT DISTINCT model FROM upstream_models ORDER BY model"
            ).fetchall()
            return [r["model"] for r in rows]
        ids = [x for x in upstream_ids if x]
        if not ids:
            return []
        marks = ",".join("?" for _ in ids)
        rows = self._conn.execute(
            f"SELECT DISTINCT model FROM upstream_models WHERE upstream_id IN ({marks}) ORDER BY model",
            ids,
        ).fetchall()
        return [r["model"] for r in rows]

    def models_of(self, upstream_id: str) -> list[str]:
        rows = self._conn.execute(
            "SELECT model FROM upstream_models WHERE upstream_id=? ORDER BY model",
            (upstream_id,),
        ).fetchall()
        return [r["model"] for r in rows]

    def replace_upstream_models(self, upstream_id: str, models: list[str]) -> None:
        """整份替换这条上游的模型清单（拉到的清单是快照，不是增量）。"""
        now = time.time()
        with self._lock:
            self._conn.execute(
                "DELETE FROM upstream_models WHERE upstream_id=?", (upstream_id,)
            )
            self._conn.executemany(
                "INSERT INTO upstream_models(upstream_id,model,updated_at) VALUES(?,?,?)",
                [(upstream_id, m, now) for m in models],
            )
            self._conn.commit()

    # ---------- 模型否定缓存（这条上游没有那个模型） ----------

    def mark_model_absent(self, upstream_id: str, model: str, ttl_s: float) -> None:
        """记下「这条上游没有这个模型」，ttl_s 内不再往它发这个模型。"""
        if not upstream_id or not model:
            return
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO upstream_model_absent(upstream_id,model,absent_until,updated_at)"
                " VALUES(?,?,?,?)"
                " ON CONFLICT(upstream_id,model) DO UPDATE SET"
                " absent_until=excluded.absent_until, updated_at=excluded.updated_at",
                (upstream_id, model, now + max(1.0, ttl_s), now),
            )
            self._conn.commit()

    def clear_model_absent(self, upstream_id: str, model: str = "") -> None:
        """模型又出现了（或清单刷新后有它了）：清掉否定记录。"""
        with self._lock:
            if model:
                self._conn.execute(
                    "DELETE FROM upstream_model_absent WHERE upstream_id=? AND model=?",
                    (upstream_id, model),
                )
            else:
                self._conn.execute(
                    "DELETE FROM upstream_model_absent WHERE upstream_id=?",
                    (upstream_id,),
                )
            self._conn.commit()

    def is_model_absent(self, upstream_id: str, model: str) -> bool:
        """这条上游是否被标记为「没有这个模型」（且没过期）。"""
        if not model:
            return False
        with self._lock:
            row = self._conn.execute(
                "SELECT absent_until FROM upstream_model_absent"
                " WHERE upstream_id=? AND model=?",
                (upstream_id, model),
            ).fetchone()
        return bool(row and row["absent_until"] > time.time())

    def absent_upstreams_for_model(self, model: str) -> set[str]:
        """哪些上游「没有这个模型」。"""
        if not model:
            return set()
        now = time.time()
        with self._lock:
            rows = self._conn.execute(
                "SELECT upstream_id FROM upstream_model_absent"
                " WHERE model=? AND absent_until>?",
                (model, now),
            ).fetchall()
        return {r["upstream_id"] for r in rows}

    def absent_models_of(self, upstream_id: str) -> list[dict]:
        """这条上游被记为「没有」的那些模型（带失效时间）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT model, absent_until FROM upstream_model_absent"
                " WHERE upstream_id=? ORDER BY model",
                (upstream_id,),
            ).fetchall()
        return [
            {"model": r["model"], "absent_until": r["absent_until"], "expired": r["absent_until"] <= time.time()}
            for r in rows
        ]

    # ---------- 模型清单缓存 ----------

    def save_catalog(
        self, upstream_id: str, ok: bool, models: list[str], body: str = ""
    ) -> None:
        """存下这条上游的模型清单快照（含原始 body，供下游原样转发）。"""
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO upstream_catalog(upstream_id,fetched_at,ok,models_count,body)"
                " VALUES(?,?,?,?,?)"
                " ON CONFLICT(upstream_id) DO UPDATE SET"
                " fetched_at=excluded.fetched_at, ok=excluded.ok,"
                " models_count=excluded.models_count, body=excluded.body",
                (upstream_id, now, 1 if ok else 0, len(models), (body or "")[:1024 * 1024]),
            )
            self._conn.commit()

    def get_catalog(self, upstream_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT fetched_at, ok, models_count, body FROM upstream_catalog"
            " WHERE upstream_id=?",
            (upstream_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "fetched_at": row["fetched_at"],
            "ok": bool(row["ok"]),
            "models_count": row["models_count"],
            "body": row["body"],
            "age_s": time.time() - row["fetched_at"],
        }

    def catalog_models(self, upstream_id: str) -> list[str]:
        return self.models_of(upstream_id)

    def export_json(self) -> str:
        return json.dumps(
            {
                "upstreams": [
                    {**u.__dict__, "api_key": "***"} for u in self.list_upstreams()
                ],
                "settings": self.load_settings().__dict__,
            },
            ensure_ascii=False,
            indent=2,
            default=str,
        )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "Storage":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
