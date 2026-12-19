/* 乾坤机枢 · 三协议泳道驾驶舱
 * 结构：HUD 状态条 / 三条协议泳道（左侧上游凭据 → 中央闸室 → 右侧下游 Key）
 *       + 右侧抽屉（详情与全局设置）+ 底部日志窗格
 * 原则：协议色只表示协议归属；健康用线型、明暗、徽标；正常安静，异常只闪一次。
 */
const $ = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));
const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined) n.textContent = text;
  return n;
};
const SVG_NS = "http://www.w3.org/2000/svg";
const svgEl = (tag, cls) => {
  const n = document.createElementNS(SVG_NS, tag);
  if (cls) n.setAttribute("class", cls);
  return n;
};

const PROTOCOLS = ["openai-responses", "openai-chat", "anthropic"];
const PLABEL = { "openai-responses": "responses", "openai-chat": "chat", anthropic: "anthropic" };
const PPATH = { "openai-responses": "/v1/responses", "openai-chat": "/v1/chat/completions", anthropic: "/v1/messages" };
const PCOLOR = { "openai-responses": "#2563eb", "openai-chat": "#0d9488", anthropic: "#7c3aed" };
// 连线按实体分色：同源同秘钥组与下游 Key 各自一色（避开错误态的琥珀/红）
const WIRE_PALETTE = ["#2563eb", "#0d9488", "#7c3aed", "#db2777", "#0891b2", "#16a34a", "#4f46e5", "#c026d3", "#0284c7", "#65a30d"];
const PBRIEF = { "openai-responses": "响应接口", "openai-chat": "对话补全", anthropic: "Claude Messages" };
const GW_BASE = "http://127.0.0.1:10110";
// 接入地址：按协议直接给出完整端点 URL（显示与复制一致）
const PSNIPPET = {
  "openai-responses": `${GW_BASE}/v1/responses`,
  "openai-chat": `${GW_BASE}/v1/chat/completions`,
  anthropic: `${GW_BASE}/v1/messages`,
};

const RULE_LABELS = {
  connect_fail: "连接失败 / DNS 失败",
  upstream_5xx: "上游 5xx",
  upstream_429: "上游 429（限流）",
  upstream_4xx: "上游 4xx（除 429）",
  model_not_found: "上游没有这个模型",
  post_commit_break: "已提交后断流",
};
const RULE_HINTS = {
  connect_fail: "连不上上游或 DNS 解析失败时，判定该通道不可用并切换。",
  upstream_5xx: "上游返回 5xx（服务端错误）时切换。",
  upstream_429: "上游返回 429（限流或额度用尽）时切换，这通常是该换 key 的信号。",
  upstream_4xx: "上游返回 4xx（参数错误等）时切换；同一请求重发通常还是会失败，默认不切。",
  model_not_found: "上游明确表示没有这个模型时，换同泳道的其它通道再试。",
  post_commit_break: "固定行为：请求已交给下游之后，上游断流不再切换（避免重复内容与重复计费）。",
};

const HINTS = {
  listen_host: "网关对下游暴露的监听地址，默认只监听本机。",
  listen_port: "转发端口。10110 是 LLM 转发口，10111 是这个管理页面。",
  max_switches: "一个请求内最多向上游切换几次，防止来回横跳。",
  switch_per_minute: "同一个会话在一分钟内最多切换几次。超过就不再切。",
  residency: "切换后至少在同一上游驻留多少秒，避免刚切就又切。",
  budget: "请求已发出、上游尚未响应时，允许在多少秒内换上游重试。",
  up_name: "这条凭据在各泳道里显示的名称。",
  up_provider: "上游服务商标识（例如 relay.one）；留空自动取 Base URL 域名+端口。",
  up_base: "上游接口根地址。可带版本/厂商特征段（如 /v1beta/openai），同源归组会自动剥掉特征段；实际转发保留原样。",
  up_key: "调用上游的密钥；编辑时留空表示不修改。",
  channels: "勾选该凭据在哪些协议泳道创建协议口；取消勾选会移除对应协议口。各协议口的健康、锁定、统计彼此独立。",
};

const CHANNEL_COLORS = ["#2563eb", "#0d9488", "#7c3aed", "#db2777", "#65a30d", "#d97706", "#0891b2", "#4338ca"];

// 图标与按钮工厂
const ICONS = {
  save: '<path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><path d="M17 21v-8H7v8"/><path d="M7 3v5h8"/>',
  probe: '<circle cx="11" cy="11" r="7"/><path d="M21 21l-4.3-4.3"/>',
  trash: '<path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/>',
  lock: '<rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/>',
  ban: '<circle cx="12" cy="12" r="9"/><path d="M5.6 5.6l12.8 12.8"/>',
  refresh: '<path d="M21 12a9 9 0 1 1-2.6-6.4"/><path d="M21 3v6h-6"/>',
  copy: '<rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/>',
};
const icon = (name) => {
  const s = el("span", "ico");
  s.innerHTML =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" ' +
    'stroke-linecap="round" stroke-linejoin="round" width="14" height="14">' +
    (ICONS[name] || "") +
    "</svg>";
  return s;
};
const mkBtn = (cls, ico, label, title, onclick) => {
  const b = el("button", "btn " + cls);
  if (ico) b.appendChild(icon(ico));
  if (label) b.appendChild(el("span", "bt", label));
  if (title) b.title = title;
  b.onclick = onclick;
  return b;
};

async function api(path, opts) {
  const r = await fetch(path, opts);
  if (!r.ok) throw new Error((await r.text()).slice(0, 300));
  return r.json();
}
const jsonH = () => ({ "Content-Type": "application/json" });

function toast(msg, kind) {
  const t = el("div", "toast" + (kind ? " " + kind : ""), msg);
  document.body.appendChild(t);
  requestAnimationFrame(() => t.classList.add("in"));
  setTimeout(() => {
    t.classList.remove("in");
    setTimeout(() => t.remove(), 300);
  }, 2800);
}

function fmtTs(ts) {
  const d = new Date(ts * 1000);
  const p = (n, w = 2) => String(n).padStart(w, "0");
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}.${p(d.getMilliseconds(), 3)}`;
}

function maskKey(key) {
  if (!key) return "";
  if (key.length <= 8) return "***" + key.slice(-2);
  return key.slice(0, 4) + "***" + key.slice(-4);
}
// 卡片上已点击展开完整 key 的对象（重建卡片后仍保持展开）
const revealUpKeys = new Map();     // upstream id -> full key
const revealClientKeys = new Set(); // client key id

// ---------- 全局状态 ----------

let STATE = { upstreams: [], keys: [], settings: {}, running: false, metrics: null };
let selected = null;      // {kind:"upstream"|"key"|"global", id}
let draft = null;
let lastStateSig = "";
let stateLoading = false;
let eventsLoading = false;
let logSeen = 0;
let lastEventId = 0;
let logFilter = "all";
let recentSwitchTs = [];
let usageCache = null;
let usageFetchedAt = 0;
// 协议 -> {up, key, upTs, keyTs}：最近命中的上游口 / 下游口（带过期时间）
let activeByProto = {};
// 协议 -> {evt:{text,cls,at}, flow:{...}, lastBadge:{text,cls}}：标注状态（重建泳道后可恢复）
let annotState = {};
// 上一次渲染时哪些泳道处于「全池不可用」告警态（用于恢复淡出）
let prevDead = new Set();
// 上游 id -> {n, ts}：5 分钟窗口内的切换次数（用于 L1「切 N」徽标）
let switchCountByUp = {};
let hudKey = "";
let hudLastAt = 0;

let poolMenu = null;      // 模型/主机下拉菜单

// 布局结果（每次渲染/缩放/滚动后重算）
let edgeMap = new Map();  // edgeId -> edge 对象（含 path 元素）
let cardRefs = new Map(); // "up:<uid>" / "down:<proto>:<kid>" -> 元素
let laneRefs = {};        // protocol -> {lane, head, evt, flowEl, lastBadge, chamber, body, slot, meta, curEl}
let hoverHL = null;       // 悬停联动高亮上下文
let hoverRaf = 0;

// ---------- 上游 / 下游 分组辅助 ----------

function upstreamsOf(proto) {
  return (STATE.upstreams || []).filter((u) => u.protocol === proto);
}
function groupKeyOf(u) {
  return u.group_key || ("single:" + u.id);
}
// ---------- 连线分色（同组跨泳道同色，同泳道内不撞色） ----------
let wireColorMap = new Map();
function buildWireColorMap() {
  const map = new Map();
  let next = 0;
  const laneUsed = {};
  const alloc = (proto, key) => {
    const used = laneUsed[proto] || (laneUsed[proto] = new Set());
    if (map.has(key) && !used.has(map.get(key))) {
      used.add(map.get(key));
      return;
    }
    let c = "";
    for (let n = 0; n < WIRE_PALETTE.length; n++) {
      c = WIRE_PALETTE[next++ % WIRE_PALETTE.length];
      if (!used.has(c)) break;
    }
    map.set(key, c);
    used.add(c);
  };
  PROTOCOLS.forEach((proto) => upstreamsOf(proto).forEach((u) => alloc(proto, "g:" + groupKeyOf(u))));
  PROTOCOLS.forEach((proto) => keysOf(proto).forEach((k) => alloc(proto, "k:" + k.id)));
  wireColorMap = map;
}
function upWireColor(u) {
  return wireColorMap.get("g:" + groupKeyOf(u)) || PCOLOR[u.protocol] || "#64748b";
}
function keyWireColor(k, proto) {
  return wireColorMap.get("k:" + k.id) || PCOLOR[proto] || "#64748b";
}
function credentialProtocols(u) {
  const gk = groupKeyOf(u);
  const set = new Set();
  (STATE.upstreams || []).forEach((x) => {
    if (groupKeyOf(x) === gk && x.protocol) set.add(x.protocol);
  });
  if (!set.size) set.add(u.protocol);
  return PROTOCOLS.filter((p) => set.has(p));
}
function credentialRows(u) {
  const gk = groupKeyOf(u);
  return (STATE.upstreams || []).filter((x) => groupKeyOf(x) === gk);
}
function keysOf(proto) {
  return (STATE.keys || []).filter((k) => (k.allowed_protocols || PROTOCOLS).includes(proto));
}
function enabledProtocols() {
  return ((STATE.settings || {}).protocols || []).filter((p) => PROTOCOLS.includes(p));
}
function isEnabled(proto) {
  return enabledProtocols().includes(proto);
}
function laneLocks(proto) {
  const s = STATE.settings || {};
  let forced = (s.forced_upstream_by_protocol || {})[proto] || "";
  if (!forced && s.forced_upstream_id) {
    const u = (STATE.upstreams || []).find((x) => x.id === s.forced_upstream_id);
    if (u && u.protocol === proto) forced = u.id;
  }
  const excluded = ((s.excluded_upstreams_by_protocol || {})[proto] || []).slice();
  (s.excluded_upstream_ids || []).forEach((id) => {
    const u = (STATE.upstreams || []).find((x) => x.id === id);
    if (u && u.protocol === proto && !excluded.includes(id)) excluded.push(id);
  });
  return { forced, excluded };
}
function isLocked(u) {
  return laneLocks(u.protocol).forced === u.id;
}
function isExcluded(u) {
  return laneLocks(u.protocol).excluded.includes(u.id);
}
function missingFields(u) {
  const miss = [];
  if (!u.name || !u.name.trim()) miss.push("名称");
  if (!u.base_url || !u.base_url.trim()) miss.push("Base URL");
  if (u.has_key === false) miss.push("API Key");
  return miss;
}
function upNameOf(id) {
  const u = (STATE.upstreams || []).find((x) => x.id === id);
  return u ? u.name : "";
}
function upMetric(id) {
  return ((STATE.metrics || {}).upstreams || {})[id] || {};
}

// ---------- 当前命中（带过期） ----------

const ACTIVE_UP_TTL = 15000;
const ACTIVE_KEY_TTL = 8000;

function activeUp(proto) {
  const a = activeByProto[proto];
  if (!a || !a.up) return "";
  if (Date.now() - a.upTs > ACTIVE_UP_TTL) return "";
  return a.up;
}
function activeKey(proto) {
  const a = activeByProto[proto];
  if (!a || !a.key) return "";
  if (Date.now() - a.keyTs > ACTIVE_KEY_TTL) return "";
  return a.key;
}
function setActive(proto, up, key) {
  if (!PROTOCOLS.includes(proto)) return;
  const a = activeByProto[proto] || (activeByProto[proto] = { up: "", key: "", upTs: 0, keyTs: 0 });
  if (up !== undefined && up !== null) {
    a.up = up;
    a.upTs = Date.now();
  }
  if (key !== undefined && key !== null) {
    a.key = key;
    a.keyTs = Date.now();
  }
  refreshActiveVisuals();
}

// 实时刷新「当前命中」：卡片呼吸环、连线高亮、泳道头「当前 X」文字
function refreshActiveVisuals() {
  PROTOCOLS.forEach((proto) => {
    const up = activeUp(proto);
    const key = activeKey(proto);
    upstreamsOf(proto).forEach((u) => {
      const card = cardRefs.get("up:" + u.id);
      if (card) card.classList.toggle("cur", !!up && up === u.id && u.enabled);
    });
    keysOf(proto).forEach((k) => {
      const card = cardRefs.get("down:" + proto + ":" + k.id);
      if (card) card.classList.toggle("cur", !!key && key === k.id);
    });
    const ref = laneRefs[proto];
    if (ref && ref.curEl) {
      const nm = up ? upNameOf(up) : "";
      ref.curEl.textContent = nm ? `当前 ${nm}` : "";
      ref.curEl.classList.toggle("off", !nm);
    }
  });
  edgeMap.forEach((e) => {
    const act = e.kind === "up" ? activeUp(e.protocol) === e.owner : activeKey(e.protocol) === e.owner;
    if (e.active !== act) {
      e.active = act;
      if (e.path) e.path.setAttribute("class", wireClass(e));
    }
  });
  // 卡片上的「当前」徽标随刷新同步（仅在已有卡片上切换，避免整卡重建）
  PROTOCOLS.forEach((proto) => {
    const activeId = activeUp(proto);
    upstreamsOf(proto).forEach((u) => {
      const card = cardRefs.get("up:" + u.id);
      if (!card) return;
      const marks = card.querySelector(".card-marks");
      if (!marks) return;
      let b = marks.querySelector(".badge.now");
      const on = activeId === u.id && u.enabled;
      if (on && !b) {
        b = el("span", "badge now", "当前");
        marks.insertBefore(b, marks.firstChild);
      } else if (!on && b) {
        b.remove();
      }
    });
  });
}

// ---------- 状态轮询 ----------

async function loadState() {
  if (document.hidden || stateLoading) return;
  stateLoading = true;
  try {
    const next = await api("/api/state");
    const sig = JSON.stringify(Object.assign({}, next, { metrics: null }));
    const changed = sig !== lastStateSig;
    lastStateSig = sig;
    STATE = next;
    if (changed) {
      renderHud();
      // 模型下拉打开期间不重建泳道（否则每 2 秒轮询变化会把菜单关掉/换掉按钮）；关闭后补渲染
      if (upModelMenu) lanesStale = true;
      else renderLanes();
      if (!isEditing()) {
        buildDraft();
        renderDrawer();
      }
    } else {
      renderHud();
    }
    // 2 秒一次的状态轮询如果发现当前选中的对象被删/被改，同步抽屉（未编辑时）
    if (!isEditing()) {
      const need =
        draft &&
        ((draft.kind === "upstream" &&
          (draft.isNew || !(STATE.upstreams || []).some((x) => x.id === draft.id))) &&
          !draft.isNew) ||
        (draft && draft.kind === "key" && !(STATE.keys || []).some((x) => x.id === draft.id));
      if (need) {
        selected = null;
        draft = null;
        renderLanes();
        renderDrawer();
      }
    }
    if (!usageCache || Date.now() - usageFetchedAt > 15000) {
      usageFetchedAt = Date.now();
      api("/api/usage?days=7")
        .then((u) => {
          usageCache = u;
          if (!selected) renderDrawer();
        })
        .catch(() => {});
    }
  } catch (e) {
    // 瞬时断线由下次轮询恢复
  } finally {
    stateLoading = false;
  }
}

function isEditing() {
  const a = document.activeElement;
  if (a && (a.tagName === "INPUT" || a.tagName === "SELECT")) {
    if (a.closest("#dockBody")) return true;
  }
  return !!(draft && draft.dirty);
}

// ---------- HUD ----------

function renderHud() {
  refreshActiveVisuals();
  const s = STATE.settings || {};
  const m = STATE.metrics || {};
  const gw = m.gateway || {};
  $("#dot").className = "dot" + (STATE.running ? "" : " off");
  $("#addr").textContent = `${s.listen_host || "—"}:${s.listen_port || "—"}`;
  const en = enabledProtocols();
  const chipKey = en.join(",");
  if ($("#protoChips").dataset.sig !== chipKey) {
    $("#protoChips").dataset.sig = chipKey;
    const chips = $("#protoChips");
    chips.innerHTML = "";
    PROTOCOLS.forEach((p) => {
      const c = el("span", "pchip" + (en.includes(p) ? "" : " off"));
      c.style.setProperty("--pc", PCOLOR[p]);
      c.appendChild(el("i"));
      c.textContent = PLABEL[p];
      c.title = `${PLABEL[p]} · ${en.includes(p) ? "已启用" : "未启用"}`;
      chips.appendChild(c);
    });
  }
  const now = Date.now() / 1000;
  recentSwitchTs = recentSwitchTs.filter((t) => now - t <= 300);
  const parts = [
    ["RPS", (gw.rps || 0).toFixed(2)],
    ["P50", `${Math.round(gw.p50_ms || 0)}ms`],
    ["在途", String(gw.inflight || 0)],
    ["切换·5m", String(recentSwitchTs.length)],
    ["协议", `${en.length}/3`],
  ];
  const key = parts.map((p) => p.join(":")).join("|");
  if (key === hudKey) return;
  hudKey = key;
  const stat = $("#hudStats");
  stat.innerHTML = "";
  parts.forEach(([label, val]) => {
    const sp = el("span");
    sp.appendChild(document.createTextNode(label + " "));
    sp.appendChild(el("b", null, val));
    stat.appendChild(sp);
  });
  // 150ms 交叉淡入，不直接跳闪
  stat.classList.remove("swap");
  void stat.offsetWidth;
  stat.classList.add("swap");
}

// ---------- 上游卡片列宽拖动（所有泳道共用） ----------

let upColPref = (() => {
  try {
    const v = Number(localStorage.getItem("ha.upColW"));
    return isFinite(v) && v > 0 ? Math.round(v) : 0;
  } catch (_) {
    return 0;
  }
})();

// ---------- 泳道渲染 ----------

function renderLanes() {
  const wrap = $("#lanes");
  closeUpModelMenu();
  wrap.innerHTML = "";
  laneRefs = {};
  cardRefs.clear();
  buildWireColorMap();
  const scrollTop = wrap.scrollTop;

  const stack = el("div", "lanes-stack");
  // 共用机壳：一个进程、一个端口，内部三个彼此隔断的闸室
  const chassis = el("div", "chassis");
  chassis.id = "chassis";
  const chLabel = el("div", "chassis-label");
  chLabel.appendChild(el("b", null, "HA Gateway"));
  chLabel.appendChild(el("span", null, "单进程 · 单端口"));
  chassis.appendChild(chLabel);
  const newDead = new Set();

  PROTOCOLS.forEach((proto) => {
    const enabled = isEnabled(proto);
    const ups = upstreamsOf(proto);
    const keys = keysOf(proto);
    const usable = ups.filter((u) => u.enabled && u.health !== "down");
    const healthy = ups.filter((u) => u.enabled && u.health !== "down").length;
    const locks = laneLocks(proto);
    const dead = enabled && !usable.length;
    if (dead) newDead.add(proto);
    const recovered = prevDead.has(proto) && !dead && enabled;

    const lane = el("section", "lane" + (enabled ? "" : " off") + (dead ? " alert" : ""));
    lane.dataset.proto = proto;

    // 头部：左中右三列，中列与闸室列同宽留空（机壳竖框穿过这里，不遮挡头部内容）
    const head = el("div", "lane-head");
    const headMain = el("div", "lane-head-main");
    headMain.appendChild(el("span", "lane-name", PLABEL[proto]));
    headMain.appendChild(el("span", "lane-path", "POST " + PPATH[proto]));

    // 模式条（锁定 + 排除合成展示，信息不丢）
    const mode = el("div", "mode-bar");
    const autoBtn = el("button", "mode-pill auto" + (!locks.forced && !locks.excluded.length ? " on" : ""), "自动");
    autoBtn.type = "button";
    autoBtn.title = "本泳道纯自动路由：健康优先 + 会话粘性 + 同池故障转移。点击清空本泳道锁定与排除。";
    autoBtn.onclick = (ev) => {
      ev.stopPropagation();
      setLaneAuto(proto);
    };
    mode.appendChild(autoBtn);
    const forcedName = locks.forced ? upNameOf(locks.forced) || locks.forced : "";
    if (locks.forced && locks.excluded.length) {
      const p = el("button", "mode-pill locked", `锁定 ${forcedName} · 另排除 ${locks.excluded.length}`);
      p.type = "button";
      p.title = "本泳道优先走锁定通道，并排除了其它通道；点击解除锁定（排除保留）。";
      p.onclick = (ev) => {
        ev.stopPropagation();
        setForced("", proto);
      };
      mode.appendChild(p);
    } else if (locks.forced) {
      const p = el("button", "mode-pill locked", "锁定 · " + forcedName);
      p.type = "button";
      p.title = "已锁定该通道；不可用时仍回退到本泳道其它通道。点击恢复自动。";
      p.onclick = (ev) => {
        ev.stopPropagation();
        setForced("", proto);
      };
      mode.appendChild(p);
    } else if (locks.excluded.length) {
      const p = el("button", "mode-pill excluded", "排除 " + locks.excluded.length);
      p.type = "button";
      p.title = "被排除的通道不参与本泳道新请求的自动路由（仍探测健康）。点击清空排除。";
      p.onclick = (ev) => {
        ev.stopPropagation();
        setExcluded([], proto);
      };
      mode.appendChild(p);
    }
    headMain.appendChild(mode);

    // 右侧元信息（机壳右侧）：配置片段 + 当前/Key/最近事件
    const meta = el("span", "lane-meta");
    const snippet = el("button", "lane-snippet", PSNIPPET[proto]);
    snippet.type = "button";
    snippet.title = `接入地址（点击复制）：${PPATH[proto]} · ${PSNIPPET[proto]}`;
    snippet.onclick = (ev) => {
      ev.stopPropagation();
      copyPlain(PSNIPPET[proto], `[${PLABEL[proto]}] 已复制接入地址：${PSNIPPET[proto]}`);
    };
    meta.appendChild(snippet);
    const stats = el("span", "lane-stats");
    const curEl = el("span", "lane-cur");
    const aName = activeUp(proto) ? upNameOf(activeUp(proto)) : "";
    curEl.textContent = aName ? `当前 ${aName}` : "";
    if (!aName) curEl.classList.add("off");
    stats.appendChild(curEl);
    stats.appendChild(el("span", null, `Key ${keys.length}`));
    const lastBadge = el("span", "l1-last");
    lastBadge.title = "最近一次事件标注收成后的 L1 徽标";
    stats.appendChild(lastBadge);
    meta.appendChild(stats);
    head.appendChild(headMain);
    head.appendChild(meta);
    lane.appendChild(head);

    // ---- 池子与闸室占位 ----
    const body = el("div", "lane-body" + (dead ? " dead" : ""));

    const poolUp = el("div", "pool pool-up");
    ups.forEach((u) => {
      const card = buildUpCard(u, proto);
      cardRefs.set("up:" + u.id, card);
      poolUp.appendChild(card);
    });
    const addUp = el("div", "card add up");
    const au = el("div", "plus", "＋");
    addUp.appendChild(au);
    addUp.appendChild(el("div", "add-t", "添加上游供应商"));
    addUp.title = "新增上游凭据（可勾选对接多个协议通道）";
    addUp.onclick = (ev) => {
      ev.stopPropagation();
      newUpstream(proto);
    };
    poolUp.appendChild(addUp);
    body.appendChild(poolUp);

    // 中央列只做占位；真实闸室由共用机壳覆盖在此槽位上
    const slot = el("div", "chamber-slot");
    slot.dataset.proto = proto;
    body.appendChild(slot);

    const poolDown = el("div", "pool pool-down");
    keys.forEach((k) => {
      const card = buildKeyCard(k, proto);
      cardRefs.set("down:" + proto + ":" + k.id, card);
      poolDown.appendChild(card);
    });
    const addKey = el("div", "card add down");
    addKey.appendChild(el("div", "plus", "＋"));
    addKey.appendChild(el("div", "add-t", "下游API-KEY"));
    addKey.title = "新增下游 Key（默认允许全部三路，可勾选）";
    addKey.onclick = (ev) => {
      ev.stopPropagation();
      newKey(proto);
    };
    poolDown.appendChild(addKey);
    body.appendChild(poolDown);

    lane.appendChild(body);

    // L2 事件标注 + 流动标注：固定在闸室旁的槽位（每条泳道各一组，互不重叠）
    const slots = el("div", "lane-slots");
    const evt = el("span", "lane-evt");
    const flowEl = el("span", "lane-evt flow");
    slots.appendChild(evt);
    slots.appendChild(flowEl);
    lane.appendChild(slots);

    stack.appendChild(lane);

    // 闸室（放在共用机壳里，位置由 layoutChassis 对齐槽位）
    const chamber = el("div", "chamber" + (enabled ? "" : " off") + (dead ? " alert" : ""));
    chamber.style.setProperty("--pc", PCOLOR[proto]);
    chamber.dataset.proto = proto;
    // 协议启用开关：放进对应闸室块顶部
    const chSwitch = el("div", "chamber-switch");
    const sw = el("button", "switch" + (enabled ? " on" : ""));
    sw.type = "button";
    sw.title = enabled ? "停用该协议泳道（立即生效，无需重启）" : "启用该协议泳道（立即生效，无需重启）";
    sw.appendChild(el("span", "track"));
    sw.appendChild(el("span", null, enabled ? "已启用" : "未启用"));
    sw.onclick = (ev) => {
      ev.stopPropagation();
      toggleLane(proto);
    };
    chSwitch.appendChild(sw);
    chamber.appendChild(chSwitch);
    chamber.appendChild(el("div", "chamber-name", `闸室 · ${PLABEL[proto]}`));
    // 健康计数与上游数合并：健康 x/上游 y
    const sub = el("div", "chamber-sub", `健康${healthy}/上游${ups.length}`);
    sub.title = `本泳道健康且已启用的通道数 ${healthy} / 上游通道总数 ${ups.length}`;
    chamber.appendChild(sub);
    if (dead) {
      chamber.appendChild(el("div", "chamber-badge alert", "无可用上游 · 502"));
    } else if (!enabled) {
      chamber.appendChild(el("div", "chamber-badge off", "未启用 · 404"));
    } else if (locks.forced) {
      chamber.appendChild(el("div", "chamber-badge", "已锁定"));
    } else if (locks.excluded.length) {
      chamber.appendChild(el("div", "chamber-badge", "排除 " + locks.excluded.length));
    }
    if (recovered) {
      chamber.classList.add("recovered");
      const rb = el("div", "chamber-badge recovered", "已恢复");
      chamber.appendChild(rb);
      setTimeout(() => {
        chamber.classList.remove("recovered");
        rb.remove();
      }, 1200);
    }
    chamber.onclick = (ev) => {
      ev.stopPropagation();
      selectObject("global", "global");
    };
    chassis.appendChild(chamber);

    laneRefs[proto] = { lane, head, evt, flowEl, lastBadge, chamber, body, slot, meta, curEl };
    paintEvt(proto);
    paintFlow(proto);
    paintBadge(proto);
  });

  if (upColPref > 0) stack.style.setProperty("--up-w", upColPref + "px");

  wrap.appendChild(stack);
  wrap.appendChild(chassis);
  prevDead = newDead;

  const any = (STATE.upstreams || []).length;
  $("#emptyHint").classList.toggle("hidden", any > 0);
  wrap.scrollTop = scrollTop;

  // 布局连线（等 DOM 完成后）
  requestAnimationFrame(() => layoutWires());
}

// ---------- 模型下拉菜单（自绘：选中项可完整显示并自动换行） ----------

let upModelMenu = null;
let lanesStale = false;
function flushStaleLanes() {
  if (!lanesStale || upModelMenu) return;
  lanesStale = false;
  renderLanes();
}
function closeUpModelMenu() {
  if (!upModelMenu) return;
  const m = upModelMenu;
  upModelMenu = null;
  if (m._cleanup) m._cleanup();
  m.remove();
  if (lanesStale) requestAnimationFrame(flushStaleLanes);
}
function openUpModelMenu(anchor, items, current, onPick) {
  closeUpModelMenu();
  const menu = el("div", "picker-menu up-model-menu");
  menu.setAttribute("role", "listbox");
  items.forEach((mid) => {
    const it = el("button", "picker-item" + (mid === current ? " on" : ""), mid);
    it.type = "button";
    it.title = mid;
    it.setAttribute("role", "option");
    if (mid === current) it.setAttribute("aria-selected", "true");
    it.onclick = (ev) => {
      ev.stopPropagation();
      closeUpModelMenu();
      onPick(mid);
    };
    menu.appendChild(it);
  });
  document.body.appendChild(menu);
  const place = () => {
    if (!anchor.isConnected) {
      closeUpModelMenu();
      return;
    }
    const r = anchor.getBoundingClientRect();
    const mw = Math.min(Math.max(r.width, 220), Math.min(380, window.innerWidth - 16));
    menu.style.width = mw + "px";
    menu.style.left = Math.max(8, Math.min(r.left, window.innerWidth - mw - 8)) + "px";
    const mh = menu.offsetHeight;
    const below = window.innerHeight - r.bottom - 8;
    if (mh > below && r.top - 8 > below) {
      menu.style.top = Math.max(8, r.top - mh - 3) + "px";
    } else {
      menu.style.top = r.bottom + 3 + "px";
    }
  };
  place();
  const onDoc = (ev) => {
    if (menu.contains(ev.target) || anchor.contains(ev.target)) return;
    closeUpModelMenu();
  };
  const onKey = (ev) => {
    if (ev.key === "Escape") closeUpModelMenu();
  };
  // 仅跟随锚点重定位，不因无关滚动（日志自动滚动、泳道/菜单自身滚动）关闭菜单
  let placeRaf = 0;
  const onScroll = (ev) => {
    const t = ev && ev.target;
    if (t && (t === menu || (t.nodeType === 1 && menu.contains(t)))) return;
    if (placeRaf) return;
    placeRaf = requestAnimationFrame(() => {
      placeRaf = 0;
      place();
    });
  };
  const onResize = () => closeUpModelMenu();
  // 菜单内容不超高时，滚轮在菜单上不带动页面滚动；超高时用 overscroll-behavior 防止滚到底链式滚动页面
  const onWheel = (ev) => {
    ev.stopPropagation();
    if (menu.scrollHeight <= menu.clientHeight + 1) ev.preventDefault();
  };
  document.addEventListener("pointerdown", onDoc, true);
  document.addEventListener("keydown", onKey, true);
  window.addEventListener("scroll", onScroll, true);
  window.addEventListener("resize", onResize);
  menu.addEventListener("wheel", onWheel, { passive: false });
  menu._cleanup = () => {
    if (placeRaf) cancelAnimationFrame(placeRaf);
    document.removeEventListener("pointerdown", onDoc, true);
    document.removeEventListener("keydown", onKey, true);
    window.removeEventListener("scroll", onScroll, true);
    window.removeEventListener("resize", onResize);
    menu.removeEventListener("wheel", onWheel);
  };
  upModelMenu = menu;
}

function copyPlain(text, okMsg) {
  const fallback = () => {
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.left = "-9999px";
      ta.style.top = "0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      if (ok) toast(okMsg);
      else toast("复制失败，请手动选择复制", "warn");
    } catch (_) {
      toast("复制失败，请手动选择复制", "warn");
    }
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(() => toast(okMsg), fallback);
  } else {
    fallback();
  }
}

function buildUpCard(u, proto) {
  const card = el("div", "card up");
  card.dataset.id = u.id;
  card.style.setProperty("--pc", PCOLOR[proto]);
  card.style.setProperty("--wc", upWireColor(u));
  const forced = isLocked(u);
  const excluded = isExcluded(u);
  const active = activeUp(proto) === u.id;
  const m = upMetric(u.id);
  const draining = (excluded || !u.enabled) && (m.inflight || 0) + (m.streaming || 0) > 0;
  const cool = Number(u.cooldown_s || 0);
  const sw = switchCountByUp[u.id];
  const swN = sw && Date.now() - sw.ts < 300000 ? sw.n : 0;
  card.classList.toggle("locked", forced);
  card.classList.toggle("excluded", excluded && !forced);
  card.classList.toggle("draining", draining);
  card.classList.toggle("cur", active && u.enabled);
  card.classList.toggle("bad", u.health === "down" || u.health === "degraded");
  if (selected && selected.kind === "upstream" && selected.id === u.id) card.classList.add("sel");
  if (forced && !active) card.classList.add("dim");

  const top = el("div", "card-top");
  const hdot = el("span", "health-dot" + (u.health === "down" ? " down" : u.health === "degraded" ? " deg" : ""));
  hdot.title = { healthy: "健康", degraded: "降级：最近有失败但仍可用", down: "不可用：已退出自动路由候选" }[u.health] || "健康";
  top.appendChild(hdot);
  const name = el("div", "card-name", u.name);
  name.title = `${u.name} · ${u.provider || "—"} · ${u.base_url || ""}`;
  top.appendChild(name);

  // 第一排：通道名右侧的模型下拉（自绘：完整显示选中模型，宽度受限时自动换行）
  const modelList = Array.from(new Set([u.model, ...(u.models || [])].filter(Boolean)));
  const modelBtn = el("button", "up-model");
  modelBtn.type = "button";
  modelBtn.setAttribute("aria-label", "模型");
  modelBtn.setAttribute("aria-haspopup", "listbox");
  const modelText = el("span", "up-model-text");
  const modelCaret = el("span", "up-model-caret", "▾");
  modelBtn.appendChild(modelText);
  modelBtn.appendChild(modelCaret);
  if (!modelList.length) {
    modelBtn.disabled = true;
    modelText.textContent = "先拉取模型";
    modelCaret.style.visibility = "hidden";
    modelBtn.title = "暂无模型清单，先点下方「拉取模型」";
  } else {
    modelText.textContent = u.model || "选模型…";
    modelBtn.title = `模型：${u.model || "未选"}（点开选择，共 ${modelList.length} 个）`;
  }
  modelBtn.onclick = (ev) => {
    ev.stopPropagation();
    if (modelBtn.disabled) return;
    openUpModelMenu(modelBtn, modelList, u.model || "", async (val) => {
      if (!val || val === (u.model || "")) return;
      try {
        await api(`/api/upstreams/${encodeURIComponent(u.id)}`, {
          method: "PUT",
          body: JSON.stringify({ model: val }),
        });
        toast(`已切换模型：${val}`);
        await loadState();
      } catch (e) {
        toast("切换模型失败：" + (e.message || e), "warn");
      }
    });
  };
  top.appendChild(modelBtn);

  const marks = el("div", "card-marks");
  if (active && u.enabled) marks.appendChild(el("span", "badge now", "当前"));
  if (u.health === "down") marks.appendChild(el("span", "badge down", "断"));
  else if (u.health === "degraded") marks.appendChild(el("span", "badge deg", "降"));
  if (cool > 0 && u.enabled) {
    const b = el("span", "badge cool", `冷却 ${Math.ceil(cool)}s`);
    b.title = "失败后处于最小驻留冷却期，暂时不参与候选排序";
    marks.appendChild(b);
  }
  if (forced) marks.appendChild(el("span", "badge lock", "锁"));
  if (excluded && !forced) marks.appendChild(el("span", "badge ex", "排"));
  if (draining) {
    const b = el("span", "badge drain", "排空");
    b.title = "已退出新请求候选，尚有在途流量跑完";
    marks.appendChild(b);
  }
  if (swN > 0) {
    const b = el("span", "badge sw", `切 ${swN}`);
    b.title = `最近 5 分钟该通道作为失败源触发切换 ${swN} 次`;
    marks.appendChild(b);
  }
  const missing = missingFields(u);
  if (missing.length) {
    const b = el("span", "badge warn", "!");
    b.title = "信息未填完：" + missing.join("、");
    marks.appendChild(b);
  }
  top.appendChild(marks);
  card.appendChild(top);

  // 第三排：IP / KEY 两列表格；KEY 默认掩码，「显示」后出现「复制」按钮
  const kv = el("div", "card-sub up-kv");
  kv.appendChild(el("span", "cs-host", u.provider || "—"));
  const keyCell = el("span", "cs-key-cell");
  const keySpan = el("span", "cs-key");
  const keyActs = el("span", "key-acts");
  keyCell.appendChild(keySpan);
  keyCell.appendChild(keyActs);
  if (u.has_key) {
    let revealed = revealUpKeys.has(u.id);
    const showBtn = el("button", "mini key-act", "");
    showBtn.type = "button";
    showBtn.title = "显示 / 隐藏完整 key";
    const copyBtn = el("button", "mini key-act copy", "复制");
    copyBtn.type = "button";
    copyBtn.title = "复制完整 key";
    keyActs.appendChild(showBtn);
    keyActs.appendChild(copyBtn);
    const paintKey = () => {
      if (revealed) {
        keySpan.textContent = revealUpKeys.get(u.id) || u.key_mask || ("***" + u.key_tail);
        keySpan.classList.add("revealed");
        showBtn.textContent = "隐藏";
        copyBtn.hidden = false;
      } else {
        keySpan.textContent = u.key_mask || ("***" + u.key_tail);
        keySpan.classList.remove("revealed");
        showBtn.textContent = "显示";
        copyBtn.hidden = true;
      }
    };
    showBtn.onclick = async (ev) => {
      ev.stopPropagation();
      if (revealed) {
        revealed = false;
        revealUpKeys.delete(u.id);
        paintKey();
        requestAnimationFrame(() => layoutWires());
        return;
      }
      try {
        const res = await api(`/api/upstreams/${encodeURIComponent(u.id)}/key`);
        const full = res.key || "";
        if (!full) {
          toast("该凭据未填写 key", "warn");
          return;
        }
        revealUpKeys.set(u.id, full);
        revealed = true;
        paintKey();
        requestAnimationFrame(() => layoutWires());
      } catch (e) {
        toast("读取完整 key 失败：" + (e.message || e), "warn");
      }
    };
    copyBtn.onclick = (ev) => {
      ev.stopPropagation();
      const full = revealUpKeys.get(u.id) || "";
      if (full) copyPlain(full, "已复制完整 key");
    };
    paintKey();
  } else {
    keySpan.textContent = "未填 Key";
  }
  kv.appendChild(keyCell);

  // 第二排：快捷操作按钮（常显）：编辑 / 锁定 / 排除 / 拉取模型 / 测试
  const acts = el("div", "card-acts");
  const act = (label, title, fn, on) => {
    const b = el("button", "mini act" + (on ? " on" : ""), label);
    b.type = "button";
    b.title = title;
    b.onclick = (ev) => {
      ev.stopPropagation();
      fn();
    };
    return b;
  };
  acts.appendChild(act("编辑", "打开抽屉编辑这条凭据", () => selectObject("upstream", u.id)));
  acts.appendChild(
    act(forced ? "解锁" : "锁定", forced ? "取消本泳道锁定，恢复自动路由" : "本泳道优先走这条通道", () => setForced(forced ? "" : u.id, proto), forced)
  );
  acts.appendChild(
    act(excluded ? "取排" : "排除", excluded ? "取消排除，放回自动候选池" : "本泳道自动路由排除这条通道（仍探测健康）", async () => {
      const cur = laneLocks(proto).excluded.slice();
      const next = excluded ? cur.filter((x) => x !== u.id) : cur.concat([u.id]);
      await setExcluded(next, proto);
    }, excluded)
  );
  acts.appendChild(act("拉取模型", "向上游拉取 /v1/models（只读）", () => fetchModels(u.id)));
  acts.appendChild(act("测试", "用当前模型发一次最小请求（可能计费）", () => probeUpstream(u.id, u.model)));
  card.appendChild(acts);
  card.appendChild(kv);
  if (!u.enabled) card.appendChild(el("div", "card-sub up-off", "已停用 · 不参与路由"));
  const port = el("span", "port");
  port.title = `${PLABEL[proto]} 协议口`;
  card.appendChild(port);

  card.onclick = (ev) => {
    ev.stopPropagation();
    selectObject("upstream", u.id);
  };
  return card;
}

function buildKeyCard(k, proto) {
  const card = el("div", "card down");
  card.dataset.id = k.id;
  card.style.setProperty("--pc", PCOLOR[proto]);
  card.style.setProperty("--wc", keyWireColor(k, proto));
  if (selected && selected.kind === "key" && selected.id === k.id) card.classList.add("sel");
  if (activeKey(proto) === k.id) card.classList.add("cur");
  const top = el("div", "card-top");
  const name = el("div", "card-name", k.label);
  top.appendChild(name);
  top.appendChild(el("div", "card-marks"));
  card.appendChild(top);
  // key 行：默认 首4+***+尾4 掩码；「显示」展开完整 key 并出现「复制」按钮，过长自动换行
  const kline = el("div", "card-sub cs-keyline");
  const keyCell = el("span", "cs-key-cell");
  const kspan = el("span", "cs-key", revealClientKeys.has(k.id) ? k.key : maskKey(k.key));
  if (revealClientKeys.has(k.id)) kspan.classList.add("revealed");
  const kacts = el("span", "key-acts");
  const kshow = el("button", "mini key-act", revealClientKeys.has(k.id) ? "隐藏" : "显示");
  kshow.type = "button";
  kshow.title = "显示 / 隐藏完整 key";
  const kcopy = el("button", "mini key-act copy", "复制");
  kcopy.type = "button";
  kcopy.title = "复制完整 key";
  kcopy.hidden = !revealClientKeys.has(k.id);
  const paintK = () => {
    const on = revealClientKeys.has(k.id);
    kspan.textContent = on ? k.key : maskKey(k.key);
    kspan.classList.toggle("revealed", on);
    kshow.textContent = on ? "隐藏" : "显示";
    kcopy.hidden = !on;
  };
  kshow.onclick = (ev) => {
    ev.stopPropagation();
    if (revealClientKeys.has(k.id)) revealClientKeys.delete(k.id);
    else revealClientKeys.add(k.id);
    paintK();
    requestAnimationFrame(() => layoutWires());
  };
  kcopy.onclick = (ev) => {
    ev.stopPropagation();
    if (k.key) copyPlain(k.key, "已复制完整 key");
  };
  kacts.appendChild(kshow);
  kacts.appendChild(kcopy);
  keyCell.appendChild(kspan);
  keyCell.appendChild(kacts);
  kline.appendChild(keyCell);
  card.appendChild(kline);
  const allowed = k.allowed_protocols || PROTOCOLS;
  card.appendChild(el("div", "card-sub", `允许 ${allowed.length} 通道 · ${PLABEL[proto]} 协议口`));
  const port = el("span", "port");
  port.title = `${PLABEL[proto]} 下游口`;
  card.appendChild(port);
  card.onclick = (ev) => {
    ev.stopPropagation();
    selectObject("key", k.id);
  };
  return card;
}

// ---------- 标注层（L1 徽标 / L2 事件标注 / 流动标注） ----------

function paintEvt(proto) {
  const ref = laneRefs[proto];
  if (!ref || !ref.evt) return;
  const st = annotState[proto] || {};
  if (st.evt) {
    ref.evt.textContent = st.evt.text;
    ref.evt.className = "lane-evt show " + (st.evt.cls || "info");
  } else {
    ref.evt.textContent = "";
    ref.evt.className = "lane-evt";
  }
}
function paintFlow(proto) {
  const ref = laneRefs[proto];
  if (!ref || !ref.flowEl) return;
  const st = annotState[proto] || {};
  if (st.flow) {
    ref.flowEl.textContent = st.flow.text;
    ref.flowEl.className = "lane-evt flow show " + (st.flow.cls || "info");
  } else {
    ref.flowEl.textContent = "";
    ref.flowEl.className = "lane-evt flow";
  }
}
function paintBadge(proto) {
  const ref = laneRefs[proto];
  if (!ref || !ref.lastBadge) return;
  const st = annotState[proto] || {};
  if (st.lastBadge) {
    ref.lastBadge.textContent = st.lastBadge.text;
    ref.lastBadge.className = "l1-last show " + (st.lastBadge.cls || "info");
    ref.lastBadge.title = "最近一次事件：" + (st.lastBadge.full || st.lastBadge.text);
  } else {
    ref.lastBadge.textContent = "";
    ref.lastBadge.className = "l1-last";
  }
}

// 三条泳道的临时标注上下错开约 200ms 入场
const laneShownAt = {};

function shortLabel(text, cls) {
  const t = String(text || "");
  const m = t.match(/\b(4\d\d|5\d\d)\b/);
  if (m) return m[1];
  if (/全池不可用|无可用上游/.test(t)) return "502";
  if (/超时/.test(t)) return "超时";
  if (/取消/.test(t)) return "取消";
  if (/切至/.test(t)) return "切";
  return t.slice(0, 6) || (cls === "bad" ? "!" : "·");
}

// L2 事件标注：160ms 滑入、停留 3s、收成 L1 徽标；同泳道 2Hz 节流
function annotate(proto, text, cls) {
  if (!PROTOCOLS.includes(proto) || !text) return;
  const st = annotState[proto] || (annotState[proto] = {});
  const now = Date.now();
  if (st.evt && now - st.evt.at < 500) {
    clearTimeout(st.evtPending);
    st.evtPending = setTimeout(() => annotate(proto, text, cls), 500 - (now - st.evt.at));
    return;
  }
  st.evt = { text, cls: cls || "info", at: now };
  // 跨泳道错峰 200ms 入场
  const others = Object.keys(laneShownAt).filter((p) => p !== proto);
  const recent = others.length ? Math.max(...others.map((p) => laneShownAt[p] || 0)) : 0;
  const delay = recent && now - recent < 200 ? 200 - (now - recent) : 0;
  laneShownAt[proto] = now + delay;
  const show = () => {
    if (annotState[proto] && annotState[proto].evt === st.evt) paintEvt(proto);
  };
  if (delay) setTimeout(show, delay);
  else show();
  clearTimeout(st.evtTimer);
  st.evtTimer = setTimeout(() => {
    if (!annotState[proto] || annotState[proto].evt !== st.evt) return;
    st.lastBadge = { text: shortLabel(text, cls), cls: cls || "info", full: text };
    st.evt = null;
    paintEvt(proto);
    paintBadge(proto);
  }, 3000);
}

// 流动标注：固定槽位，2Hz 更新，空闲 1.5s 隐藏
function flowNote(proto, text, cls) {
  if (!PROTOCOLS.includes(proto) || !text) return;
  const st = annotState[proto] || (annotState[proto] = {});
  const now = Date.now();
  if (st.flow && now - st.flow.at < 500) {
    clearTimeout(st.flowPending);
    st.flowPending = setTimeout(() => flowNote(proto, text, cls), 500 - (now - st.flow.at));
    return;
  }
  st.flow = { text, cls: cls || "info", at: now };
  paintFlow(proto);
  clearTimeout(st.flowTimer);
  st.flowTimer = setTimeout(() => {
    if (!annotState[proto] || annotState[proto].flow !== st.flow) return;
    st.flow = null;
    paintFlow(proto);
  }, 1500);
}

// ---------- 连线布局与同源联系线 ----------

function relRect(node, base) {
  const r = node.getBoundingClientRect();
  return {
    left: r.left - base.left,
    right: r.right - base.left,
    top: r.top - base.top,
    bottom: r.bottom - base.top,
    width: r.width,
    height: r.height,
    cx: r.left - base.left + r.width / 2,
    cy: r.top - base.top + r.height / 2,
  };
}

// 共用机壳：把三个闸室对齐到各泳道中央槽位，外框包住三室与顶标
function layoutChassis() {
  const wrap = $("#lanes");
  const chassis = $("#chassis");
  if (!wrap || !chassis) return;
  const base = wrap.getBoundingClientRect();
  let left = Infinity, right = -Infinity, top = Infinity, bottom = -Infinity;
  const slots = [];
  PROTOCOLS.forEach((proto) => {
    const refs = laneRefs[proto];
    if (!refs || !refs.slot) return;
    const r = relRect(refs.slot, base);
    if (!r.width && !r.height) return;
    // 闸室高度保持紧凑（不随卡片池行数拉长），在槽位内垂直居中；宽度取满中列（内缩 9px 让出机壳边）
    const chH = Math.max(82, Math.min(r.height, 96));
    const chTop = r.top + Math.max(0, (r.height - chH) / 2);
    slots.push({ proto, r, chH, chTop });
    left = Math.min(left, r.left);
    right = Math.max(right, r.right);
    // 机壳上下撑满三条泳道整体（从第一泳道顶到最后泳道底）
    if (refs.lane) {
      const lr = relRect(refs.lane, base);
      top = Math.min(top, lr.top);
      bottom = Math.max(bottom, lr.bottom);
    } else {
      top = Math.min(top, chTop);
      bottom = Math.max(bottom, chTop + chH);
    }
  });
  if (!slots.length || !isFinite(left) || right - left < 40) return;
  const H = bottom - top;
  chassis.style.left = left + wrap.scrollLeft + "px";
  chassis.style.top = top + wrap.scrollTop + "px";
  chassis.style.width = right - left + "px";
  chassis.style.height = H + "px";
  // 不再用 mask 挖空头部：泳道头中列与机壳同宽留空，机壳完整贯通上下
  chassis.style.webkitMaskImage = "";
  chassis.style.maskImage = "";
  slots.forEach(({ proto, r, chH, chTop }) => {
    const refs = laneRefs[proto];
    const ch = refs && refs.chamber;
    if (!ch) return;
    ch.style.left = r.left - left + 9 + "px";
    ch.style.top = chTop - top + "px";
    ch.style.width = Math.max(96, r.width - 18) + "px";
    ch.style.height = chH + "px";
  });
}

// 连线悬停详情（只悬停显示，不遮卡片与端口）
function wireTip() {
  let tip = $("#wireTip");
  if (!tip) {
    tip = el("div", "wire-tip");
    tip.id = "wireTip";
    $("#stage").appendChild(tip);
  }
  return tip;
}
function moveWireTip(ev) {
  const tip = $("#wireTip");
  if (!tip) return;
  const stage = $("#stage");
  const r = stage.getBoundingClientRect();
  const x = Math.min(r.width - 210, Math.max(6, ev.clientX - r.left + 12));
  const y = Math.min(r.height - 54, Math.max(6, ev.clientY - r.top + 12));
  tip.style.left = x + "px";
  tip.style.top = y + "px";
}
function showWireTip(edge, ev) {
  const tip = wireTip();
  const m = STATE.metrics || {};
  const lines = [];
  if (edge.kind === "up") {
    const u = (STATE.upstreams || []).find((x) => x.id === edge.owner);
    const um = ((m.upstreams || {})[edge.owner]) || {};
    lines.push(`${PLABEL[edge.protocol]} · 上游 ${u ? u.name : edge.owner}`);
    lines.push(`在途 ${um.inflight || 0} · 流式 ${um.streaming || 0} · P95 ${Math.round(um.p95_ms || 0)}ms`);
  } else {
    const k = (STATE.keys || []).find((x) => x.id === edge.owner);
    const cm = (((m.clients_proto || {})[edge.protocol]) || {})[edge.owner] || {};
    lines.push(`${PLABEL[edge.protocol]} · 下游 ${k ? k.label : edge.owner}`);
    lines.push(`等待 ${cm.waiting || 0} · 流式 ${cm.streaming || 0}`);
  }
  lines.push("点击查看详情");
  tip.innerHTML = "";
  lines.forEach((t, i) => tip.appendChild(el("div", i === 0 ? "tip-main" : "tip-sub", t)));
  tip.classList.add("show");
  moveWireTip(ev);
}
function hideWireTip() {
  const tip = $("#wireTip");
  if (tip) tip.classList.remove("show");
}

// 折线（Manhattan）走线路径，拐角做小圆角
function polyPath(pts, rad = 5) {
  if (!pts || pts.length < 2) return "";
  let d = `M ${pts[0][0]} ${pts[0][1]}`;
  for (let i = 1; i < pts.length - 1; i++) {
    const [px, py] = pts[i - 1];
    const [cx, cy] = pts[i];
    const [nx, ny] = pts[i + 1];
    const l1 = Math.hypot(cx - px, cy - py);
    const l2 = Math.hypot(nx - cx, ny - cy);
    if (l1 < 0.5 || l2 < 0.5) { d += ` L ${cx} ${cy}`; continue; }
    const r1 = Math.min(rad, l1 / 2);
    const r2 = Math.min(rad, l2 / 2);
    const ax = cx + ((px - cx) / l1) * r1;
    const ay = cy + ((py - cy) / l1) * r1;
    const bx = cx + ((nx - cx) / l2) * r2;
    const by = cy + ((ny - cy) / l2) * r2;
    d += ` L ${ax} ${ay} Q ${cx} ${cy} ${bx} ${by}`;
  }
  const last = pts[pts.length - 1];
  return d + ` L ${last[0]} ${last[1]}`;
}

// ---- 上游列宽可拖动：--up-w 控制头/身三列网格的左列宽度 ----
function upColBounds() {
  const body = document.querySelector("#lanes .lane-body");
  const pool = document.querySelector("#lanes .lane .pool-up");
  if (!body || !pool) return null;
  const bcs = getComputedStyle(body);
  const pcs = getComputedStyle(pool);
  const br = body.getBoundingClientRect();
  const padL = parseFloat(bcs.paddingLeft) || 0;
  const padR = parseFloat(bcs.paddingRight) || 0;
  const bgap = parseFloat(bcs.columnGap) || 0;
  let chW = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--chamber-w"));
  if (!isFinite(chW) || chW <= 0) chW = 140;
  const rail = parseFloat(pcs.paddingLeft) || 0;
  const ugap = parseFloat(pcs.columnGap) || 0;
  const avail = Math.max(120, br.width - padL - padR);
  const narrow = window.matchMedia("(max-width: 640px)").matches;
  let maxCols = 1;
  document.querySelectorAll("#lanes .pool-up").forEach((p) => {
    const c = Number(p.dataset.cols || 0);
    if (c > maxCols) maxCols = c;
  });
  const minCard = narrow ? 150 : 176;
  const maxCard = narrow ? 300 : 460;
  const minW = rail + (maxCols - 1) * ugap + maxCols * minCard;
  const minRight = Math.min(330, Math.max(180, avail * 0.3));
  let maxW = avail - bgap * 2 - chW - minRight;
  maxW = Math.min(maxW, rail + (maxCols - 1) * ugap + maxCols * maxCard);
  return { minW, maxW: Math.max(minW, maxW) };
}

function syncUpCol() {
  const stack = document.querySelector("#lanes .lanes-stack");
  if (!stack) return;
  if (!upColPref) {
    stack.style.removeProperty("--up-w");
    return;
  }
  const b = upColBounds();
  const w = b ? Math.max(b.minW, Math.min(b.maxW, upColPref)) : upColPref;
  stack.style.setProperty("--up-w", Math.round(w) + "px");
}

// 上游网格按「默认对称列宽」均衡分列（列数只随窗口变化，不随拖动突变；
// 拖动只改 --up-w，列内卡片等宽伸缩，右边缘始终落在拖动线上）
function layoutUpGrids() {
  const rootCS = getComputedStyle(document.documentElement);
  let minCard = parseFloat(rootCS.getPropertyValue("--up-card-min"));
  if (!isFinite(minCard) || minCard <= 0) minCard = 236;
  const body = document.querySelector("#lanes .lane-body");
  let defColW = 0;
  if (body) {
    const bcs = getComputedStyle(body);
    const bw = body.clientWidth - (parseFloat(bcs.paddingLeft) || 0) - (parseFloat(bcs.paddingRight) || 0);
    const bgap = parseFloat(bcs.columnGap) || 0;
    let chW = parseFloat(rootCS.getPropertyValue("--chamber-w"));
    if (!isFinite(chW) || chW <= 0) chW = 140;
    defColW = Math.max(80, (bw - bgap * 2 - chW) / 2);
  }
  document.querySelectorAll("#lanes .pool-up").forEach((pool) => {
    const kids = [...pool.children];
    const n = kids.length;
    if (!n) return;
    const cs = getComputedStyle(pool);
    const padL = parseFloat(cs.paddingLeft) || 0;
    const gap = parseFloat(cs.columnGap) || 0;
    const avail = Math.max(60, defColW - padL);
    if (n === 1 && kids[0].classList.contains("add")) {
      // 空泳道只有一张 ＋凭据：保持小卡形态，不铺满整列
      pool.dataset.cols = "0";
      pool.style.gridTemplateColumns = `minmax(0, ${Math.round(Math.min(250, avail))}px)`;
      return;
    }
    const maxCols = Math.max(1, Math.floor((avail + gap) / (minCard + gap)));
    const rows = Math.ceil(n / maxCols);
    const cols = Math.max(1, Math.min(n, Math.ceil(n / rows)));
    pool.dataset.cols = String(cols);
    pool.style.gridTemplateColumns = `repeat(${cols}, minmax(0, 1fr))`;
  });
}

function layoutUpResizer() {
  const stage = $("#stage");
  if (!stage) return;
  let layer = $("#upHandles");
  if (!layer) {
    layer = el("div", "up-handles");
    layer.id = "upHandles";
    stage.appendChild(layer);
  }
  const b = upColBounds();
  const ok = !!b && b.maxW - b.minW >= 12;
  const sr = stage.getBoundingClientRect();
  PROTOCOLS.forEach((proto) => {
    let h = layer.querySelector(`.up-resizer[data-proto="${proto}"]`);
    if (!h) {
      h = el("div", "up-resizer");
      h.dataset.proto = proto;
      h.title = "左右拖动：调整所有泳道上游卡片的右边缘（双击恢复默认）";
      layer.appendChild(h);
    }
    const refs = laneRefs[proto];
    const body = refs && refs.body;
    const pool = body && body.querySelector(".pool-up");
    if (!ok || !body || !pool) {
      h.classList.remove("show");
      return;
    }
    const br = body.getBoundingClientRect();
    const pr = pool.getBoundingClientRect();
    h.style.left = Math.round(pr.right - sr.left) + "px";
    h.style.top = Math.round(br.top - sr.top) + "px";
    h.style.height = Math.max(0, Math.round(br.height)) + "px";
    h.classList.add("show");
  });
}

// 上游卡片第三排：KEY 起点统一对齐到「所有卡片最宽的 host（网址/IP）+ 4 个字符」
const _kvMeasure = (() => {
  let ctx = null;
  let cachedFont = "";
  return (text, font) => {
    if (!ctx) ctx = document.createElement("canvas").getContext("2d");
    if (font !== cachedFont) {
      ctx.font = font;
      cachedFont = font;
    }
    return ctx.measureText(text || "").width;
  };
})();

function layoutUpKv() {
  const root = document.documentElement;
  const hosts = document.querySelectorAll("#lanes .pool-up .up-kv .cs-host");
  if (!hosts.length) {
    root.style.removeProperty("--up-kv-col");
    return;
  }
  let maxHost = 0;
  let font = "10.5px Consolas, monospace";
  let minAvail = Infinity;
  hosts.forEach((h) => {
    const cs = getComputedStyle(h);
    font = `${cs.fontStyle} ${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
    maxHost = Math.max(maxHost, _kvMeasure(h.textContent || "", font));
    const kv = h.closest(".up-kv");
    if (kv && kv.clientWidth > 0) minAvail = Math.min(minAvail, kv.clientWidth);
  });
  const gap4 = _kvMeasure("0000", font);
  if (!isFinite(minAvail)) minAvail = maxHost + gap4 + 96;
  // 右侧至少给 KEY + 按钮留够空间；卡片过窄时允许最宽 host 换行
  const maxCol = Math.max(gap4 + 24, minAvail - 90);
  const col = Math.max(gap4, Math.min(maxHost + gap4, maxCol));
  root.style.setProperty("--up-kv-col", col.toFixed(2) + "px");
}

// 闸室/机壳横向定位：在「上游节点原点（卡片右缘）」与「下游节点原点（卡片左缘）」之间居中，
// 而不是在整个屏幕正中——左侧上游常为多列卡片，居中于屏幕会让左侧拥挤、右侧空荡。
let chamberShift = 0;
function layoutChamberShift() {
  const stack = document.querySelector("#lanes .lanes-stack");
  if (!stack) return;
  let maxUpRight = -Infinity;
  let minDownLeft = Infinity;
  let minMetaLeft = Infinity;
  let maxMainRight = -Infinity;
  let count = 0;
  let firstBody = null;
  let firstSlot = null;
  let firstLane = null;
  document.querySelectorAll("#lanes .lane").forEach((lane) => {
    const body = lane.querySelector(".lane-body");
    if (body) {
      if (!firstBody) { firstBody = body; firstLane = lane; firstSlot = lane.querySelector(".chamber-slot"); }
      count++;
    }
    lane.querySelectorAll(".pool-up .card").forEach((c) => {
      const r = c.getBoundingClientRect();
      if (r.width > 0) maxUpRight = Math.max(maxUpRight, r.right);
    });
    lane.querySelectorAll(".pool-down .card").forEach((c) => {
      const r = c.getBoundingClientRect();
      if (r.width > 0) minDownLeft = Math.min(minDownLeft, r.left);
    });
    const meta = lane.querySelector(".lane-meta");
    if (meta) {
      const r = meta.getBoundingClientRect();
      if (r.width > 0) minMetaLeft = Math.min(minMetaLeft, r.left);
    }
    const main = lane.querySelector(".lane-head-main");
    if (main) {
      const r = main.getBoundingClientRect();
      if (r.width > 0) maxMainRight = Math.max(maxMainRight, r.right);
    }
  });
  if (!count || !firstBody || !firstSlot || !isFinite(maxUpRight) || !isFinite(minDownLeft)) {
    chamberShift = 0;
    stack.style.setProperty("--chamber-shift", "0px");
    stack.style.removeProperty("--chamber-base");
    return;
  }
  // 未平移时槽位中心的屏幕坐标（offsetLeft 不受 transform 影响；--up-w 非对称时也不偏）
  const br = firstBody.getBoundingClientRect();
  const baseCenter = br.left + firstSlot.offsetLeft + firstSlot.offsetWidth / 2;
  const laneBase = firstLane ? firstLane.getBoundingClientRect() : br;
  stack.style.setProperty("--chamber-base", (baseCenter - laneBase.left - (firstLane ? firstLane.clientLeft : 0)).toFixed(1) + "px");
  const half = (firstSlot.offsetWidth || 140) / 2;
  const rootCS = getComputedStyle(document.documentElement);
  let contact = parseFloat(rootCS.getPropertyValue("--contact-w"));
  if (!isFinite(contact) || contact <= 0) contact = 48;
  const minGap = Math.max(24, contact);
  // 目标：机壳左右到两侧卡片原点的净距相等
  let shift = (maxUpRight + minDownLeft) / 2 - baseCenter;
  // 约束：不压住两侧卡片（保留接触走线区）、不压住头部左右内容
  let lower = maxUpRight + minGap + half - baseCenter;
  let upper = minDownLeft - minGap - half - baseCenter;
  if (isFinite(maxMainRight)) lower = Math.max(lower, maxMainRight + 8 + half - baseCenter);
  if (isFinite(minMetaLeft)) upper = Math.min(upper, minMetaLeft - 8 - half - baseCenter);
  if (lower <= upper) {
    shift = Math.max(lower, Math.min(upper, shift));
  } else {
    // 空间不足时优先保持两侧卡片不重叠（居中放不下取可用的中间点）
    shift = (lower + upper) / 2;
  }
  shift = Math.round(shift * 2) / 2;
  if (Math.abs(shift) < 0.5) shift = 0;
  chamberShift = shift;
  stack.style.setProperty("--chamber-shift", shift + "px");
}

// 联系线标签避让用：采集舞台上除 SVG 层以外的所有可见文字矩形（舞台坐标系）
function collectStageTextRects(stage, sb, viewW, viewH) {
  const rects = [];
  const walker = document.createTreeWalker(stage, NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      if (!node.nodeValue || !node.nodeValue.trim()) return NodeFilter.FILTER_REJECT;
      const p = node.parentElement;
      if (!p || p.closest("svg, #wireTip, #upHandles, #drawer")) return NodeFilter.FILTER_REJECT;
      return NodeFilter.FILTER_ACCEPT;
    },
  });
  const range = document.createRange();
  let n;
  while ((n = walker.nextNode())) {
    range.selectNodeContents(n);
    const list = range.getClientRects();
    for (let i = 0; i < list.length; i++) {
      const r = list[i];
      if (r.width < 0.5 || r.height < 0.5) continue;
      const l = r.left - sb.left;
      const t = r.top - sb.top;
      const rr = r.right - sb.left;
      const b = r.bottom - sb.top;
      if (rr < 0 || l > viewW || b < 0 || t > viewH) continue;
      rects.push({ l, r: rr, t, b });
    }
  }
  return rects;
}

function layoutWires() {
  const stage = $("#stage");
  const sb = stage.getBoundingClientRect();
  const wires = $("#wires");
  const overlay = $("#overlay");
  const viewW = stage.clientWidth;
  const viewH = stage.clientHeight;
  wires.setAttribute("viewBox", `0 0 ${viewW} ${viewH}`);
  overlay.setAttribute("viewBox", `0 0 ${viewW} ${viewH}`);
  layoutUpGrids();
  syncUpCol();
  layoutUpKv();
  layoutChamberShift();
  layoutChassis();

  const edges = [];
  const contactUp = new Map();   // group_key -> [{x,y}]
  const contactDown = new Map(); // key id -> [{x,y}]

  PROTOCOLS.forEach((proto) => {
    const refs = laneRefs[proto];
    if (!refs) return;
    const enabled = isEnabled(proto);
    const chamber = refs.chamber;
    const cr = relRect(chamber, sb);
    const locks = laneLocks(proto);
    const ups = upstreamsOf(proto);
    const keys = keysOf(proto);

    // 上游卡片相对舞台的矩形（用于判断连线上是否有其它列卡片挡路）
    const upRects = ups
      .map((u) => {
        const card = cardRefs.get("up:" + u.id);
        return card ? { u, r: relRect(card, sb) } : null;
      })
      .filter(Boolean);

    // 上游腿：卡片端口 -> 闸室左缘；宽屏多列时若同行右侧列有卡片（含＋凭据卡）挡路，
    // 从列间缝隙拐到行间走线道（半层）绕行，避免线穿过卡片。
    const tileRects = upRects.map((o) => o.r);
    const addTile = refs.body.querySelector(".pool-up .card.add");
    if (addTile) tileRects.push(relRect(addTile, sb));
    upRects.forEach(({ u, r }) => {
      const x1 = r.right - 1;
      const y1 = r.cy;
      const x2 = cr.left;
      const y2 = Math.max(cr.top + 14, Math.min(cr.bottom - 14, r.cy));
      const blockers = tileRects.filter(
        (o) => o.left > r.right + 1 && o.left < cr.left && y1 > o.top + 2 && y1 < o.bottom - 2
      );
      let d;
      if (blockers.length) {
        const next = blockers.reduce((a, b) => (a.left <= b.left ? a : b));
        const rowBottom = blockers.reduce((m, o) => Math.max(m, o.bottom), r.bottom);
        const xm = (r.right + next.left) / 2;
        const yc = rowBottom + 7; // 行间走线道中线（row-gap 14/20 内）
        const xr = cr.left - 6;   // 贴闸室左侧的窄通道（列间留白内）
        d = polyPath([[x1, y1], [xm, y1], [xm, yc], [xr, yc], [xr, y2], [x2, y2]], 5);
      } else {
        const dx = Math.max(18, (x2 - x1) * 0.5);
        d = `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
      }
      const e = {
        id: `up:${proto}:${u.id}`,
        kind: "up",
        protocol: proto,
        owner: u.id,
        color: upWireColor(u),
        health: u.enabled ? u.health : "off",
        locked: locks.forced === u.id,
        excluded: locks.excluded.includes(u.id),
        active: activeUp(proto) === u.id && u.enabled,
        dim: !!locks.forced && locks.forced !== u.id,
        enabled,
        bad: flow.badEdges.has(`up:${proto}:${u.id}`),
        d,
        x1, y1, x2, y2,
      };
      edges.push(e);
      const gk = groupKeyOf(u);
      if (gk) {
        if (!contactUp.has(gk)) contactUp.set(gk, []);
        // 同源联系线支线：若本卡左侧同行有其它卡片挡路，改走行上沿缝隙再落到卡片左缘
        const blocked = upRects.some(
          (o) => o.u.id !== u.id && o.r.left < r.left - 2 && o.r.right > 20 && r.cy > o.r.top + 2 && r.cy < o.r.bottom - 2
        );
        contactUp.get(gk).push({ x: r.left - 2, y: r.cy, top: r.top, blocked, proto, name: u.name });
      }
    });

    // 下游腿：闸室右缘 -> Key 卡片端口
    keys.forEach((k) => {
      const card = cardRefs.get("down:" + proto + ":" + k.id);
      if (!card) return;
      const r = relRect(card, sb);
      const x1 = cr.right;
      const y1 = Math.max(cr.top + 14, Math.min(cr.bottom - 14, r.cy));
      const x2 = r.left;
      const y2 = r.cy;
      const dx = Math.max(18, (x2 - x1) * 0.5);
      const d = `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
      edges.push({
        id: `down:${proto}:${k.id}`,
        kind: "down",
        protocol: proto,
        owner: k.id,
        color: keyWireColor(k, proto),
        health: null,
        locked: false,
        excluded: false,
        active: activeKey(proto) === k.id,
        dim: false,
        enabled,
        bad: false,
        d,
        x1, y1, x2, y2,
      });
      if (!contactDown.has(k.id)) contactDown.set(k.id, []);
      contactDown.get(k.id).push({ x: r.right + 2, y: r.cy, proto, label: k.label });
    });
  });

  // 基础连线：复用元素，只改 d/class
  const alive = new Set();
  const baseGroup = wires.querySelector("g.base-layer") || (() => {
    const g = svgEl("g", "base-layer");
    wires.insertBefore(g, wires.firstChild);
    return g;
  })();
  edges.forEach((e) => {
    alive.add(e.id);
    let rec = edgeMap.get(e.id);
    if (!rec) {
      const p = svgEl("path", "wire");
      p.style.setProperty("--pc", e.color || PCOLOR[e.protocol]);
      p.dataset.edge = e.id;
      p.addEventListener("mouseenter", (ev) => {
        showWireTip(rec, ev);
        setHoverForEdge(rec);
      });
      p.addEventListener("mousemove", moveWireTip);
      p.addEventListener("mouseleave", () => {
        hideWireTip();
        setHoverHL(null);
      });
      p.addEventListener("click", (ev) => {
        ev.stopPropagation();
        hideWireTip();
        if (rec.kind === "up") selectObject("upstream", rec.owner);
        else selectObject("key", rec.owner);
      });
      baseGroup.appendChild(p);
      rec = { ...e, path: p };
      edgeMap.set(e.id, rec);
    } else {
      Object.assign(rec, e);
    }
    rec.path.setAttribute("d", e.d);
    rec.path.style.setProperty("--pc", rec.color || PCOLOR[rec.protocol]);
    rec.path.setAttribute("class", wireClass(rec));
  });
  for (const [id, rec] of edgeMap) {
    if (!alive.has(id)) {
      rec.path.remove();
      edgeMap.delete(id);
    }
  }

  // 同源同秘钥 / 同秘钥联系线（分色虚线，只在同组多口时出现；不承载流量）
  let cl = overlay.querySelector("g.contact-layer");
  if (!cl) {
    cl = svgEl("g", "contact-layer");
    overlay.appendChild(cl);
  }
  cl.innerHTML = "";
  // 背景文字对象（协议名、Key 计数、卡片文字等）：联系线标签须一并避让（首次绘制时惰性采集）
  let textObstacles = null;
  const drawBracket = (points, x, side, label, color, groupId) => {
    if (points.length < 2) return;
    // 主竖线只在各支线的真实接入点之间走：被挡路的支线从行上沿 yT 拐出，
    // 若仍把 p.y 算进范围，竖线会多出半截悬空尾巴（不接任何卡片）
    const attachY = (p) => (side === "left" && p.blocked ? p.top - 7 : p.y);
    const ys = points.map(attachY);
    const yMin = Math.min(...ys);
    const yMax = Math.max(...ys);
    const p1 = svgEl("path", "link-contact");
    p1.style.stroke = color;
    if (side === "left") p1.dataset.gk = groupId;
    else p1.dataset.key = groupId;
    let d = `M ${x} ${yMin} L ${x} ${yMax}`;
    points.forEach((p) => {
      if (side === "left" && p.blocked) {
        const yT = p.top - 7;   // 该行上沿的行间缝隙
        const xg = p.x - 8;     // 卡片左缘外的列间缝隙
        d += ` M ${x} ${yT} L ${xg} ${yT} L ${xg} ${p.y} L ${p.x} ${p.y}`;
      } else {
        d += ` M ${x} ${p.y} L ${p.x} ${p.y}`;
      }
    });
    p1.setAttribute("d", d);
    p1.addEventListener("mouseenter", () => {
      if (side === "left") setHoverHL({ kind: "up", gk: groupId });
      else setHoverHL({ kind: "key", id: groupId });
    });
    p1.addEventListener("mouseleave", () => setHoverHL(null));
    cl.appendChild(p1);

    const t = svgEl("text", "link-label");
    t.setAttribute("x", x);
    t.setAttribute("y", ((yMin + yMax) / 2).toFixed(2));
    t.setAttribute("text-anchor", "middle");
    t.setAttribute("dominant-baseline", "central");
    t.style.fill = color;
    if (side === "left") t.dataset.gk = groupId;
    else t.dataset.key = groupId;
    t.textContent = label;
    cl.appendChild(t);
    // 标签中线与走线同 x；纵向放在分支 / 转折节点之间的空档，同时避开背景文字对象
    let lh = label.length * 10;
    let lw = 12;
    try {
      const bb = t.getBBox();
      if (bb && bb.height > 0) lh = bb.height;
      if (bb && bb.width > 0) lw = bb.width;
    } catch (_) {}
    const nodeSet = [yMin, yMax];
    points.forEach((p) => {
      nodeSet.push(attachY(p));
    });
    const nodes = Array.from(new Set(nodeSet.map((v) => Math.round(v * 10) / 10))).sort((a, b) => a - b);
    // 所有禁止标签中心落入的区间：节点（分支/转折点）与背后文字矩形，各留 3px 余量
    const lo = yMin + lh / 2 + 2;
    const hi = yMax - lh / 2 - 2;
    const forbid = [];
    const addForbid = (a, b) => {
      a = Math.max(a, lo);
      b = Math.min(b, hi);
      if (b > a) forbid.push([a, b]);
    };
    nodes.forEach((n) => addForbid(n - lh / 2 - 3, n + lh / 2 + 3));
    if (!textObstacles) textObstacles = collectStageTextRects(stage, sb, viewW, viewH);
    const bandL = x - lw / 2 - 3;
    const bandR = x + lw / 2 + 3;
    textObstacles.forEach((r) => {
      if (r.r < bandL || r.l > bandR) return;
      addForbid(r.t - 3 - lh / 2, r.b + 3 + lh / 2);
    });
    forbid.sort((a, b) => a[0] - b[0]);
    const merged = [];
    forbid.forEach(([a, b]) => {
      const last = merged[merged.length - 1];
      if (last && a <= last[1]) last[1] = Math.max(last[1], b);
      else merged.push([a, b]);
    });
    const free = [];
    if (lo <= hi) {
      let cur = lo;
      merged.forEach(([a, b]) => {
        if (a > cur) free.push([cur, a]);
        cur = Math.max(cur, b);
      });
      if (cur < hi) free.push([cur, hi]);
    }
    let yC;
    if (free.length) {
      const mid = (yMin + yMax) / 2;
      const pick = free.reduce((best, seg) => {
        const len = seg[1] - seg[0];
        const bLen = best[1] - best[0];
        if (len > bLen + 0.5) return seg;
        if (Math.abs(len - bLen) <= 0.5) {
          const d = Math.abs((seg[0] + seg[1]) / 2 - mid);
          const bd = Math.abs((best[0] + best[1]) / 2 - mid);
          return d < bd ? seg : best;
        }
        return best;
      });
      yC = (pick[0] + pick[1]) / 2;
    } else {
      // 空间不足：退到整段中点并夹在连线范围内
      yC = Math.max(yMin + lh / 2, Math.min(yMax - lh / 2, (yMin + yMax) / 2));
    }
    t.setAttribute("y", yC.toFixed(2));
  };
  // 同源/同 key 联系线：走两侧预留的走线区，并按组错开 x 避免多条纵线重叠
  const leftGroups = [];
  contactUp.forEach((pts, gk) => {
    if (pts.length >= 2) leftGroups.push({ gk, pts });
  });
  const rightGroups = [];
  contactDown.forEach((pts, id) => {
    if (pts.length >= 2) rightGroups.push({ id, pts });
  });
  const railBase = 24;
  const railSpan = 36;
  leftGroups.forEach(({ gk, pts }, i) => {
    const step = leftGroups.length > 1 ? Math.min(12, railSpan / (leftGroups.length - 1)) : 0;
    const color = wireColorMap.get("g:" + gk) || "#94a3b8";
    drawBracket(pts, railBase + i * step, "left", "同源同秘钥", color, gk);
  });
  rightGroups.forEach(({ id, pts }, i) => {
    const step = rightGroups.length > 1 ? Math.min(12, railSpan / (rightGroups.length - 1)) : 0;
    const color = wireColorMap.get("k:" + id) || "#94a3b8";
    drawBracket(pts, viewW - railBase - i * step, "right", "同秘钥", color, id);
  });

  // 保证流层在基础线之上
  ensureFlowLayers();
  flow.syncStreamsFromLast();
  layoutUpResizer();
  if (hoverHL) renderHoverHL();
}

// ---------- 悬停联动高亮 ----------

function setHoverForEdge(e) {
  if (!e) return;
  if (e.kind === "up") {
    const u = (STATE.upstreams || []).find((x) => x.id === e.owner);
    if (u) setHoverHL({ kind: "up", gk: groupKeyOf(u) });
  } else {
    setHoverHL({ kind: "key", id: e.owner });
  }
}

function setHoverHL(ctx) {
  const sig = ctx ? `${ctx.kind}:${ctx.gk || ctx.id || ctx.proto || ""}` : "";
  if ((hoverHL && hoverHL.sig === sig) || (!hoverHL && !ctx)) return;
  hoverHL = ctx ? { ...ctx, sig } : null;
  if (hoverRaf) return;
  hoverRaf = requestAnimationFrame(() => {
    hoverRaf = 0;
    renderHoverHL();
  });
}

function renderHoverHL() {
  const stage = $("#stage");
  if (!stage) return;
  stage.querySelectorAll(".hl").forEach((n) => n.classList.remove("hl"));
  if (!hoverHL) {
    stage.classList.remove("hl-on");
    return;
  }
  const edgeIds = new Set();
  const cards = new Set();
  const chambers = new Set();
  const gks = new Set();
  const keys = new Set();
  if (hoverHL.kind === "up") {
    gks.add(hoverHL.gk);
    (STATE.upstreams || []).forEach((u) => {
      if (groupKeyOf(u) !== hoverHL.gk) return;
      edgeIds.add(`up:${u.protocol}:${u.id}`);
      const c = cardRefs.get("up:" + u.id);
      if (c) cards.add(c);
      const ch = laneRefs[u.protocol] && laneRefs[u.protocol].chamber;
      if (ch) chambers.add(ch);
    });
  } else if (hoverHL.kind === "key") {
    keys.add(hoverHL.id);
    PROTOCOLS.forEach((proto) => {
      const eid = `down:${proto}:${hoverHL.id}`;
      if (edgeMap.has(eid)) {
        edgeIds.add(eid);
        const lr = laneRefs[proto];
        if (lr && lr.chamber) chambers.add(lr.chamber);
      }
      const c = cardRefs.get(`down:${proto}:${hoverHL.id}`);
      if (c) cards.add(c);
    });
  } else if (hoverHL.kind === "proto") {
    edgeMap.forEach((e, id) => {
      if (e.protocol === hoverHL.proto) edgeIds.add(id);
    });
    const lr = laneRefs[hoverHL.proto];
    if (lr) {
      if (lr.chamber) chambers.add(lr.chamber);
      if (lr.lane) lr.lane.querySelectorAll(".card:not(.add)").forEach((c) => cards.add(c));
    }
  }
  const wires = $("#wires");
  if (wires) {
    wires.querySelectorAll(".wire, .stream-core, .stream-halo, .dot-req, .dot-ret").forEach((n) => {
      if (edgeIds.has(n.dataset.edge)) n.classList.add("hl");
    });
  }
  cards.forEach((n) => n && n.isConnected && n.classList.add("hl"));
  chambers.forEach((n) => n && n.isConnected && n.classList.add("hl"));
  const ov = $("#overlay");
  if (ov) {
    ov.querySelectorAll(".link-contact, .link-label").forEach((n) => {
      if ((gks.size && gks.has(n.dataset.gk)) || (keys.size && keys.has(n.dataset.key))) n.classList.add("hl");
    });
  }
  stage.classList.add("hl-on");
}

function wireClass(e) {
  let c = "wire";
  if (!e.enabled) return c + " off";
  if (e.kind === "up") {
    if (e.bad || e.health === "down" || e.health === "off") c += " bad";
    else if (e.health === "degraded") c += " degraded";
    if (e.excluded && !e.locked) c += " excluded";
    if (e.locked) c += " locked";
    if (e.dim && !e.locked) c += " dim";
    if (e.active) c += " active";
  } else {
    if (e.active) c += " active";
  }
  return c;
}

// ---------- 草稿与选择 ----------

function buildDraft() {
  if (!selected) {
    draft = null;
    return;
  }
  if (selected.kind === "upstream") {
    if (draft && draft.kind === "upstream" && draft.isNew && draft.id === selected.id) return;
    const u = (STATE.upstreams || []).find((x) => x.id === selected.id);
    if (!u) {
      draft = null;
      return;
    }
    draft = {
      kind: "upstream",
      id: u.id,
      isNew: false,
      fields: {
        name: u.name,
        provider: u.provider,
        base_url: u.base_url,
        api_key: "",
        model: u.model || "",
        protocols: credentialProtocols(u),
      },
      models: u.models || [],
      dirty: false,
    };
  } else if (selected.kind === "key") {
    if (draft && draft.kind === "key" && (draft.isNew || draft.id === selected.id)) {
      if (draft.isNew || draft.dirty) return;
    }
    const k = (STATE.keys || []).find((x) => x.id === selected.id);
    if (!k) {
      draft = null;
      return;
    }
    draft = {
      kind: "key",
      id: k.id,
      fields: { label: k.label },
      protocols: (k.allowed_protocols || PROTOCOLS).slice(),
      dirty: false,
    };
  } else if (selected.kind === "global") {
    if (draft && draft.kind === "global" && draft.dirty) return;
    const s = STATE.settings || {};
    draft = {
      kind: "global",
      id: "global",
      fields: {
        listen_host: s.listen_host,
        listen_port: s.listen_port,
        max_switches_per_request: s.max_switches_per_request,
        max_switches_per_minute: s.max_switches_per_minute,
        min_residency_s: s.min_residency_s,
        precommit_budget_s: s.precommit_budget_s,
      },
      rules: Object.assign({}, s.rules || {}),
      retry: !!s.retry_after_commit,
      dirty: false,
    };
  }
}

function markDirty() {
  if (draft) {
    draft.dirty = true;
    $$("[data-dirty-mark]").forEach((b) => b.classList.add("dirty"));
  }
}
function setField(name, value) {
  if (!draft) return;
  draft.fields[name] = value;
  markDirty();
  // Provider 留空时随 Base URL 自动填域名+端口；若用户手填过则不再覆盖
  if (name === "base_url" && draft.kind === "upstream") {
    const host = hostOfUrl(value);
    if (!host) return;
    const cur = String(draft.fields.provider || "").trim();
    if (!cur || cur === draft.autoProvider) {
      draft.fields.provider = host;
      draft.autoProvider = host;
      const inp = $("#dockBody input[data-field='provider']");
      if (inp) inp.value = host;
    }
  }
}
function hostOfUrl(v) {
  let s = String(v || "").trim();
  if (!s) return "";
  if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(s)) s = "https://" + s;
  try {
    return new URL(s).host || "";
  } catch (e) {
    return "";
  }
}
function setRule(name, value) {
  if (!draft) return;
  draft.rules[name] = value;
  markDirty();
}

function askSaveCancel() {
  return new Promise((resolve) => {
    const bar = $("#dirtyBar");
    bar.innerHTML = "";
    bar.classList.remove("hidden");
    bar.appendChild(el("span", null, "当前对象有未保存的修改"));
    const save = el("button", "btn primary", "保存并继续");
    save.onclick = async () => {
      bar.classList.add("hidden");
      resolve(await saveDraft());
    };
    const cancel = el("button", "btn", "取消");
    cancel.onclick = () => {
      bar.classList.add("hidden");
      const wasNew = !!(draft && draft.isNew);
      if (draft) draft.dirty = false;
      if (wasNew) {
        selected = null;
        draft = null;
      } else {
        draft = null;
        buildDraft();
      }
      renderLanes();
      renderDrawer();
      resolve(false);
    };
    const discard = el("button", "btn ghost", "放弃并切换");
    discard.onclick = () => {
      bar.classList.add("hidden");
      if (draft) draft.dirty = false;
      resolve(true);
    };
    bar.appendChild(save);
    bar.appendChild(cancel);
    bar.appendChild(discard);
  });
}

async function guard() {
  if (!draft || !draft.dirty) return true;
  return await askSaveCancel();
}

async function selectObject(kind, id) {
  if (selected && selected.kind === kind && selected.id === id) {
    openDrawer();
    return;
  }
  if (!(await guard())) return;
  selected = { kind, id };
  draft = null;
  buildDraft();
  if (draft && draft.isNew) {
    // 新建上游草稿由 newUpstream 填好，不经过这里
  }
  renderLanes();
  renderDrawer();
  openDrawer();
}

async function deselect() {
  if (!(await guard())) return;
  selected = null;
  draft = null;
  renderLanes();
  renderDrawer();
}

// ---------- 动作 ----------

async function toggleLane(proto) {
  const cur = enabledProtocols();
  const next = cur.includes(proto) ? cur.filter((p) => p !== proto) : cur.concat([proto]);
  if (!next.length) {
    toast("至少保留一个启用的协议泳道", "warn");
    return;
  }
  try {
    await api("/api/settings", {
      method: "PUT",
      headers: jsonH(),
      body: JSON.stringify({ protocols: next }),
    });
    toast(`${PLABEL[proto]} 已${cur.includes(proto) ? "停用" : "启用"}（实时生效）`);
    await loadState();
  } catch (e) {
    toast("切换失败：" + (e.message || e), "warn");
  }
}

async function setForced(id, proto) {
  const nm = id ? upNameOf(id) : "";
  try {
    await api("/api/force", {
      method: "POST",
      headers: jsonH(),
      body: JSON.stringify({ id: id || "", protocol: proto }),
    });
    await loadState();
    annotate(proto, id ? `已锁定 · ${nm || id}` : "自动路由", "info");
    toast(id ? `[${PLABEL[proto]}] 已锁定` : `[${PLABEL[proto]}] 已恢复自动路由`);
  } catch (e) {
    toast("切换失败：" + (e.message || e), "warn");
  }
}

async function setExcluded(ids, proto) {
  try {
    await api("/api/exclude", {
      method: "POST",
      headers: jsonH(),
      body: JSON.stringify({ ids: ids || [], protocol: proto }),
    });
    await loadState();
    annotate(proto, ids && ids.length ? `已排除 ${ids.length}` : "自动路由", "info");
    toast(ids && ids.length ? `[${PLABEL[proto]}] 已排除 ${ids.length} 条` : `[${PLABEL[proto]}] 已恢复全部参与路由`);
  } catch (e) {
    toast("设置失败：" + (e.message || e), "warn");
  }
}

async function setLaneAuto(proto) {
  try {
    await api("/api/force", { method: "POST", headers: jsonH(), body: JSON.stringify({ id: "", protocol: proto }) });
    await api("/api/exclude", { method: "POST", headers: jsonH(), body: JSON.stringify({ ids: [], protocol: proto }) });
    await loadState();
    annotate(proto, "自动路由", "info");
    toast(`[${PLABEL[proto]}] 已恢复自动路由`);
  } catch (e) {
    toast("操作失败：" + (e.message || e), "warn");
  }
}

async function newUpstream(protoHint) {
  if (!(await guard())) return;
  const n = (STATE.upstreams || []).length + 1;
  const defName = `通道 ${n}`;
  selected = { kind: "upstream", id: "__new__" };
  draft = {
    kind: "upstream",
    id: "__new__",
    isNew: true,
    defaultName: defName,
    hintProto: protoHint || "",
    fields: {
      name: defName,
      provider: "",
      base_url: "",
      api_key: "",
      model: "",
      protocols: ["openai-responses", "openai-chat", "anthropic"],
    },
    models: [],
    dirty: false,
  };
  renderLanes();
  renderDrawer();
  openDrawer();
  const first = $("#dockBody input[data-field='base_url']");
  if (first) first.focus();
}

async function newKey(protoHint) {
  if (!(await guard())) return;
  selected = { kind: "key", id: "__new__" };
  draft = {
    kind: "key",
    id: "__new__",
    isNew: true,
    hintProto: protoHint || "",
    fields: { label: "client", key: "" },
    protocols: PROTOCOLS.slice(),
    dirty: false,
  };
  renderLanes();
  renderDrawer();
  openDrawer();
  const first = $("#dockBody input[data-field='key']");
  if (first) first.focus();
}

async function deleteUpstream(id, wholeGroup) {
  if (!id || id === "__new__") return;
  if (!confirm(wholeGroup ? "删除整组凭据（所有协议口）？" : "删除本协议口？")) return;
  try {
    await api("/api/upstreams/" + id + (wholeGroup ? "?group=1" : ""), { method: "DELETE" });
    selected = null;
    draft = null;
    await loadState();
    renderLanes();
    renderDrawer();
  } catch (e) {
    toast("删除失败：" + (e.message || e), "warn");
  }
}

async function deleteKey(k) {
  if (!k || !confirm(`删除下游 Key「${k.label}」？持有它的下游会立即失效。`)) return;
  try {
    await api("/api/keys/" + k.id, { method: "DELETE" });
    selected = null;
    draft = null;
    await loadState();
    renderLanes();
    renderDrawer();
  } catch (e) {
    toast("删除失败：" + (e.message || e), "warn");
  }
}

async function probeUpstream(id, model) {
  try {
    const res = await api(`/api/upstreams/${id}/probe`, {
      method: "POST",
      headers: jsonH(),
      body: JSON.stringify({ model: model || "" }),
    });
    const ok = res.status >= 200 && res.status < 300;
    pushLog(ok ? "info" : "warn", `探测 HTTP ${res.status} · ${res.ms}ms ${res.body || ""}`, "upstream-probe");
    toast(`探测完成 HTTP ${res.status} · ${res.ms}ms`, ok ? "" : "warn");
  } catch (e) {
    toast("探测失败：" + (e.message || e), "warn");
  }
}

async function fetchModels(id) {
  try {
    const res = await api(`/api/upstreams/${id}/models`, { method: "POST" });
    if (!res.ok) {
      toast("拉取模型失败：" + (res.body || "HTTP " + res.status), "warn");
      return;
    }
    if (draft && draft.kind === "upstream") {
      draft.models = res.models || [];
    }
    toast(`拉到 ${(res.models || []).length} 个模型`);
    renderDrawer();
    await loadState();
  } catch (e) {
    toast("拉取模型失败：" + (e.message || e), "warn");
  }
}

async function saveDraft() {
  if (!draft) return false;
  try {
    if (draft.kind === "upstream") {
      const protocols = PROTOCOLS.filter((p) => (draft.fields.protocols || []).includes(p));
      if (!protocols.length) {
        toast("至少勾选一个对接通道", "warn");
        return false;
      }
      const body = {
        name: (draft.fields.name || "").trim() || draft.defaultName || "",
        provider: (draft.fields.provider || "").trim(),
        base_url: (draft.fields.base_url || "").trim(),
        model: (draft.fields.model || "").trim(),
        protocols,
      };
      if (draft.fields.api_key) body.api_key = draft.fields.api_key;
      if (!body.name || !body.base_url) {
        toast("名称与 Base URL 必填", "warn");
        return false;
      }
      if (draft.isNew) {
        const res = await api("/api/upstreams", {
          method: "POST",
          headers: jsonH(),
          body: JSON.stringify(body),
        });
        if (res.note) toast("Base URL 已自动纠正：" + res.note, "warn");
        // 新建后停在刚生成的协议口上，方便继续拉取模型 / 探测
        await loadState();
        if (res.id) {
          selected = { kind: "upstream", id: res.id };
          draft = null;
          buildDraft();
        } else {
          selected = null;
          draft = null;
        }
      } else {
        const curU = (STATE.upstreams || []).find((x) => x.id === draft.id);
        const groupN = curU ? credentialRows(curU).length : 1;
        const baseChanged = !!(curU && (body.base_url || "").trim() !== (curU.base_url || "").trim());
        const keyChanged = !!body.api_key;
        if (
          groupN > 1 &&
          (baseChanged || keyChanged) &&
          !confirm(
            `该凭据有 ${groupN} 个同源协议口。修改${keyChanged ? " API Key" : ""}${baseChanged ? " Base URL" : ""} 会联动更新整组，是否继续？`
          )
        ) {
          return false;
        }
        const res = await api("/api/upstreams/" + draft.id, {
          method: "PUT",
          headers: jsonH(),
          body: JSON.stringify(body),
        });
        if (res.note) toast("Base URL 已自动纠正：" + res.note, "warn");
        draft.dirty = false;
        if (res.id && res.id !== draft.id) {
          selected = { kind: "upstream", id: res.id };
          draft = null;
          await loadState();
          buildDraft();
        } else {
          await loadState();
        }
      }
      renderLanes();
      renderDrawer();
      return true;
    }
    if (draft.kind === "key") {
      const protocols = PROTOCOLS.filter((p) => (draft.protocols || []).includes(p));
      if (!protocols.length) {
        toast("至少保留一个允许通道", "warn");
        return false;
      }
      const label = (draft.fields.label || "").trim() || "client";
      if (draft.isNew) {
        const pasted = (draft.fields.key || "").trim();
        const payload = { label, allowed_protocols: protocols };
        if (pasted) payload.key = pasted;
        const res = await api("/api/keys", {
          method: "POST",
          headers: jsonH(),
          body: JSON.stringify(payload),
        });
        try {
          await navigator.clipboard.writeText(res.key);
        } catch (e) {}
        toast((pasted ? "已创建：" : "已生成并复制：") + res.key);
        draft.dirty = false;
        await loadState();
        selected = res.id ? { kind: "key", id: res.id } : null;
        draft = null;
        buildDraft();
        renderLanes();
        renderDrawer();
        return true;
      }
      await api("/api/keys/" + draft.id, {
        method: "PUT",
        headers: jsonH(),
        body: JSON.stringify({ label, allowed_protocols: protocols }),
      });
      draft.dirty = false;
      await loadState();
      renderLanes();
      renderDrawer();
      return true;
    }
    if (draft.kind === "global") {
      await api("/api/settings", {
        method: "PUT",
        headers: jsonH(),
        body: JSON.stringify({
          listen_host: draft.fields.listen_host,
          listen_port: Number(draft.fields.listen_port),
          max_switches_per_request: Number(draft.fields.max_switches_per_request),
          max_switches_per_minute: Number(draft.fields.max_switches_per_minute),
          min_residency_s: Number(draft.fields.min_residency_s),
          precommit_budget_s: Number(draft.fields.precommit_budget_s),
        }),
      });
      await api("/api/rules", {
        method: "PUT",
        headers: jsonH(),
        body: JSON.stringify({ rules: draft.rules, retry_after_commit: draft.retry }),
      });
      draft.dirty = false;
      await loadState();
      renderDrawer();
      return true;
    }
  } catch (e) {
    toast("保存失败：" + (e.message || e), "warn");
    return false;
  }
  return true;
}

// ---------- 抽屉与表单 ----------

function openDrawer() {
  const drawer = $("#drawer");
  drawer.classList.toggle("left", !!(draft && draft.kind === "key"));
  drawer.classList.remove("hidden");
  requestAnimationFrame(() => layoutWires());
}
function closeDrawer() {
  $("#drawer").classList.add("hidden");
  requestAnimationFrame(() => layoutWires());
}

function fieldBlock(label, name, value, opts) {
  opts = opts || {};
  const wrap = el("div", "f");
  const l = el("label");
  l.appendChild(el("span", null, label));
  const i = el("input");
  i.type = opts.type || "text";
  i.value = value === undefined || value === null ? "" : value;
  i.dataset.field = name;
  if (opts.placeholder) i.placeholder = opts.placeholder;
  i.oninput = () => setField(name, i.type === "number" ? Number(i.value) : i.value);
  l.appendChild(i);
  wrap.appendChild(l);
  if (opts.hint) wrap.appendChild(el("div", "f-hint", opts.hint));
  return wrap;
}

function protocolsChks(label, selectedList, onToggle, opts) {
  opts = opts || {};
  const wrap = el("div", "f");
  const top = el("div", "f-top");
  top.appendChild(el("span", null, label));
  const row = el("div", "chks");
  const btns = [];
  const sync = () => {
    btns.forEach(({ b, p }) => {
      const on = selectedList.includes(p);
      b.classList.toggle("on", on);
      b.querySelector(".box").textContent = on ? "✓" : "";
    });
  };
  if (opts.actions) {
    const acts = el("span", "chk-actions");
    const all = el("button", "mini", "全选");
    all.type = "button";
    all.title = "勾选全部三条协议通道";
    all.onclick = () => {
      PROTOCOLS.forEach((p) => {
        if (!selectedList.includes(p)) selectedList.push(p);
      });
      sync();
      onToggle && onToggle(selectedList);
    };
    const clr = el("button", "mini", "清空");
    clr.type = "button";
    clr.title = "一键清空全部通道勾选";
    clr.onclick = () => {
      selectedList.length = 0;
      sync();
      onToggle && onToggle(selectedList);
    };
    acts.appendChild(all);
    acts.appendChild(clr);
    top.appendChild(acts);
  }
  wrap.appendChild(top);
  PROTOCOLS.forEach((p) => {
    const b = el("button", "chkbtn" + (selectedList.includes(p) ? " on" : ""));
    b.type = "button";
    b.dataset.value = p;
    const box = el("span", "box", selectedList.includes(p) ? "✓" : "");
    b.appendChild(box);
    b.appendChild(document.createTextNode(PLABEL[p]));
    b.title = `${PLABEL[p]} · ${PPATH[p]}`;
    b.onclick = () => {
      const idx = selectedList.indexOf(p);
      if (idx >= 0) selectedList.splice(idx, 1);
      else selectedList.push(p);
      sync();
      onToggle && onToggle(selectedList);
    };
    btns.push({ b, p });
    row.appendChild(b);
  });
  wrap.appendChild(row);
  return wrap;
}

function renderDrawer() {
  const body = $("#dockBody");
  const title = $("#dockTitle");
  $("#drawer").classList.toggle("left", !!(draft && draft.kind === "key"));
  body.innerHTML = "";
  if (poolMenu) {
    poolMenu.remove();
    poolMenu = null;
  }
  if (!draft || !selected) {
    title.textContent = "管理概览";
    body.appendChild(renderOverview());
    return;
  }
  if (draft.kind === "upstream") {
    title.textContent = draft.isNew ? "新增上游凭据" : "上游协议口";
    renderUpstreamForm(body);
  } else if (draft.kind === "key") {
    title.textContent = draft.isNew ? "新增下游 Key" : "下游 Key";
    if (draft.isNew) renderNewKeyForm(body);
    else renderKeyForm(body);
  } else if (draft.kind === "global") {
    title.textContent = "全局设置";
    renderGlobalForm(body);
  }
}

function renderOverview() {
  const frag = document.createDocumentFragment();
  const s = STATE.settings || {};
  const sec = el("div", "sec");
  sec.appendChild(el("h3", null, "网关概览"));
  sec.appendChild(el("div", "po-line", `监听 ${s.listen_host || "—"}:${s.listen_port || "—"}`));
  sec.appendChild(el("div", "po-line", `启用协议 ${enabledProtocols().map((p) => PLABEL[p]).join(" / ") || "无"}`));
  sec.appendChild(el("div", "po-line", `单请求最大切换 ${s.max_switches_per_request} ｜ 每分钟 ${s.max_switches_per_minute}`));
  sec.appendChild(el("div", "po-line", `最小驻留 ${s.min_residency_s}s ｜ 提交前预算 ${s.precommit_budget_s}s`));
  frag.appendChild(sec);

  // 用量
  if (usageCache && usageCache.total) {
    const t = usageCache.total || {};
    const us = el("div", "sec");
    us.appendChild(el("h3", null, `用量（近 ${usageCache.days} 天）`));
    us.appendChild(el("div", "po-line", `请求 ${t.requests || 0} ｜ 入 ${t.input_tokens || 0} ｜ 出 ${t.output_tokens || 0} ｜ 总 ${t.total_tokens || 0} token`));
    (usageCache.by_upstream || []).slice(0, 8).forEach((u) => {
      us.appendChild(el("div", "po-line", `${u.name || "未命名"} · ${u.requests || 0} 次 · ${u.total_tokens || 0} token`));
    });
    frag.appendChild(us);
  }

  PROTOCOLS.forEach((p) => {
    const ups = upstreamsOf(p);
    const ks = keysOf(p);
    const sec = el("div", "sec");
    sec.appendChild(el("h3", null, `${PLABEL[p]} · ${PPATH[p]}`));
    if (!ups.length) sec.appendChild(el("div", "po-line", "本泳道还没有上游"));
    ups.forEach((u) => {
      const row = el("div", "po-card");
      row.style.cursor = "pointer";
      row.appendChild(el("div", "po-card-t", u.name));
      row.appendChild(el("div", "po-line", `${u.provider || "—"} ｜ ${u.base_url}`));
      row.appendChild(el("div", "po-line", `健康 ${u.health} ｜ ${isLocked(u) ? "已锁定" : isExcluded(u) ? "已排除" : "参与自动路由"}`));
      row.onclick = () => selectObject("upstream", u.id);
      sec.appendChild(row);
    });
    if (ks.length) sec.appendChild(el("div", "po-line", `下游 Key：${ks.map((k) => k.label).join("、")}`));
    frag.appendChild(sec);
  });
  return frag;
}

function renderUpstreamForm(body) {
  const d = draft;
  const isNew = d.isNew;
  const u = isNew ? null : (STATE.upstreams || []).find((x) => x.id === d.id);
  const sec = el("div", "sec");
  const h = el("h3", null, isNew ? "新增上游凭据" : (u ? u.name : "上游协议口"));
  if (d.dirty) h.appendChild(el("small", null, "（未保存）"));
  sec.appendChild(h);
  sec.appendChild(
    el("div", "hint", isNew
      ? "填好接入参数并勾选可对接的通道；每个通道会生成一条独立的协议口（健康/锁定/统计互不影响）。"
      : `所属协议泳道：${PLABEL[(u && u.protocol) || "openai-responses"]}（协议口不在此处修改，用通道勾选增删）`)
  );
  if (!isNew && u) {
    sec.appendChild(el("div", "po-line", `端址根 ${u.site_root || "—"}`));
    if (credentialRows(u).length > 1) {
      sec.appendChild(el("div", "po-line", `同源同秘钥组：${credentialProtocols(u).map((p) => PLABEL[p]).join(" / ")}（修改地址或 key 将联动整组）`));
    }
  }
  const f = el("div", "form");
  f.appendChild(fieldBlock("名称", "name", d.fields.name, { hint: HINTS.up_name }));
  f.appendChild(fieldBlock("Provider", "provider", d.fields.provider, { placeholder: "留空自动取域名", hint: HINTS.up_provider }));
  f.appendChild(fieldBlock("Base URL", "base_url", d.fields.base_url, { placeholder: "https://relay.example.com", hint: HINTS.up_base }));
  f.appendChild(
    fieldBlock("API Key", "api_key", d.fields.api_key, {
      type: "password",
      placeholder: isNew ? "上游密钥" : "留空则不修改",
      hint: HINTS.up_key,
    })
  );

  // 探测模型
  const mf = el("div", "f");
  mf.appendChild(el("span", null, "探测模型"));
  const mi = el("input");
  mi.type = "text";
  mi.dataset.field = "model";
  mi.value = d.fields.model || "";
  mi.placeholder = "选择或输入一个模型名";
  mi.oninput = () => setField("model", mi.value);
  const ml = document.createElement("datalist");
  ml.id = "haModelList";
  (d.models || []).forEach((m) => {
    const o = document.createElement("option");
    o.value = m;
    ml.appendChild(o);
  });
  mi.setAttribute("list", "haModelList");
  mf.appendChild(mi);
  mf.appendChild(ml);
  const mrow = el("div", "row");
  const fetchBtn = mkBtn("sm", "refresh", "拉取模型", "向上游拉取 /v1/models（只读，不计费）", async () => {
    if (isNew) {
      toast("先保存这条凭据，再拉模型", "warn");
      return;
    }
    fetchBtn.disabled = true;
    try {
      await fetchModels(d.id);
    } finally {
      fetchBtn.disabled = false;
    }
  });
  mrow.appendChild(fetchBtn);
  if (!isNew) {
    const probeBtn = mkBtn("sm", "probe", "探测", "用当前模型发一次最小请求（可能计费）", () => probeUpstream(d.id, d.fields.model));
    mrow.appendChild(probeBtn);
  }
  mf.appendChild(mrow);
  mf.appendChild(el("div", "f-hint", "探测前先拉取模型清单，拿上游真实支持的模型名，避免假失败。"));
  f.appendChild(mf);

  // 通道勾选
  const chWrap = protocolsChks("可对接通道", d.fields.protocols, () => markDirty(), { actions: true });
  chWrap.appendChild(el("div", "f-hint", HINTS.channels));
  f.appendChild(chWrap);
  sec.appendChild(f);

  const row = el("div", "row");
  const saveBtn = el("button", "btn primary", isNew ? "添加" : "保存");
  saveBtn.dataset.dirtyMark = "1";
  saveBtn.onclick = () => saveDraft();
  row.appendChild(saveBtn);
  sec.appendChild(row);

  if (!isNew && u) {
    // 路由模式（按本协议泳道）
    const locks = laneLocks(u.protocol);
    const forced = locks.forced === u.id;
    const excluded = locks.excluded.includes(u.id);
    sec.appendChild(el("div", "sub-title", `本泳道路由（${PLABEL[u.protocol]}）`));
    const rrow = el("div", "row");
    rrow.appendChild(
      mkBtn(forced ? "primary" : "", "lock", forced ? "恢复自动" : "锁定此通道",
        forced ? "取消本泳道锁定，回到自动路由" : "在本泳道内优先走这条通道；它不可用时仍会回退到同池其它通道。",
        () => setForced(forced ? "" : u.id, u.protocol))
    );
    rrow.appendChild(
      mkBtn(excluded ? "primary" : "", "ban", excluded ? "取消排除" : "排除此通道",
        excluded ? "把这条通道放回本泳道自动候选池" : "这条通道不参与本泳道新请求的自动路由（仍探测健康）",
        async () => {
          const cur = laneLocks(u.protocol).excluded.slice();
          const next = excluded ? cur.filter((x) => x !== u.id) : cur.concat([u.id]);
          await setExcluded(next, u.protocol);
        })
    );
    sec.appendChild(rrow);
    sec.appendChild(el("div", "po-line", `当前路由：${forced ? "已锁定此通道" : excluded ? "已排除（不参与自动路由）" : "参与自动路由"}`));

    const drow = el("div", "row");
    drow.appendChild(mkBtn("danger", "trash", "删除本协议口", "只移除当前协议泳道里的这个口", () => deleteUpstream(u.id, false)));
    if (credentialRows(u).length > 1) {
      drow.appendChild(mkBtn("danger", "trash", "删除整组", "移除同一凭据在所有泳道的协议口", () => deleteUpstream(u.id, true)));
    }
    sec.appendChild(drow);
  }
  body.appendChild(sec);
}

function renderKeyForm(body) {
  const d = draft;
  const k = (STATE.keys || []).find((x) => x.id === d.id);
  const sec = el("div", "sec");
  if (!k) {
    sec.appendChild(el("div", "po-line", "该 Key 已被删除"));
    body.appendChild(sec);
    return;
  }
  const lf = el("div", "f");
  lf.appendChild(el("span", null, "名称"));
  const inp = el("input");
  inp.type = "text";
  inp.value = d.fields.label;
  inp.oninput = () => setField("label", inp.value);
  lf.appendChild(inp);
  sec.appendChild(lf);
  sec.appendChild(el("div", "po-key", k.key));
  const row = el("div", "row");
  row.appendChild(mkBtn("", "copy", "复制", "复制这把 Key", () => {
    navigator.clipboard.writeText(k.key).catch(() => {});
    toast("已复制这把 Key");
  }));
  row.appendChild(mkBtn("danger", "trash", "删除", "删除后持有它的下游立即失效", () => deleteKey(k)));
  sec.appendChild(row);

  const ch = protocolsChks("允许调用的通道", d.protocols, () => markDirty(), { actions: true });
  ch.appendChild(el("div", "f-hint", "取消某协议授权后，该协议请求立即返回 403；其它协议不受影响。"));
  sec.appendChild(ch);

  const srow = el("div", "row");
  const save = el("button", "btn primary", "保存通道授权");
  save.dataset.dirtyMark = "1";
  save.onclick = () => saveDraft();
  srow.appendChild(save);
  sec.appendChild(srow);
  sec.appendChild(el("div", "f-hint", "这把 Key 每个允许的通道在对应泳道各有一个口；同一把 Key 的多个口以右侧灰色虚线联系线归组。"));
  body.appendChild(sec);
}

function renderNewKeyForm(body) {
  const d = draft;
  const sec = el("div", "sec");
  sec.appendChild(
    el("div", "hint", "填名称与可选的自定义 key（留空自动生成 sk_own_*），勾选允许调用的通道；每把 key 在每个允许通道的泳道各有一个口。")
  );
  const f = el("div", "form");
  f.appendChild(fieldBlock("名称", "label", d.fields.label, { placeholder: "client" }));
  f.appendChild(
    fieldBlock("Key（留空自动生成）", "key", d.fields.key, {
      placeholder: "sk_own_… 或粘贴已有 key",
      hint: "粘贴的 key 至少 8 个字符且不能重复；留空则自动生成并复制到剪贴板。",
    })
  );
  sec.appendChild(f);
  const ch = protocolsChks("允许调用的通道", d.protocols, () => markDirty(), { actions: true });
  ch.appendChild(el("div", "f-hint", "默认全选三路；取消某协议授权后，该协议请求立即返回 403。"));
  sec.appendChild(ch);
  const row = el("div", "row");
  const save = el("button", "btn primary", "创建 Key");
  save.dataset.dirtyMark = "1";
  save.onclick = () => saveDraft();
  row.appendChild(save);
  sec.appendChild(row);
  body.appendChild(sec);
}

function renderGlobalForm(body) {
  const d = draft;
  const s = STATE.settings || {};
  const sec = el("div", "sec");
  const h = el("h3", null, "全局设置");
  if (d.dirty) h.appendChild(el("small", null, "（未保存）"));
  sec.appendChild(h);
  sec.appendChild(el("div", "hint", "全局共享：监听地址、切换规则、预算与用量。协议开关/上游/Key 在各泳道和卡片里管理。"));
  const f = el("div", "form");
  f.appendChild(fieldBlock("监听地址", "listen_host", d.fields.listen_host, { hint: HINTS.listen_host }));
  f.appendChild(fieldBlock("监听端口", "listen_port", d.fields.listen_port, { type: "number", hint: HINTS.listen_port }));
  f.appendChild(fieldBlock("单请求最大切换", "max_switches_per_request", d.fields.max_switches_per_request, { type: "number", hint: HINTS.max_switches }));
  f.appendChild(fieldBlock("每分钟最大切换", "max_switches_per_minute", d.fields.max_switches_per_minute, { type: "number", hint: HINTS.switch_per_minute }));
  f.appendChild(fieldBlock("最小驻留(秒)", "min_residency_s", d.fields.min_residency_s, { type: "number", hint: HINTS.residency }));
  f.appendChild(fieldBlock("提交前预算(秒)", "precommit_budget_s", d.fields.precommit_budget_s, { type: "number", hint: HINTS.budget }));
  sec.appendChild(f);

  sec.appendChild(el("div", "sub-title", "触发自动切换的状态"));
  const rules = el("div", "form");
  Object.keys(RULE_LABELS).forEach((k) => {
    if (k === "post_commit_break") {
      const fixed = el("div", "rule-fixed");
      fixed.appendChild(el("span", "fixed-tag", "固定"));
      fixed.appendChild(el("span", null, "已提交后不重试"));
      rules.appendChild(fixed);
      rules.appendChild(el("div", "f-hint", RULE_HINTS[k]));
      return;
    }
    const w = el("div", "f rule-f");
    const l = el("label");
    const i = el("input");
    i.type = "checkbox";
    i.checked = !!d.rules[k];
    i.onchange = () => setRule(k, i.checked);
    l.appendChild(i);
    l.appendChild(el("span", null, RULE_LABELS[k]));
    w.appendChild(l);
    w.appendChild(el("div", "f-hint", RULE_HINTS[k]));
    rules.appendChild(w);
  });
  sec.appendChild(rules);

  const dz = el("div", "danger-zone" + (d.retry ? " on" : ""));
  const dl = el("label");
  dl.style.display = "flex";
  dl.style.alignItems = "center";
  dl.style.gap = "6px";
  const ri = el("input");
  ri.type = "checkbox";
  ri.checked = !!d.retry;
  ri.onchange = () => {
    if (ri.checked) {
      const ans = prompt("开启后，已提交给下游的请求仍可能重放，可能重复内容或重复计费。\n确认请输入 OK：");
      if (ans !== "OK") {
        ri.checked = false;
        return;
      }
    }
    d.retry = ri.checked;
    markDirty();
    dz.classList.toggle("on", ri.checked);
  };
  dl.appendChild(ri);
  dl.appendChild(el("span", null, "已提交后仍重试（危险）"));
  dz.appendChild(dl);
  dz.appendChild(el("div", "f-hint", "开启后，已交给下游的失败请求仍会被重放，可能重复内容、重复计费。默认关闭。"));
  sec.appendChild(dz);

  const row = el("div", "row");
  const save = el("button", "btn primary", "保存应用");
  save.dataset.dirtyMark = "1";
  save.onclick = () => saveDraft();
  row.appendChild(save);
  const cancel = el("button", "btn", "取消");
  cancel.onclick = () => {
    d.dirty = false;
    buildDraft();
    renderDrawer();
  };
  row.appendChild(cancel);
  sec.appendChild(row);
  sec.appendChild(el("div", "f-hint", "监听地址与端口修改后需重启网关生效；切换规则与预算实时生效。"));
  body.appendChild(sec);

  // 用量
  if (usageCache && usageCache.total) {
    const t = usageCache.total || {};
    const us = el("div", "sec");
    us.appendChild(el("h3", null, `用量（近 ${usageCache.days} 天）`));
    us.appendChild(el("div", "po-line", `请求 ${t.requests || 0} ｜ 入 ${t.input_tokens || 0} ｜ 出 ${t.output_tokens || 0} ｜ 总 ${t.total_tokens || 0} token`));
    (usageCache.by_upstream || []).forEach((u) => {
      us.appendChild(el("div", "po-line", `${u.name || "未命名"} · ${u.requests || 0} 次 · ${u.total_tokens || 0} token`));
    });
    body.appendChild(us);
  }
}

// ---------- 日志与事件 ----------

function upstreamColorMap() {
  const map = new Map();
  (STATE.upstreams || []).forEach((u, i) => {
    if (u.name && !map.has(u.name)) map.set(u.name, CHANNEL_COLORS[i % CHANNEL_COLORS.length]);
  });
  return map;
}

function appendHighlighted(parent, text) {
  const map = upstreamColorMap();
  if (!map.size || !text) {
    parent.appendChild(document.createTextNode(text || ""));
    return;
  }
  const names = [...map.keys()].sort((a, b) => b.length - a.length);
  let rest = text;
  let guard = 0;
  while (rest && guard++ < 100) {
    let hit = null;
    let hitIdx = -1;
    for (const n of names) {
      const i = rest.indexOf(n);
      if (i >= 0 && (hitIdx < 0 || i < hitIdx)) {
        hit = n;
        hitIdx = i;
      }
    }
    if (hitIdx < 0) {
      parent.appendChild(document.createTextNode(rest));
      break;
    }
    if (hitIdx > 0) parent.appendChild(document.createTextNode(rest.slice(0, hitIdx)));
    const s = el("span", "ch-tag", hit);
    s.style.color = map.get(hit);
    parent.appendChild(s);
    rest = rest.slice(hitIdx + hit.length);
  }
}

const PROTO_SHORT = { "openai-responses": "responses", "openai-chat": "chat", anthropic: "anthropic" };

function addLogLine(e) {
  const body = $("#logBody");
  const line = el("div");
  line.dataset.proto = e.protocol || "";
  if (logFilter !== "all" && e.protocol !== logFilter) line.classList.add("hidden-line");
  line.appendChild(el("span", "ts", "[" + fmtTs(e.ts) + "] "));
  if (e.protocol && PCOLOR[e.protocol]) {
    const tag = el("span", "ltag", `[${PROTO_SHORT[e.protocol] || e.protocol}] `);
    tag.style.color = PCOLOR[e.protocol];
    line.appendChild(tag);
  }
  const msg = el("span", e.level === "error" ? "error" : e.level);
  msg.appendChild(document.createTextNode((e.level || "info").toUpperCase().padEnd(5) + " "));
  appendHighlighted(msg, e.message || "");
  line.appendChild(msg);
  body.appendChild(line);
  while (body.childElementCount > 600) body.removeChild(body.firstElementChild);
}

function pushLog(level, message, proto) {
  addLogLine({ ts: Date.now() / 1000, level, message, protocol: proto && PROTOCOLS.includes(proto) ? proto : "" });
  toBottom();
}
function toBottom() {
  const body = $("#logBody");
  if ($("#logFollow").checked) body.scrollTop = body.scrollHeight;
}

async function loadEvents() {
  if (document.hidden || eventsLoading) return;
  eventsLoading = true;
  try {
    const evs = await api("/api/events?limit=200");
    let added = false;
    let activeChanged = false;
    evs.forEach((e) => {
      const eid = Number(e.id || 0);
      if (eid) {
        if (eid <= lastEventId) return;
        lastEventId = eid;
        if (e.ts * 1000 > logSeen) logSeen = e.ts * 1000;
      } else {
        if (e.ts * 1000 <= logSeen) return;
        logSeen = e.ts * 1000;
      }
      if (e.kind === "route_active" && e.protocol && e.detail) {
        setActive(e.protocol, e.detail, undefined);
        flow.clearBad("up:" + e.protocol + ":" + e.detail);
        activeChanged = true;
      }
      if (e.kind === "switch") recentSwitchTs.push(e.ts);
      addLogLine(e);
      added = true;
    });
    if (added) {
      toBottom();
      renderHud();
    } else if (activeChanged) {
      renderHud();
    }
  } catch (e) {
    // 下次轮询重试
  } finally {
    eventsLoading = false;
  }
}

// ---------- 流动引擎 ----------

function ensureFlowLayers() {
  const wires = $("#wires");
  let streamLayer = wires.querySelector("g.stream-layer");
  let dotLayer = wires.querySelector("g.dot-layer");
  if (!streamLayer) {
    streamLayer = svgEl("g", "stream-layer");
    wires.appendChild(streamLayer);
  }
  if (!dotLayer) {
    dotLayer = svgEl("g", "dot-layer");
    wires.appendChild(dotLayer);
  }
  // 始终保持在基础线之后
  if (wires.lastElementChild !== dotLayer) {
    wires.appendChild(streamLayer);
    wires.appendChild(dotLayer);
  }
}

const flow = (() => {
  const REQ_SIZE = 3;
  const RET_SIZE = 5.5;
  const SPEED = 110;
  const MAX_PER_EDGE_REQ = 2;
  const MAX_PER_EDGE_RET = 3;
  const MAX_TOTAL_DOTS = 24;
  const MIN_GAP = 36;
  const MAX_PULSES_PER_SEC = 3;
  let dots = [];
  let pulses = [];
  let pulseTs = [];
  const streams = new Map(); // edgeId -> {halo, core, count, leaveTimer}
  const badEdges = new Set(); // 失败后转虚线压暗，直到该通道成功恢复
  const badTimers = new Map();
  let reqTargets = new Map();
  let lastMetrics = null;
  let rafId = 0;
  let lastT = null;
  let enabled = true;
  let speedMul = 1;
  const motionQuery = window.matchMedia
    ? window.matchMedia("(prefers-reduced-motion: reduce)")
    : { matches: false, addEventListener() {} };

  function allowed() {
    return enabled && !motionQuery.matches && !document.hidden;
  }
  function dotLayer() {
    return $("#wires").querySelector("g.dot-layer");
  }
  function streamLayer() {
    return $("#wires").querySelector("g.stream-layer");
  }

  function edgeById(id) {
    return edgeMap.get(id);
  }

  function syncStreamsFromLast() {
    if (lastMetrics) sync(lastMetrics);
  }

  function setStreamCount(edgeId, count) {
    let edge = edgeById(edgeId);
    let rec = streams.get(edgeId);
    if (rec && rec.leaveTimer) {
      clearTimeout(rec.leaveTimer);
      rec.leaveTimer = 0;
    }
    if (!edge || !edge.enabled) {
      if (rec) {
        rec.halo.remove();
        rec.core.remove();
        streams.delete(edgeId);
      }
      return;
    }
    if (!count) {
      if (!rec || rec.count === 0) return;
      rec.count = 0;
      // 流带退场 240ms 收束
      rec.halo.classList.add("leaving");
      rec.core.classList.add("leaving");
      rec.leaveTimer = setTimeout(() => {
        const cur = streams.get(edgeId);
        if (!cur || cur.count !== 0) return;
        cur.halo.remove();
        cur.core.remove();
        streams.delete(edgeId);
      }, 240);
      return;
    }
    if (!rec) {
      const layer = streamLayer();
      if (!layer) return;
      const halo = svgEl("path", "stream-halo");
      const core = svgEl("path", "stream-core");
      const col = edge.color || PCOLOR[edge.protocol];
      halo.style.setProperty("--pc", col);
      core.style.setProperty("--pc", col);
      halo.dataset.edge = edgeId;
      core.dataset.edge = edgeId;
      layer.appendChild(halo);
      layer.appendChild(core);
      rec = { halo, core, count: 0, leaveTimer: 0 };
      streams.set(edgeId, rec);
    }
    rec.halo.classList.remove("leaving");
    rec.core.classList.remove("leaving");
    const col = edge.color || PCOLOR[edge.protocol];
    rec.halo.style.setProperty("--pc", col);
    rec.core.style.setProperty("--pc", col);
    rec.halo.dataset.edge = edgeId;
    rec.core.dataset.edge = edgeId;
    rec.halo.setAttribute("d", edge.d);
    rec.core.setAttribute("d", edge.d);
    rec.count = count;
    rec.halo.style.opacity = String(Math.min(0.5, 0.16 + count * 0.08));
    rec.core.style.opacity = String(Math.min(1, 0.72 + count * 0.08));
    rec.core.style.strokeWidth = String(Math.min(4.2, 2.4 + count * 0.4));
  }

  function pointAt(edge, dist) {
    const p = edge.path;
    if (!p) return null;
    let len = 0;
    try {
      len = p.getTotalLength();
    } catch (e) {
      return null;
    }
    if (!len || !isFinite(len)) return null;
    const d = Math.max(0, Math.min(len, dist));
    try {
      return p.getPointAtLength(d);
    } catch (e) {
      return null;
    }
  }
  function pathLen(edge) {
    try {
      return edge.path && edge.path.getTotalLength ? edge.path.getTotalLength() : 0;
    } catch (e) {
      return 0;
    }
  }

  function makeDot(cls, edge) {
    const node = svgEl("circle", cls);
    node.setAttribute("r", String(cls === "dot-req" ? REQ_SIZE : RET_SIZE));
    node.style.setProperty("--pc", edge.color || PCOLOR[edge.protocol]);
    node.dataset.edge = edge.id;
    const layer = dotLayer();
    if (!layer) return null;
    layer.appendChild(node);
    return node;
  }

  function spawnDot(edgeId, kind, chain) {
    if (!allowed()) return null;
    if (dots.length >= MAX_TOTAL_DOTS) return null;
    const edge = edgeById(edgeId);
    if (!edge || !edge.path || !edge.enabled) return null;
    if (kind === "ret" && countDots(edgeId, "ret") >= MAX_PER_EDGE_RET) return null;
    const len = pathLen(edge);
    if (!len) return null;
    const startDist = kind === "req" ? len - 6 : 2;
    // 同线最小间距 36px，避免光点叠在一起
    if (
      dots.some(
        (d) =>
          d.state === "active" &&
          d.edgeId === edgeId &&
          d.kind === kind &&
          Math.abs(d.dist - startDist) < MIN_GAP
      )
    ) {
      return null;
    }
    const node = makeDot(kind === "req" ? "dot-req" : "dot-ret", edge);
    if (!node) return null;
    const d = {
      node,
      kind,
      edgeId,
      edge,
      len,
      dist: startDist,
      speed: (kind === "req" ? SPEED * 0.9 : SPEED) * speedMul,
      state: "active",
      fade: 0,
      chain: chain ? chain.slice() : null,
    };
    dots.push(d);
    ensureRun();
    return d;
  }

  function spawnReturnChain(proto, upstreamId, keyId) {
    const upId = `up:${proto}:${upstreamId}`;
    const downId = keyId ? `down:${proto}:${keyId}` : "";
    if (!edgeById(upId)) return;
    spawnDot(upId, "ret", downId && edgeById(downId) ? [downId] : null);
  }

  function countDots(edgeId, kind) {
    return dots.filter((d) => d.state === "active" && d.edgeId === edgeId && d.kind === kind).length;
  }

  function sync(metrics) {
    lastMetrics = metrics || null;
    if (!lastMetrics) return;
    if (!allowed()) return;
    const upM = lastMetrics.upstreams || {};
    const cp = lastMetrics.clients_proto || {};
    reqTargets = new Map();
    edgeMap.forEach((e) => {
      if (e.kind === "up") {
        const u = upM[e.owner] || {};
        const req = Math.min(MAX_PER_EDGE_REQ, Math.round(u.inflight || 0));
        reqTargets.set(e.id, req);
        setStreamCount(e.id, Math.min(4, Math.round(u.streaming || 0)));
      } else {
        const c = (cp[e.protocol] || {})[e.owner] || {};
        const req = Math.min(MAX_PER_EDGE_REQ, Math.round(c.waiting || 0));
        reqTargets.set(e.id, req);
        setStreamCount(e.id, Math.min(4, Math.round(c.streaming || 0)));
      }
    });
    // 清理已不存在的边流带
    for (const id of [...streams.keys()]) {
      if (!edgeMap.has(id)) setStreamCount(id, 0);
    }
    // 请求点：不足补，超出淡出
    reqTargets.forEach((target, edgeId) => {
      const have = countDots(edgeId, "req");
      if (have < target) {
        for (let i = have; i < target; i++) spawnDot(edgeId, "req");
      } else if (have > target) {
        const extra = dots.filter((d) => d.state === "active" && d.edgeId === edgeId && d.kind === "req");
        extra.slice(0, have - target).forEach((d) => {
          d.state = "fading";
          d.fade = 0;
        });
      }
    });
    ensureRun();
  }

  function pulse(edgeId, kind, atEnd) {
    if (!allowed()) return;
    const edge = edgeById(edgeId);
    if (!edge) return;
    // 全图闪烁预算：不高于 3 次/秒
    const now = Date.now();
    pulseTs = pulseTs.filter((t) => now - t < 1000);
    if (pulseTs.length >= MAX_PULSES_PER_SEC) return;
    pulseTs.push(now);
    const len = pathLen(edge);
    const pt = pointAt(edge, atEnd ? len : 0);
    if (!pt) return;
    const node = svgEl("circle", kind === "cancel" ? "pulse-cancel" : "pulse-fail");
    node.setAttribute("cx", String(pt.x));
    node.setAttribute("cy", String(pt.y));
    node.setAttribute("r", "6");
    node.setAttribute("opacity", "0.9");
    const layer = dotLayer();
    if (!layer) return;
    layer.appendChild(node);
    pulses.push({ node, elapsed: 0, r0: 6 });
    ensureRun();
  }

  // 失败线：脉冲后 200ms 转虚线压暗，并保持到该通道成功恢复
  function markBad(edgeId) {
    const edge = edgeById(edgeId);
    if (!edge || !edge.path) return;
    badEdges.add(edgeId);
    edge.bad = true;
    edge.path.setAttribute("class", wireClass(edge) + " flash");
    clearTimeout(badTimers.get(edgeId));
    badTimers.set(
      edgeId,
      setTimeout(() => {
        const cur = edgeById(edgeId);
        if (cur) cur.path.setAttribute("class", wireClass(cur));
      }, 200)
    );
  }
  function clearBad(edgeId) {
    if (!edgeId) return;
    badEdges.delete(edgeId);
    clearTimeout(badTimers.get(edgeId));
    badTimers.delete(edgeId);
    const cur = edgeById(edgeId);
    if (cur) {
      cur.bad = false;
      cur.path.setAttribute("class", wireClass(cur));
    }
  }

  function reasonText(e) {
    const nm = upNameOf(e.upstream);
    const r = String(e.reason || "");
    if (e.kind === "fail") {
      if (r.startsWith("http_")) {
        const code = r.slice(5);
        return { text: `${code} · ${nm || "上游"} 失败`, cls: "warn" };
      }
      if (r === "no_upstream") return { text: "无可用上游 · 502", cls: "bad" };
      if (r === "all_upstreams_failed") return { text: "全池不可用 · 502", cls: "bad" };
      if (r === "route") return { text: "未找到路由 · 404", cls: "warn" };
      if (r === "precommit_timeout") return { text: `首包超时 · ${nm || "上游"}`, cls: "warn" };
      if (r === "connect_fail") return { text: `连接失败 · ${nm || "上游"}`, cls: "warn" };
      return { text: `失败 · ${nm || "上游"}`, cls: "warn" };
    }
    if (e.kind === "switch") {
      const codeMap = {
        upstream_429: "429",
        upstream_5xx: "5xx",
        upstream_4xx: "4xx",
        model_not_found: "无此模型",
        upstream_error: "失败",
        upstream_unavailable: "失败",
      };
      const code = r.startsWith("http_")
        ? r.slice(5)
        : r === "precommit_timeout"
        ? "超时"
        : r === "connect_fail"
        ? "连接失败"
        : r === "precommit_read_fail"
        ? "读首包失败"
        : codeMap[r] || r;
      const target = upNameOf(e.to) || "下一通道";
      const sec = e.ms != null ? ` · ${(Number(e.ms) / 1000).toFixed(2)}s` : "";
      return { text: `${code} → 切至 ${target}${sec}`, cls: "warn" };
    }
    if (e.kind === "cancel") return { text: "客户端取消 · 收束", cls: "warn" };
    return null;
  }

  function events(evs) {
    (evs || []).forEach((e) => {
      const proto = e.protocol || "";
      if (!PROTOCOLS.includes(proto)) return;
      // 更新「当前命中」（上游口 / 下游口分别按事件携带）
      if (e.upstream) setActive(proto, e.upstream, e.client !== undefined ? e.client : undefined);
      else if (e.client) setActive(proto, undefined, e.client);
      const upEdge = e.upstream ? `up:${proto}:${e.upstream}` : "";
      const downEdge = e.client ? `down:${proto}:${e.client}` : "";
      if (e.kind === "fail") {
        if (upEdge) {
          pulse(upEdge, "fail", false); // 失败只打上游口（路径起点）
          markBad(upEdge);
        }
        const t = reasonText(e);
        if (t) annotate(proto, t.text, t.cls);
      } else if (e.kind === "switch") {
        if (e.upstream) {
          const prev = switchCountByUp[e.upstream];
          const n = prev && Date.now() - prev.ts < 300000 ? prev.n + 1 : 1;
          switchCountByUp[e.upstream] = { n, ts: Date.now() };
        }
        const t = reasonText(e);
        if (t) annotate(proto, t.text, "warn");
      } else if (e.kind === "cancel") {
        if (downEdge) pulse(downEdge, "cancel", true); // 取消只打 key 口（路径终点）
        const t = reasonText(e);
        if (t) annotate(proto, t.text, "warn");
      } else if (e.kind === "done") {
        if (upEdge) clearBad(upEdge);
        // 非流式完成：亮回传光点沿上游→闸室→key 口走一次
        if (e.reason === "response" && upEdge) spawnReturnChain(proto, e.upstream, e.client);
        if (e.reason === "response") {
          const ms = e.ms != null ? `${Math.round(Number(e.ms))}ms` : "完成";
          flowNote(proto, `POST ${PPATH[proto]} · ${ms}`, "info");
        }
      } else if (e.kind === "stream") {
        if (upEdge) clearBad(upEdge);
        flowNote(proto, `POST ${PPATH[proto]} · 流式回传`, "info");
      }
    });
  }

  function tick(now) {
    rafId = 0;
    if (!allowed()) return;
    if (lastT === null) lastT = now;
    const dt = Math.min(50, now - lastT);
    lastT = now;
    let active = false;

    for (let i = dots.length - 1; i >= 0; i--) {
      const d = dots[i];
      const edge = edgeById(d.edgeId);
      if (!edge || !edge.enabled || !edge.path) {
        d.node.remove();
        dots.splice(i, 1);
        continue;
      }
      if (d.state === "active") {
        active = true;
        d.edge = edge;
        if (d.kind === "req") {
          d.dist -= (d.speed * dt) / 1000;
          if (d.dist <= 2) {
            if (d.chain && d.chain.length) {
              const nextId = d.chain.shift();
              const nextEdge = edgeById(nextId);
              if (nextEdge && nextEdge.enabled && nextEdge.path) {
                d.edgeId = nextId;
                d.edge = nextEdge;
                d.len = pathLen(nextEdge);
                d.dist = d.len - 6;
                const pt0 = pointAt(d.edge, d.dist);
                if (pt0) {
                  d.node.setAttribute("cx", String(pt0.x));
                  d.node.setAttribute("cy", String(pt0.y));
                }
                continue;
              }
            }
            d.node.remove();
            dots.splice(i, 1);
            continue;
          }
        } else {
          d.dist += (d.speed * dt) / 1000;
          if (d.dist >= d.len - 2) {
            if (d.chain && d.chain.length) {
              const nextId = d.chain.shift();
              const nextEdge = edgeById(nextId);
              if (nextEdge && nextEdge.enabled && nextEdge.path) {
                d.edgeId = nextId;
                d.edge = nextEdge;
                d.len = pathLen(nextEdge);
                d.dist = 2;
                continue;
              }
            }
            d.state = "fading";
            d.fade = 0;
          }
        }
        const pt = pointAt(d.edge, d.dist);
        if (pt) {
          d.node.setAttribute("cx", String(pt.x));
          d.node.setAttribute("cy", String(pt.y));
        }
      } else if (d.state === "fading") {
        active = true;
        d.fade += dt;
        const p = Math.min(1, d.fade / 120);
        d.node.setAttribute("opacity", String(0.95 * (1 - p)));
        if (p >= 1) {
          d.node.remove();
          dots.splice(i, 1);
        }
      }
    }

    for (let i = pulses.length - 1; i >= 0; i--) {
      const pu = pulses[i];
      active = true;
      pu.elapsed += dt;
      const p = Math.min(1, pu.elapsed / 350);
      pu.node.setAttribute("r", String(pu.r0 * (1 + p * 1.6)));
      pu.node.setAttribute("opacity", String(0.9 * (1 - p)));
      if (p >= 1) {
        pu.node.remove();
        pulses.splice(i, 1);
      }
    }

    if (active) {
      rafId = requestAnimationFrame(tick);
    } else {
      lastT = null;
    }
  }

  function ensureRun() {
    if (!allowed()) return;
    if (!rafId) {
      lastT = null;
      rafId = requestAnimationFrame(tick);
    }
  }

  function stopDynamics() {
    dots.forEach((d) => d.node.remove());
    dots = [];
    pulses.forEach((p) => p.node.remove());
    pulses = [];
    streams.forEach((rec) => {
      clearTimeout(rec.leaveTimer);
      rec.halo.remove();
      rec.core.remove();
    });
    streams.clear();
    if (rafId) cancelAnimationFrame(rafId);
    rafId = 0;
    lastT = null;
  }

  function setEnabled(on) {
    enabled = !!on;
    if (!enabled) {
      stopDynamics();
    } else {
      syncStreamsFromLast();
      ensureRun();
    }
  }

  // 系统 prefers-reduced-motion 或页面显隐切换时同步动效运行状态
  function refreshMotion() {
    if (!allowed()) {
      stopDynamics();
    } else {
      syncStreamsFromLast();
      ensureRun();
    }
  }

  if (motionQuery.addEventListener) {
    motionQuery.addEventListener("change", () => refreshMotion());
  }

  function setSpeed(v) {
    speedMul = Math.max(0.25, Math.min(3, Number(v) || 1));
    dots.forEach((d) => {
      d.speed = (d.kind === "req" ? SPEED * 0.9 : SPEED) * speedMul;
    });
  }

  // 无指标/无流量时的装饰兜底：先选协议泳道，再选可用通道与允许的 key，沿完整路径播放一次
  function idleDecor() {
    if (!allowed() || document.hidden) return;
    if (dots.length || pulses.length) return;
    const m = lastMetrics || {};
    const gw = m.gateway || {};
    if ((gw.inflight || 0) > 0) return;
    const ep = enabledProtocols();
    if (!ep.length) return;
    const proto = ep[Math.floor(Math.random() * ep.length)];
    const ups = upstreamsOf(proto).filter((u) => u.enabled && u.health !== "down");
    const keys = keysOf(proto);
    if (!ups.length || !keys.length) return;
    const up = ups[Math.floor(Math.random() * ups.length)];
    const k = keys[Math.floor(Math.random() * keys.length)];
    const upEdge = `up:${proto}:${up.id}`;
    const downEdge = `down:${proto}:${k.id}`;
    if (!edgeById(upEdge) || !edgeById(downEdge)) return;
    if (spawnDot(downEdge, "req", [upEdge])) {
      setTimeout(() => {
        if (allowed() && !document.hidden) spawnReturnChain(proto, up.id, k.id);
      }, 1100);
    }
  }
  setInterval(idleDecor, 4200);

  return {
    sync,
    events,
    syncStreamsFromLast,
    setEnabled,
    refreshMotion,
    setSpeed,
    annotate,
    ensureRun,
    clearBad,
    badEdges,
  };
})();

async function loadFlow() {
  if (flowLoading || document.hidden) return;
  flowLoading = true;
  try {
    const res = await api("/api/flow?since=" + flowSeen);
    STATE.metrics = res.metrics;
    const lastSeq = Number(res.last_seq) || 0;
    if (lastSeq < flowSeen) {
      flowSeen = 0;
      flowReady = false;
    }
    if (flowReady) flow.events(res.events);
    flowSeen = Math.max(flowSeen, lastSeq);
    flowReady = true;
    flow.sync(res.metrics);
    renderHud();
  } catch (e) {
    // 保持游标，下次继续
  } finally {
    flowLoading = false;
  }
}

// 页面从隐藏切回时：静默推进事件游标，不补播积压的动效
async function catchUpFlowSilently() {
  try {
    const res = await api("/api/flow?since=0");
    flowSeen = Math.max(flowSeen, Number(res.last_seq) || 0);
    STATE.metrics = res.metrics;
    flowReady = true;
    flow.sync(res.metrics);
    renderHud();
  } catch (e) {
    flowReady = true;
  }
}

// ---------- 启动与绑定 ----------

let flowSeen = 0;
let flowReady = false;
let flowLoading = false;

function applyAnimSpeed(v) {
  const mul = Math.max(0.25, Math.min(3, Number(v) || 1));
  document.documentElement.style.setProperty("--anim-speed", String(mul));
  flow.setSpeed(mul);
}
function applyAnim(on) {
  document.body.classList.toggle("anim-off", !on);
  flow.setEnabled(on);
}

$("#openGlobal").onclick = () => selectObject("global", "global");
$("#refresh").onclick = () => loadState();
$("#closeDrawer").onclick = async () => {
  if (!(await guard())) return;
  closeDrawer();
};
$("#copyAddr").onclick = () => {
  const s = STATE.settings || {};
  const url = `http://${s.listen_host || "127.0.0.1"}:${s.listen_port || 10110}/v1/`;
  navigator.clipboard.writeText(url).catch(() => {});
  $("#copyAddr").textContent = "已复制";
  setTimeout(() => ($("#copyAddr").textContent = "复制地址"), 1200);
};
$("#logClear").onclick = () => ($("#logBody").innerHTML = "");
$("#logFilters").addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-proto]");
  if (!b) return;
  logFilter = b.dataset.proto;
  $$("#logFilters .chip").forEach((c) => c.classList.toggle("on", c === b));
  $$("#logBody > div").forEach((line) => {
    line.classList.toggle("hidden-line", logFilter !== "all" && line.dataset.proto !== logFilter);
  });
});
$("#logBody").addEventListener("scroll", (ev) => {
  const b = ev.target;
  if (b.scrollTop + b.clientHeight < b.scrollHeight - 8) $("#logFollow").checked = false;
});
$("#stage").addEventListener("click", (ev) => {
  if (ev.target && !ev.target.isConnected) return;
  if (ev.target.closest(".card, .chamber, .lane-head, .dirty-bar, .legend, .lane-slots, #wireTip")) return;
  deselect();
});
window.addEventListener("keydown", async (ev) => {
  if (ev.key !== "Escape") return;
  if (poolMenu) {
    poolMenu.remove();
    poolMenu = null;
    return;
  }
  if (!(await guard())) return;
  selected = null;
  draft = null;
  renderLanes();
  renderDrawer();
});
window.addEventListener("resize", () => requestAnimationFrame(layoutWires));

// 上游右边缘拖动把手：左右拖动统一改 --up-w（所有泳道一起动），双击恢复默认
(() => {
  let drag = null;
  let raf = 0;
  const schedule = () => {
    if (raf) return;
    raf = requestAnimationFrame(() => {
      raf = 0;
      layoutWires();
    });
  };
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  document.addEventListener("pointerdown", (ev) => {
    const resizer = ev.target && ev.target.closest ? ev.target.closest(".up-resizer") : null;
    if (!resizer || (ev.button !== undefined && ev.button !== 0)) return;
    const stack = document.querySelector("#lanes .lanes-stack");
    const pool = document.querySelector("#lanes .lane .pool-up");
    const bounds = upColBounds();
    if (!stack || !pool || !bounds) return;
    ev.preventDefault();
    ev.stopPropagation();
    drag = {
      resizer, stack, bounds,
      startX: ev.clientX,
      startW: pool.getBoundingClientRect().width,
      moved: false,
    };
    resizer.classList.add("dragging");
    document.body.classList.add("col-resizing");
    try { resizer.setPointerCapture(ev.pointerId); } catch (_) {}
  });
  document.addEventListener("pointermove", (ev) => {
    if (!drag) return;
    const dx = ev.clientX - drag.startX;
    if (Math.abs(dx) > 1) drag.moved = true;
    const w = Math.round(clamp(drag.startW + dx, drag.bounds.minW, drag.bounds.maxW));
    upColPref = w;
    drag.stack.style.setProperty("--up-w", w + "px");
    schedule();
  });
  const endDrag = (ev) => {
    if (!drag) return;
    const d = drag;
    drag = null;
    d.resizer.classList.remove("dragging");
    document.body.classList.remove("col-resizing");
    try { d.resizer.releasePointerCapture(ev.pointerId); } catch (_) {}
    if (d.moved) {
      try { localStorage.setItem("ha.upColW", String(upColPref)); } catch (_) {}
    }
    schedule();
  };
  document.addEventListener("pointerup", endDrag);
  document.addEventListener("pointercancel", endDrag);
  document.addEventListener("dblclick", (ev) => {
    const resizer = ev.target && ev.target.closest ? ev.target.closest(".up-resizer") : null;
    if (!resizer) return;
    ev.preventDefault();
    upColPref = 0;
    try { localStorage.removeItem("ha.upColW"); } catch (_) {}
    const stack = document.querySelector("#lanes .lanes-stack");
    if (stack) stack.style.removeProperty("--up-w");
    layoutWires();
    toast("已恢复默认宽度");
  });
})();

// 泳道滚动时重算连线坐标
$("#lanes").addEventListener("scroll", () => requestAnimationFrame(layoutWires), { passive: true });

// 悬停联动高亮：鼠标移到通道卡片 / 闸室 → 相关线路、同组通道与区域一起高亮，其余压暗
(() => {
  const lanes = $("#lanes");
  if (!lanes) return;
  const ctxFromTarget = (t) => {
    if (!t || !t.closest) return null;
    const card = t.closest(".card.up, .card.down");
    if (card) {
      if (!card.dataset.id || card.classList.contains("add")) return null;
      if (card.classList.contains("up")) {
        const u = (STATE.upstreams || []).find((x) => x.id === card.dataset.id);
        return u ? { kind: "up", gk: groupKeyOf(u) } : null;
      }
      return { kind: "key", id: card.dataset.id };
    }
    const ch = t.closest(".chamber");
    if (ch && ch.dataset.proto) return { kind: "proto", proto: ch.dataset.proto };
    return null;
  };
  const sameTarget = (a, b) => {
    if (!a || !b || !a.closest || !b.closest) return false;
    const ca = a.closest(".card.up, .card.down, .chamber");
    const cb = b.closest(".card.up, .card.down, .chamber");
    return !!ca && ca === cb;
  };
  lanes.addEventListener("pointerover", (ev) => {
    const ctx = ctxFromTarget(ev.target);
    if (ctx) setHoverHL(ctx);
  });
  lanes.addEventListener("pointerout", (ev) => {
    if (!ctxFromTarget(ev.target)) return;
    const to = ev.relatedTarget;
    if (sameTarget(ev.target, to)) return;
    if (to && to.closest && to.closest(".wire, .link-contact")) return; // 交给线条接管
    setHoverHL(null);
  });
})();

// 上下分隔条
(() => {
  const sp = $("#splitter");
  if (!sp) return;
  const MIN_STAGE = 300;
  function maxLogH() {
    return Math.max(80, window.innerHeight - 80 - sp.offsetHeight - MIN_STAGE);
  }
  function setLogH(h) {
    const v = Math.round(Math.max(80, Math.min(h, maxLogH())));
    document.documentElement.style.setProperty("--log-h", v + "px");
    localStorage.setItem("ha.logH", String(v));
    return v;
  }
  const saved = localStorage.getItem("ha.logH");
  if (saved) setLogH(Number(saved));
  let dragging = false;
  sp.addEventListener("pointerdown", (e) => {
    dragging = true;
    sp.classList.add("dragging");
    try { sp.setPointerCapture(e.pointerId); } catch (err) {}
    e.preventDefault();
  });
  sp.addEventListener("pointermove", (e) => {
    if (!dragging) return;
    const rect = $("#logpane").getBoundingClientRect();
    setLogH(rect.bottom - e.clientY);
    requestAnimationFrame(layoutWires);
  });
  const stop = (e) => {
    if (!dragging) return;
    dragging = false;
    sp.classList.remove("dragging");
    try { sp.releasePointerCapture(e.pointerId); } catch (err) {}
    requestAnimationFrame(layoutWires);
  };
  sp.addEventListener("pointerup", stop);
  sp.addEventListener("pointercancel", stop);
})();

const animToggle = $("#animToggle");
const animSpeed = $("#animSpeed");
animSpeed.value = localStorage.getItem("ha.animSpeed") || "1";
applyAnimSpeed(animSpeed.value);
animSpeed.oninput = () => {
  localStorage.setItem("ha.animSpeed", animSpeed.value);
  applyAnimSpeed(animSpeed.value);
};
animToggle.checked = localStorage.getItem("ha.anim") !== "0";
animToggle.onchange = () => {
  localStorage.setItem("ha.anim", animToggle.checked ? "1" : "0");
  applyAnim(animToggle.checked);
  pushLog("info", "动画已" + (animToggle.checked ? "开启" : "关闭"));
};

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    flow.refreshMotion();
    return;
  }
  flowReady = false;
  catchUpFlowSilently().finally(() => {
    loadState();
    loadEvents();
    flow.refreshMotion();
  });
});

applyAnim(animToggle.checked);
loadFlow();
loadState();
setInterval(loadState, 2000);
setInterval(loadEvents, 2000);
setInterval(loadFlow, 500);
