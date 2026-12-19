# HA Gateway 多协议并行与拓扑交互设计稿

状态：已实现（2026-12-18）；二期驾驶舱修复（P0/P1/P2）已落地，见 §10
关联：[HA-GATEWAY-SPEC.md](HA-GATEWAY-SPEC.md)
范围：三协议并行隔离、左右分区拓扑、上游/下游通道归属、同源联系线、动效与标注、每泳道路由模式

> 实现落地：后端 `models.py` / `storage.py` / `urlnorm.py` / `failover.py` / `metrics.py` / `server.py` / `app.py` / `webui.py`，管理页 `web/index.html` / `web/style.css` / `web/app.js` 整体重写为三泳道驾驶舱；回归用例见 `tests/test_multiprotocol.py`（三协议并行隔离、未启用 404、未授权 403、双头鉴权与冲突、上游鉴权头改写、`/v1/models` 单泳道归属与缓存兜底、按泳道锁定/排除、同源归组与通道勾选）。旧 Tk 面板 `ha_gateway/ui.py` 已删除。

---

## 1. 目标与原则

1. 一个监听端口（默认 10110）、一个进程，同时运行 openai-responses / openai-chat / anthropic 三种协议，互不交叉。
2. 协议是页面里的“泳道”，不是全局选项。每条泳道拥有独立的上游池、路由模式、健康状态、会话粘性、模型清单与统计。
3. 上游在左、下游在右、网关居中；三条横向协议泳道贯穿左右。
4. 一把 key 在每个通道上各有一个口。新增/编辑上游或下游 key 时，用 checkbox 选择可对接的通道。
5. 相同端址根 + 相同 key 的多个协议口用中性虚线联系线归组；联系线只表达“同一凭据”，不参与流量，不传播路由状态。
6. UI 以线条、流动和动态标注为主角，卡片是锚点；正常时安静，异常时只闪一次。
7. 健康/故障状态不再占用协议色：协议色只表示“属于哪一路”，健康用线型、明暗、线宽、徽标表示。

默认泳道顺序（从上到下固定）：responses、chat、anthropic。

协议色（仅用于协议归属）：

| 协议 | 路径 | 色 |
|---|---|---|
| openai-responses | POST /v1/responses | 蓝色 |
| openai-chat | POST /v1/chat/completions | 青色 |
| anthropic | POST /v1/messages | 紫色 |

---

## 2. 并行与隔离约定

### 2.1 设置与数据

- `Settings.protocols: list[str]` 保存已勾选的协议集合；旧字段 `Settings.protocol` 保留为主协议，用于兼容与旧接口默认值。
- 老库没有 `protocols` 时默认 `[protocol]`，无需迁移。
- 每条上游记录仍归属单一协议（`Upstream.protocol` 即所属泳道）。同一凭据支持多协议时，表现为同一凭据组下的多条协议口记录；每个口的健康、冷却、模型清单、粘性、统计独立。
- 下游 key 增加 `allowed_protocols: list[str]`；升级时现有 key 默认勾选全部三路，保持原有“一把 key 通用”行为；新建 key 也默认勾选三路，可手动取消。
- 上游编辑表单不提供“修改所属协议”下拉；协议由所在泳道决定。新增或编辑凭据时的通道 checkbox 负责创建/启用/停用该凭据在各泳道的协议口。

### 2.2 路由

- 新增 `detect_protocol(method, path)`：依次扫描三张 endpoint registry，按路径精确匹配，禁止前缀通配。
- 到达请求所属协议未在 `Settings.protocols` 中启用：返回 404，不尝试其它协议。
- 已启用但该协议泳道没有启用且可用的上游：返回 502 `no_upstream`，绝不拿其他协议的通道顶替。
- 候选池必须按 `Upstream.protocol == 当前请求协议` 过滤；不得再使用全量 `list_upstreams()`。
- 协议间隔离项：session key（现有 hash 材料改为传入本次请求协议）、健康状态、模型缺席缓存、粘性映射、响应路由、路由锁/排除、统计与日志标签。
- 故障转移只在同一泳道内进行。
- `manual_probe`、上游 URL 规整、模型拉取、`_handle_models` 全部读取上游自己的 `protocol`，不读全局主协议。

### 2.3 未启用泳道

- 仍可进入、查看、增删改上游、预先配置；整条泳道压暗，显示 `未启用 · 404 · 不影响其他泳道`。
- 启用/停用实时生效，无需重启；只有监听地址与端口需要重启。

### 2.4 `GET /v1/models` 的协议归属

- `GET /v1/models` 是三条协议共用的路径，**不按 `/v1` 归组、不合并三协议模型清单**。同源归组只用于凭据识别与联系线，不参与请求路由。
- 下游拿到的模型列表没有字段标明所属协议；合并三路清单会让客户端选中只在另一条泳道存在的模型。保持现有原则：选中哪条泳道，就返回该泳道当前通道的真实清单；上游不支持时只使用该泳道的本地缓存兜底，绝不使用三路并集。
- 判定顺序：
  1. 请求带 `anthropic-version` 头，或只带 `x-api-key` 不带 `Authorization: Bearer` → 归 anthropic 泳道。
  2. 否则归 OpenAI 家族，在“已启用 ∩ 该下游 key 允许”的 `openai-responses / openai-chat` 中选：
     - 只有一个可用 → 使用它；
     - 两个都可用 → 若主协议 `Settings.protocol` 属于其中之一则用主协议；否则优先 `openai-chat`，再退 `openai-responses`。
  3. 选中的协议未启用返回 404；下游 key 未授权该协议返回 403；没有任何可服务泳道返回 502 `models_unavailable`。
- 选中泳道后：按 `Upstream.protocol == 选中协议` 过滤候选池，使用该协议的上游鉴权头发请求，模型清单按通道缓存，日志与指标带协议标签。
- 会话键使用选中的协议生成，避免不同协议的模型清单粘性互相污染。

### 2.5 下游鉴权与 `x-api-key`

- 下游鉴权同时接受两种凭据载体：
  - `Authorization: Bearer <key>`
  - `x-api-key: <key>`
- 两者都查同一张下游 key 表与同一套 hash；`allowed_protocols` 照常校验，鉴权头只是凭据载体，不决定协议归属（协议归属仍由路径与 2.4 规则决定；是否允许该协议看 key 的授权集合）。
- 两个头同时存在且值不同：直接 401，不猜测、不回落。只有一个时使用该值。
- `client_key_id` 与 `make_session_key` 必须读取“实际生效的凭据”：Bearer 或 `x-api-key`。会话键材料包含该下游凭据，不能继续只读 `authorization`，否则原生 Anthropic 客户端会丢失会话粘性。
- 对 anthropic 协议的下游错误（401 / 404 / 502 等）使用 Anthropic 形状的错误体：`{"type":"error","error":{"type":"...","message":"..."}}`，便于原生 SDK 解析。

### 2.6 上游鉴权头改写

统一由一个上游鉴权头构造函数生成所有发往上游的请求头，主转发、`/v1/models`、`list_models`、`manual_probe` 及健康探测全部走它，禁止各处继续硬编码 `Bearer`。

- 转发前**始终剥掉下游的 `authorization` 与 `x-api-key`**（当前 `build_headers` 未剥 `x-api-key`，支持后会泄漏下游 `sk_own_*`，必须修复）。
- anthropic 泳道：
  - 设置 `x-api-key: <上游真实 api_key>`；
  - 不下发 `Authorization: Bearer`；
  - `anthropic-version` 客户端带了就透传，没带补默认值（如 `2023-06-01`）；
  - `anthropic-beta` 正常透传。
- openai-responses / openai-chat 泳道：
  - 设置 `Authorization: Bearer <上游真实 api_key>`；
  - 不发送 `x-api-key`。
- 其他逐跳头、`host` 改写与现有规则保持一致。
- 手动探测的路径与请求体由 `upstream.protocol` 决定，不读全局主协议；anthropic 探测也必须带 `x-api-key` 与 `anthropic-version`。
- 暂不提供“上游只认 Bearer 的 Anthropic 兼容中转”专用开关；先按协议默认走标准，后续如确有需要再加上游级鉴权方式选项。

### 2.7 旧 Tk 面板

旧 Tk 面板 `ha_gateway/ui.py` 已确认废弃并**直接删除**：它不在启动链路（`__main__` → `desktop.py` WebView2）和打包配置（`HA-Gateway.spec`）中，无 import、无测试引用。删除后不再存在与之冲突的单选协议下拉。本节不再有待定项。

---

## 3. 同源判定与联系线

### 3.1 端址根

同源判定不看各协议拼完后的完整请求路径，只看端址根。对 `base_url` 依次执行：

1. 去首尾空白；缺失 scheme 时沿用现有默认规则（本机 http、公网 https）；query 与 fragment 丢弃。
2. scheme、host 小写化；默认端口（http:80 / https:443）归并。
3. 路径末尾的斜杠去掉。
4. 从末尾循环剥离“特征段”，直到末尾不是特征段：
   - 版本段：匹配 `^v\d+[a-z0-9._-]*$` 的整段（`v1`、`v1beta`、`v2`、`v1.5` 等）。
   - 接口/供应商标记白名单（不区分大小写）：`openai`、`anthropic`、`messages`、`chat`、`completions`、`responses`、`models`、`count_tokens`、`batches`、`compact`、`embeddings`、`images`、`audio`、`realtime`、`assistants`、`threads`、`files`、`beta`、`compatible-mode`。白名单可继续补充。
5. 剥离后剩下的 `scheme://host[:port]/path` 即端址根。

示例：

| 输入 | 端址根 |
|---|---|
| `https://relay.one/v1beta/openai` | `https://relay.one` |
| `https://relay.one/v1/messages` | `https://relay.one` |
| `https://relay.one/openai/v1/chat/completions` | `https://relay.one` |
| `https://relay.one/api/v1beta/openai` | `https://relay.one/api` |
| `https://relay.one/tenantA/v1` | `https://relay.one/tenantA`（`tenantA` 非特征段，保留） |
| `https://relay.one/tenantB/v1` | `https://relay.one/tenantB`（与 tenantA 不同源） |

约束：白名单之外不主动剥，避免把不同租户或自定义前缀错误合并。端址根只用于同源归组、联系线和凭据联动；每条上游实际请求继续使用其自己的 `base_url` 规范化结果，不用归组根改写运行时地址。

### 3.2 分组键

- 上游分组键：`hash(端址根 + "\0" + api_key)`。前缀相同但 key 不同，不同源；key 相同但前缀不同，不同源。
- 下游分组键：`hash(key)`。下游无网址前缀；同一把下游 key 授权的多个协议口归为一组。
- 上游组与下游组即使 key 字符串相同也互不关联、不画联系线。

### 3.3 联系线表现与联动

- 同源组的多个协议口卡片，用泳道外侧的中性灰虚线括号/联系线连接，标注 `同源同 key` 或 `同一把 key`。
- 联系线不是协议色、不承载流量、不穿过闸室，也不参与动画。
- 编辑同源组内任一卡的端址根或 key：弹确认后联动更新整组，避免三张卡各自漂移。
- 运行状态不联动：健康、冷却、模型清单、粘性、切换计数、锁定、排除都按协议口独立。
- 取消勾选某通道：该协议口退出池子并立即不再接新请求；在途请求跑完；若该泳道最后一个可用上游被取消，该泳道返回 502，不影响其他泳道。

---

## 4. 拓扑布局

### 4.1 总体

- 三条横向泳道，泳道内从左到右：上游凭据卡与端口 → 机壳内的本协议闸室 → 下游 key 卡与端口。
- 机壳是一个共用的网关外壳，内部三个彼此隔断的闸室；三室属于同一进程、同一端口，但室壁不连通。
- 协议之间零连线；任何故障转移线都只能出现在同一闸室、同一颜色、同一泳道内。
- 未启用的泳道整条压暗，但卡片、端口、配置仍可操作。
- 两侧节点对称：上游卡片的端口在右缘，下游 key 卡片的端口在左缘；端口到闸室的水平距离相等，连线只做轻微水平贝塞尔，不交叉、不绕行。

### 4.2 上游侧

- 每个协议口一张卡片：显示 provider/名称、`key …尾号`、健康徽标、可选 `锁`/`排` 徽标。
- 同一凭据组的多张卡在泳道纵向对齐（同源组通常相邻；跨泳道时靠外侧联系线归组）。
- 新增/编辑提供商表单：
  - 字段：名称、Base URL、API Key、Provider、探测模型、可对接通道 checkbox（responses / chat / anthropic）。
  - 勾选某通道：创建或启用该凭据在该泳道的协议口；取消勾选：停用/移除该协议口，按 3.3 的退场规则处理。
  - 新增时默认勾选全部三路，并提供一键清空。
- 每个口一个“口”：端口圆点位于卡片朝向闸室的一侧，颜色为该泳道协议色。未启用或未勾选的协议不画线、不画幽灵线。

### 4.3 下游侧

- 每个下游 key 在每个允许的协议泳道各有一张卡/一个口；卡片显示 label、掩码 key、允许通道数。
- 下游 key 的表单：label、key（新增时生成或粘贴）、允许调用的协议 checkbox（默认全选三路）。
- 取消某协议授权后，该协议口立即从对应泳道移除，后续该 key 对该协议的请求返回 403；在途请求不打断。
- 同一把 key 的多个协议口用内侧/外侧中性虚线归组，标注 `同一把 key`。

### 4.4 全局设置

- 全局 HUD：品牌与运行灯、监听地址、已启用协议数、总 RPS、P50 延迟、5 分钟内切换次数、全局设置入口、动画开关与速度。
- 全局设置放右侧可收起抽屉：监听地址与端口、切换规则、超时、预算、驻留、日志/用量；各泳道头部只放本泳道的路由模式条与入口配置片段。
- 每泳道头部显示入口路径与配置片段（如 `POST /v1/responses`、Codex `wire_api = "responses"`；chat 为 `/v1/chat/completions`；anthropic 为 `/v1/messages` 与对应 SDK 环境变量）。

---

## 5. 动效

### 5.1 双向流

每条泳道的两条腿（左腿：上游口 → 闸室；右腿：闸室 → 下游口）都完整绘制并驱动：

| 层 | 方向 | 含义 | 视觉 |
|---|---|---|---|
| 请求层（淡） | 右 → 左（下游 key → 闸室 → 上游口） | 请求出发、等待首包 | 小光点/短尾迹，直径约 3px，无白描边、无光晕，透明度 0.35–0.45；每腿同时最多 1–2 个，不随并发成倍增 |
| 回传层（亮） | 左 → 右（上游口 → 闸室 → 下游口） | 回传；流式为连续流带 | 流带 2.4–4.2px + 同色光晕；回传光点 5.5px、白色细描边；为视觉主角 |
| 静态底线 | 无 | 空闲/待机 | 协议色细实线，透明度约 0.25–0.35，静止 |

- 层次自下而上：静态底线 → 请求层 → 回传流带层 → 回传光点 → 脉冲与标注。
- 请求层位于回传层之下，不遮挡亮流；靠尺寸、透明度、方向区分，不额外画第二条线。
- 右腿等待数来自 `client × protocol` 的 `waiting`；左腿来自通道 `inflight`。两腿独立，不强求逐球配对。
- 回传光点：流式请求由流带表示；非流式完成时可由上游口发一颗亮光点经闸室返回到对应 key 口并收束。失败或取消不返回亮光点。
- 流带事件：`streaming` 出现即显示，退场按现有收束逻辑收缩；流带颜色取所在边的协议色。
- 底层光点参数沿用：速度约 110px/s（不随延迟变化）、同线最小间距 36px、单边回传球上限 3–4、全图上限 24。

### 5.2 状态与节奏

| 状态 | 左腿（上游 ↔ 闸室） | 右腿（闸室 ↔ 下游口） |
|---|---|---|
| 空闲 | 静态协议色细线，静止 | 同色、同透明度、静止 |
| 请求等待/在途 | 淡请求点自右向左穿过闸室、朝上游口行进；按通道 `inflight` | 淡请求点从 key 口自右向左进入闸室；只按该 key 在本协议的 `waiting`，不再“任意上游活跃则所有 key 点亮” |
| 流式回传 | 亮流带自左向右；宽度随并发 | 同色亮流带自左向右，与左腿同节拍，穿过闸室 |
| 非流式完成 | 亮回传光点从左向右出发 | 亮回传光点到达 key 口后 120ms 收束 |
| 429 / 5xx / 超时 | 淡请求点到达失败上游口后打一次 350ms 小脉冲；该线 200ms 内转虚线压暗；同闸室换同色线重试 | 不闪红；只显示该 key 自己的等待/完成 |
| 客户端取消/断开 | 无回传流 | 右腿近 key 口一次小脉冲并收束 |
| 全池不可用 | 闸室边框告警 + 持久徽标 `无可用上游 · 502` | 停流，端口显示阻塞徽标，不反复闪 |
| 恢复 | 线型恢复 | 徽标 1.2s 淡出，不做庆祝动效 |

### 5.3 闪烁、收束与预算

- 正常流量不闪：禁止逐请求闪白、禁止常驻呼吸闪烁、禁止无限 blink。
- 闪烁只留给状态跃迁：每次跃迁最多 1 个脉冲，持续 350ms；全图不高于 3 次/秒闪烁。
- 收束：单请求完成时光点 120ms 收束；流带退场 240ms；失败脉冲后线转虚线 200ms；事件文字入场 160ms、停留 3s、收束 240ms。
- 数字/文字更新统一 150ms 交叉淡入，不直接跳闪；阈值 2Hz。
- 端口呼吸：仅当前命中通道端口有约 2.4s 慢呼吸光环，只改透明度、不缩放；锁定通道为静态双环。
- 链接/节点悬停与按压反馈 120–160ms。

### 5.4 归因与指标

- 去掉 `updateHeat` 中“下游取上游 OR”的逻辑：某 key 的右腿只能由该 key 本协议的活动点亮，不能因其他上游或其他 key 活跃而亮。
- 失败事件只打真正失败的一侧：上游失败（fail）只脉冲对应上游口/左腿；客户端取消（cancel）只脉冲对应右腿/近 key 口；完成（done）才收束两侧。
- `flowDriver` 按边分别取数：
  - 边 id：`up:{protocol}:{upstreamId}`、`down:{protocol}:{keyId}`。
  - 上游指标按通道；下游指标必须按 `protocol × client key` 统计。后端 `/api/flow` 的 `clients` 需补协议维度；缺失时该右腿保持静止，不把三路混在一起亮。
- 装饰兜底（无指标时）：先选协议泳道，再选该泳道允许的 key 与可用通道，沿完整路径一次性播放；不再随机拼接两条不相干的线。
- 小球方向统一按路径源→目标定义，路径按行进方向生成，不靠 `dir` 反转。

---

## 6. 标注

### 6.1 分层

| 层级 | 内容 | 位置与寿命 |
|---|---|---|
| L0 结构标注 | 泳道名、闸室名、上游卡名称/`key …尾号`、下游 `sk-… / 允许 N 通道`、入口路径 | 常驻，11–12px，静止不动 |
| L1 状态徽标 | `当前`、`降`、`冷却 12s`、`锁定`、`排除`、`排空`、`切 1` | 贴端口或卡片角；随状态出现，状态解除才消失 |
| L2 事件标注 | `429 → 切至 relay.one · 0.42s`、`无可用上游 · 502` | 挂闸室旁固定槽位；160ms 滑入、停留 3s、240ms 收成 L1 徽标 |
| 流动标注 | `POST /v1/responses · 480ms` | 固定槽位，不跟光点移动；最多 2Hz 更新，空闲 1.5s 隐藏 |

### 6.2 位置与防碰撞

- 每条泳道同一时刻最多 1 条 L2 事件标注、1 条流动标注；新事件顶替旧事件，必要时排队。
- 三条泳道的临时标注上下错开约 200ms 入场，固定在互不重叠的槽位，不遮卡片与端口。
- 仅悬停某条线/光点时显示该请求详情；点击节点或线打开右侧抽屉。
- 事件标注文案使用短句与数字，例：
  - 切换：`429 → 切至 relay.one · 0.42s`
  - 冷却：`冷却 12s`
  - 锁定：`已锁定 · relay.one`
  - 排除：`已排除 1`
  - 全池不可用：`无可用上游 · 502`
  - 未启用：`未启用 · 404`

### 6.3 颜色纪律

- 协议三色只用于轨道、端口、闸室名色条和卡片协议标识；不把整条线改成告警色反复闪。
- 异常用琥珀细边、虚线、一次性脉冲和文字徽标表达；红色仅用于持久不可用徽标。
- 联系线为中性灰虚线，不是第四种协议色。

### 6.4 可读性与降级

- 关闭顶栏「动画」或系统 `prefers-reduced-motion: reduce`：停止请求点、回传点、呼吸、流带、流动虚线与收束动画；保留静态亮线、暗线、徽标与事件文字（文字仍出现，只是不做动画）。
- 页面隐藏时暂停动画与计时；切回后不补播积压事件，避免突然一阵闪烁。
- 流式与非流式同时发生时，流带优先级高于回传球，回传球仅在非流式完成事件时播放。

---

## 7. 锁定 / 排除 / 自动

### 7.1 状态存储与作用域

- 按协议独立存储：
  - `forced_upstream_by_protocol[protocol]`：每条泳道最多锁一个上游口。
  - `excluded_upstreams_by_protocol[protocol]`：每条泳道一份排除名单。
- 旧数据迁移：原 `forced_upstream_id`、`excluded_upstream_ids` 按对应上游所属协议归位；旧接口若未带协议，按上游 id 推导协议。
- 路由状态按协议口生效，不沿同源联系线传播。
- 同一泳道内沿用现有规则：
  - 锁定与排除互斥：锁定某口时自动把该口从本泳道排除名单摘除；排除当前被锁的口时自动解除本泳道锁定。
  - 锁定 X：X 健康且可用时优先；X 不可用、模型缺席或降级时，仍回退到本泳道其他未被排除的通道；不硬留在故障通道。
  - 排除 N：不参与新请求的自动路由，仍持续探测健康；在途请求跑完，残留在途流量以小字 `排空` 和虚线表示，不伪装成正常流量。
  - 自动：本泳道无锁定且无排除；健康优先 + 会话粘性 + 轮转 + 同泳道故障转移。
- 旧行为保留：有锁定或排除时，模式条同时显示，例如 `锁定 relay.one · 另排除 1`；不能只显示锁定而隐藏排除数。

### 7.2 UI

- 每条泳道头部一个模式条：`自动` / `锁定 · relay.one` / `排除 1`；点击打开本泳道路由菜单或直接提供「恢复自动」按钮。
- 显式「自动」按钮：清空本泳道锁定与全部排除，回到纯自动；只影响当前泳道。
- 上游卡片与抽屉保留旧按钮与文案：
  - `锁定此通道` ↔ `恢复自动`
  - `排除此通道` ↔ `取消排除`
- 卡片徽标：`锁`、`排`；线型：锁定加粗实线 + 静态双环，排除点线压暗静止，排空同色虚线 + `排空`，自动无额外装饰。
- 新增上游时（尚未创建协议口）不显示锁定/排除按钮；创建后在对应泳道卡片与抽屉中操作。
- 抽屉中的状态文案保留：`路由　已锁定此通道` / `已排除（不参与自动路由）` / `参与自动路由`，并注明所属协议泳道。

---

## 8. 实施顺序建议

1. 后端隔离：`Settings.protocols`、路径识别、`/v1/models` 协议判定、候选池过滤、per-protocol 锁定/排除存储与迁移、上游协议字段只读、下游 key `allowed_protocols`、`x-api-key` 入口鉴权与上游鉴权头统一、事件与指标补协议维度。
2. 前端数据与表单：三泳道状态、上游凭据多通道 checkbox、下游 key 通道 checkbox、同源源点归组与凭据联动、每泳道路由模式条。
3. 拓扑静态布局：上游左/下游右/三闸室、三色轨道、联系线、端口与卡片。
4. 动效：静态线 → 淡请求层 → 回传亮光点/流带 → 失败重试脉冲 → 收束；严格按第 5 节预算。
5. 标注层：L0/L1 徽标 → L2 事件与流动标注 → 防碰撞与降级。
6. 回归测试与文档：规格说明更新、多协议隔离与同源归组用例、锁定/排除每泳道用例、动效降级检查。

---

## 9. 验收要点

- 三协议同时启用时，responses 请求只进入 responses 泳道；该泳道空池返回 502，其他泳道继续正常工作。
- 未启用协议的路径返回 404。
- `https://relay.one/v1beta/openai`、`https://relay.one/v1`、`https://relay.one` 配同一把 key 时归为同源并画联系线；`/tenantA/v1` 与 `/tenantB/v1` 不合并。
- 同一凭据的三个协议口健康/锁定/排除互不影响；修改端址根或 key 时整组联动。
- 下游 key 取消某协议授权后，该协议请求被拒，其他协议不受影响。
- `GET /v1/models`：带 `anthropic-version` 或仅 `x-api-key` 时取 anthropic 泳道；其余按“单 OpenAI 路 / 主协议 / chat 优先”的规则取一条 OpenAI 泳道，只返回该泳道清单，不合并三路；未启用 404、未授权 403、无可用 502。
- 原生 Anthropic 客户端用 `x-api-key: sk_own_*` 调用 `/v1/messages` 能通过鉴权；转发上游时头部变为上游真实 `x-api-key` + `anthropic-version`，下游 `x-api-key` 与 `Authorization` 均不出现在上游请求里。
- 两个下游鉴权头同时存在且不一致时返回 401；只带 `x-api-key` 时 `client_key_id` 与会话粘性键材料仍能正确取到下游 key。
- 走 OpenAI 泳道时上游只收到 `Authorization: Bearer <上游 key>`，不收到 `x-api-key`；`/v1/models`、`list_models`、`manual_probe` 与主转发使用同一套上游鉴权头。
- 某 key 的右腿不会因其他 key 或其他上游活动而点亮。
- 429 只在上游腿产生一次失败脉冲，重试在同色泳道内发生，标注显示切换耗时。
- 每条泳道的 `自动 / 锁定 / 排除` 独立切换，互不覆盖；刷新后保持；旧数据升级后锁定/排除仍落在原协议泳道。
- 关闭动画或系统减少动态效果时，所有动态元素停止，状态徽标与文字仍可读。

---

## 10. 二期驾驶舱修复落地记录（2026-12-18）

按第 5/6/7 节与验收要点逐条对照页面后，分 P0 / P1 / P2 三批修复并回归。

### 10.1 后端补充（P1 数据面）

- `metrics.snapshot().gateway` 增 `p50_ms`（与 `p95_ms` 同一最近秩法）。
- flow 事件新增字段：`to`（switch 的目标上游 id，其余事件为空串）、`ms`（本次请求自开始到该事件的耗时毫秒，一位小数，缺省 `null`）；`switch` 事件全部携带，`_commit_stream` 的 `cancel/fail/done/stream` 也携带。
- `UpstreamSelector.cool_remaining(upstream_id)` 返回失败冷却剩余秒数；`GET /api/state` 每条上游增 `cooldown_s`。
- `POST /api/keys` 支持粘贴自定义下游 key（`key` 字段）：<8 字符返回 400，与已有 key 哈希重复返回 409；留空仍自动生成 `sk_own_*`。
- 修复运行时设置不同步：`HaApp.save_settings()` / `reload_settings()` 同步 `gateway.settings` 与 `gateway.selector.settings`，经 `PUT /api/settings` 启用/停用协议立刻在数据面生效（停用协议返回 404 `protocol_disabled`）。

### 10.2 前端驾驶舱（P0 / P1 / P2）

- 下游腿连线 key 修正为 `down:<proto>:<keyId>`，下游卡片与右腿不再错位；卡片 `dataset.id` 同步区分 `up:<id>` / `down:<proto>:<id>`。
- 「当前命中」实时刷新：`activeByProto`（上游 TTL 15s、下游 key TTL 8s）驱动卡片 `.cur` 徽标、泳道头 `当前 X` 与连线 `.active`，`route_active` 事件与流量事件即时更新。
- 满池告警态：泳道 `.lane.alert`、闸室 `.chamber.alert` 红边与「无可用上游 · 502」、端口阻塞环 `.lane-body.dead`；补回上游后 1.2s「已恢复」淡出。
- 共用机壳：`#chassis` 包裹三个绝对定位 `.chamber`，三闸室共享同一台机器外框（标签「HA Gateway · 单进程 · 单端口」）；机壳按各泳道 `slot` 对齐。
- 事件标注固定在闸室旁 `.lane-slots`（L2 滑入 160ms / 停留 3s / 收成 L1 徽标），跨泳道 200ms 错峰、2Hz 节流；重建时恢复未过期标注。
- 标注文案：失败 `500 · 本地A 失败`、`无可用上游 · 502`；切换 `429 → 切至 本地B · 0.42s`（`upstream_429/5xx/4xx/model_not_found` 映射为短码，耗时取 `ms`）；流动标注 `POST /v1/xxx · NNNms`（2Hz，1.5s 隐藏，流式显示「流式」）。
- L1 徽标：泳道头 `.l1-last` 承接收起的上一事件；卡片徽标覆盖 `当前`、`冷却 Ns`（`cooldown_s` 向上取整）、`排空`（draining）、`切 N`（本轮切换计数）、`锁定`、`排除`、`降`、`断`。
- HUD 增 `P50` 与 `协议 N/3`；签名不变跳过重建，重建加 150ms `swap` 淡入。
- 泳道头增可复制的配置片段 `.lane-snippet`（如 `wire_api = "responses"`），点一下复制。
- 静态连线默认透明度压到 0.3，悬停提亮并显示详情气泡（来源/目标/协议/状态），点击线直接打开对应对象抽屉。
- 模式条合成：同时有锁定与排除时显示 `锁定 X · 另排除 N`；`自动` 按钮仅清本泳道。
- 表单缺口补齐：上游与 Key 的通道勾选带「全选 / 清空」；新建 Key 可留空自动生成或粘贴已有 key；上游 Base URL 变更自动填充 Provider，同源组 >1 修改 base_url/key 时联动确认；放弃草稿确认。
- 动效预算与降级：全图 ≤24 光点、同线间距 ≥36px、单边回传链 ≤3、脉冲 ≤3 次/秒、流带退场 240ms、失败线 200ms 转虚线并保持到恢复、`prefers-reduced-motion` 停止动画并隐藏光点、页面隐藏不补播（恢复后静默追平游标）、空闲 4.2s 装饰兜底。
- P2 细节：上游卡片去掉重复同源标签；未启用泳道去 `saturate` 改虚线+0.62 透明；事件按 `id` 去重；省去每 tick 全量重建。

### 10.3 回归

- 后端：`python -m pytest tests -q` → **101 passed**（新增 `tests/test_cockpit_v2.py`：flow `to/ms`、`p50_ms`、`cool_remaining`、自定义 Key 400/409、`/api/state` `cooldown_s`、设置实时同步与 `protocol_disabled`）。
- 前端：jsdom 对真实测试实例（假上游 + 测试网关）冒烟 **53/53 passed**，零 JS 报错，覆盖渲染、流动/事件/切换标注、告警与恢复、冷却与 L1 徽标、合成模式条、失败线保持、新建 Key 粘贴/清空/全选、线悬停与点击、同源联动确认、停用泳道等。

### 10.4 卡片与闸室文字排版微调（同日）

- 上游卡片定宽 196px、不收缩（`flex: 0 0 196px`），池子按列宽自动换行成多行，不再挤成一行贴住闸室；卡片副标题改为可换行的两段（`provider` 与 `key …尾号` 之间只在分隔处换行，尾号不被拆开），不再用省略号截断。
- 下游 Key 卡改为纵向排列（一列一行、同宽 190px），`+ Key` 新增卡同宽横排居中；副标题 `允许 N 通道 · 协议 口` 保持一行且完整显示。
- 闸室加宽到 164px，`未启用 · 404 · 不影响其他泳道` 一行显示；窄屏（≤860px）下才允许换行。
- 泳道高度改为随内容增长（`.lanes-stack` / `.lane` 不再压缩内容），卡片换行变高时由 `#lanes` 纵向滚动，不会压到下一泳道；`#lanes` 滚动时连线与机壳仍实时重排。
- 上游池的 `＋凭据` 新增卡与普通上游卡同宽（196px，窄屏 150px），固定占第 N+1 格参与换行，不再以窄卡挤进同一行把通道卡顶歪。

### 10.5 两侧对齐、走线避让与自适应纵横比布局（同日）

- **两侧对齐 + 走线预留**：上游池改为靠左对齐（`padding-left: var(--rail-w)`，宽屏 40px / 窄屏 34px），下游池靠右对齐（`padding-right: var(--rail-w)`）；同源 / 同 key 联系线的竖向走线在预留区内绘制，按组依次向内侧错开（基准 24px、步长 ≤12px、总跨度 36px），水平短线从竖线接到卡片端口，多条联系线互不重叠；标签改为沿竖线正立竖排（`writing-mode: vertical-rl`），不再压卡片或超出舞台。
- **机壳不遮挡泳道头**：机壳竖直贯通三泳道，但每个 `.lane-head` 是一条通栏，用 `mask-image` 把三条头部横带挖空（顶部保留 18px 给机壳顶标）；机壳顶标从负偏移移入机壳内顶部（`top: 3px`），不再被 mask 裁剪。
- **纵向收窄**：泳道 `min-height: 186px → 158px`（竖屏/矮窗 138px）；`.lane-body` padding `9/20/26 → 6/8/22`；闸室高度改为紧凑定高（`clamp(64, slot 高, 86)`）且在槽位内垂直居中，不再被卡片池行数拉高；竖屏下闸室 86px、卡片 padding 4px 8px。
- **能宽则宽 + 自适应**：`--chamber-w: clamp(168px, 21%, 240px)`（宽屏 17% 上限 250px），上游池改为 `grid repeat(auto-fill, minmax(152px, 1fr))`（宽屏 176px、竖屏 132px、窄屏 136px），卡片随列宽伸缩填满；下游卡 `clamp(150px, 100%, 230px)`（宽屏上限 250px）。CSS 媒体查询按宽高比分档：`min-aspect-ratio: 16/10` 且 `min-width: 1180px` 为宽屏宽松档；`max-aspect-ratio: 1/1` 或 `max-height: 620px` 为竖屏/矮窗紧凑档；`max-width: 860px` 与 `640px` 两级窄屏档。
- 验证：无头 Edge + CDP 在 1440×900、1024×768、820×900、781×700、900×1200 五种视口校验：卡片/闸室/泳道头无重叠，上游左缘对齐、下游右缘对齐，两侧走线区 ≥ 20px，联系线及竖排标签未出界，闸室文字单行（>660px），零 JS 报错。

### 10.6 机壳撑满 / 半层走线 / key 掩码 / 整条色头 / 悬停快捷按钮（同日）

- **机壳上下撑满**：`layoutChassis` 不再用 mask 挖空头部，机壳从第一条泳道顶部贯通到最后一条泳道底部；泳道头改为三列网格（`minmax(0,1fr) var(--chamber-w) minmax(0,1fr)`），中列与机壳同宽留空，左列放名称/路径/片段/开关，右列放健康与 Key 统计，机壳白底不再压住文字。机壳顶标 `HA Gateway · 单进程 · 单端口` 固定在机壳内顶部。
- **宽屏多列半层走线**：上游卡片按网格换行，行距 14px、列距 18px；若某张上游卡与闸室之间有同排其它卡挡路，连线从卡片右缘先走到列间缝隙（`(r.right + 下一卡 left)/2`），下到行间走线道（`rowBottom + 7`），再贴闸室左侧窄通道拐入闸室端口；同源联系线在卡片被左侧同行卡挡住时改走行上沿缝隙再落到卡片左缘。实测采样连线路径不穿任何卡片。
- **卡片宽度自适应内容**：上游卡 `width: fit-content; min-width: 176px; max-width: 100%`，网格列宽 `repeat(auto-fill, minmax(176px, 1fr))`（窄屏 150 / 128），卡片不再拉满整列，多余宽度留给走线；下游卡 `clamp(176px, 100%, 250px)` 靠右。
- **Key 掩码与展开**：上游与下游 key 一律显示 `首4 + *** + 尾4`（≤8 位只露尾 2，`webui._short_key` 与前端 `maskKey` 一致），前缀不再写“key”；点击掩码就地展开完整 key、再点收起（上游走只读接口 `GET /api/upstreams/{id}/key`，`/api/state` 只下发 `key_mask`/`key_tail`，不泄露完整凭据）；`overflow-wrap:anywhere; word-break:break-all`，超长 key 自动换行。
- **泳道头整条着色**：`.lane-head` 背景改为整条协议色渐变（启用 `color-mix 12%→8%`，未启用 `7%→5%`），不再左深右白；未启用泳道的淡色虚线边框保留。
- **上游卡悬停快捷操作**：`编辑 / 锁定·解锁 / 排除·取排 / 拉取模型 / 测试` 五个小按钮（`.card-acts`）悬停、选中或聚焦时出现在卡片右上，覆盖原角标并暂时隐藏标题（避免文字从按钮缝隙透出）；点击不会触发卡片选中。
- **图例独立底带**：`#lanes` 改为 `inset: 0 0 26px 0`，图例固定在底部 26px 预留带内、透明底，不再压住滚动的泳道内容；窄屏（≤860px）头部间距与片段宽度收紧，减少头部换行高度。
- 验证：`compileall` 通过；后端 `pytest tests -q` → **101 passed**（新增 `key_mask`、展开接口 200/404 断言）；无头 Edge + CDP 在 1440×900、1024×768、781×700、900×1200 实测无重叠/无连线穿卡/机壳上下与首末泳道齐平/掩码展开正常/快捷按钮齐全，零 JS 报错；另在 1440 宽悬停截图确认按钮条不溢出卡片。

### 10.7 上游卡三排化、IP/KEY 表格对齐、模型下拉与配置片段右移（同日）

- **上游卡三排结构**：① `.card-top` 健康点 + 通道名 + 模型下拉（`select.up-model`，角标仍在行尾）；② `.card-acts` 常显操作条 `编辑 / 锁定·解锁 / 排除·取排 / 拉取模型 / 测试`（不再悬停才出现，移除悬停隐藏标题的规则）；③ `.up-kv` 两列表格 `grid-template-columns: minmax(0,1.15fr) minmax(0,1fr)`，左列 IP（`provider`）、右列 KEY（掩码/展开），长文本在各自列内 `overflow-wrap:anywhere` 换行。
- **表格对齐**：上游网格改为等分列 `repeat(auto-fill, minmax(min(100%,236px),1fr))`（宽屏 240、≤860 196、≤640 172），卡片 `width:100%` 填满列宽、同列/同排等宽，因此上下各卡的 IP 列与 KEY 列纵向对齐成表格；`＋凭据` 卡同样等宽。
- **模型下拉**：选项来自 `/api/state` 的 `u.models`（「拉取模型」的缓存清单，含当前 `u.model`；无清单时禁用并提示先拉取）；`change` 时 `PUT /api/upstreams/{id}` 仅提交 `{"model": ...}`，后端只换模型并同步整组，不动端址与 key，随后 `loadState()` 刷新。
- **配置片段右移**：`.lane-snippet` 从 `.lane-head-main` 移到 `.lane-meta` 首位（机壳右侧、健康/当前/Key 之前，仍可点击复制）；左列只留泳道名、POST 路径、启用开关与模式条，宽屏泳道头恢复单行 33px，窄屏由 80px 降到 56px。
- 验证：`pytest tests/test_cockpit_v2.py -q` → 4 passed（新增 `PUT {model}` 写回与端址/key 不变的断言）；无头 Edge + CDP 在 1440×900、1024×768、781×700、900×1200 实测：无重叠/无连线穿卡/卡片等宽且 IP 与 KEY 列对齐/片段位于机壳右侧/机壳上下撑满，零 JS 报错。

### 10.8 走线区加宽、固定窄闸室、自绘模型下拉、KEY 显示/复制与片段完整显示（同日）

- **接触走线区加宽**：新增 `--contact-w: calc(var(--rail-w) + 8px)`、`--contact-gap: calc(var(--contact-w) - 9px)`；`.lane-head` 与 `.lane-body` 三列网格统一使用该 column-gap（并移除 ≤860px 的 `column-gap: 8px` 覆盖）。卡片右缘到闸室左缘的净距 = column-gap + 闸室 9px 内缩 = 48px（≤860px 为 42px），与两侧 `--rail-w` 走线区（卡缘到泳道边 48/42px）等宽，卡片不满列时剩余空间自动让给走线区。
- **闸室列固定最窄**：`--chamber-w: 140px` 固定（去掉宽屏 `clamp(200px,17%,250px)` 与窄屏 `148px` 覆盖）；机壳标签字号 9.5px / padding 0 4px，闸室名与副标题仍在 140px 内完整显示，超长副标题（如「未启用 · 404 · 不影响其他泳道」）自动换行；机壳上下仍撑满首末泳道。
- **自绘模型下拉**：原生 `select.up-model` 替换为按钮 `.up-model`（`.up-model-text` + caret）与 fixed 定位菜单 `.up-model-menu`（复用 `.picker-menu/.picker-item`，支持长模型名换行、视口内自动上翻、点击外部/Esc/滚动关闭、`renderLanes` 时关闭）；选中项完整显示，宽度被压缩时 `white-space:normal; word-break:break-all` 自动换行；选择后仍 `PUT /api/upstreams/{id}` 仅提交 `{model}`。
- **卡片宽度按内容自适应**：`.pool-up` 改 `grid-template-columns: repeat(auto-fill, minmax(min(100%,250px), max-content))`（≤860 216、≤640 172）；网格列宽由列内卡片内容撑开（宽屏单行显示完整模型、内容短的卡片更窄），空间不足时列内卡片收缩并由模型下拉换行；同列卡片仍等宽，IP/KEY 列上下对齐。≤640px 时模型下拉独占第二行、`.up-kv` 改单列堆叠避免长 IP 被拦腰折断。
- **KEY 显示/复制**：上游与下游 key 行统一改为 `.cs-key-cell`（`.cs-key` + `.key-acts`）；默认仅掩码，旁边常显「显示」按钮；点击后拉取/展开完整 key，按钮变「隐藏」并出现「复制」按钮；`copyPlain` 优先 `navigator.clipboard`，失败回退 `textarea + execCommand('copy')`；展开/收起后重算连线。
- **配置片段完整显示**：`.lane-snippet` 去掉 `max-width` 与 ellipsis，改 `max-width:100%; white-space:normal; overflow-wrap:anywhere; text-align:left`；`.lane-meta` 可换行，空间不足时泳道头自然变为两行（如 1024px 下 anthropic 片段与统计折行），1440px 下三条片段（含 anthropic 长串）均完整单行显示。
- **连线避让 ＋凭据卡**：`layoutWires` 的 up 腿挡路检测加入 `.pool-up .card.add` 的矩形，卡片在同行右侧被 ＋凭据卡挡住时同样拐入列间缝隙 + 行间走线道绕行，不再穿过 ＋凭据卡。
- 验证：`node --check ha_gateway/web/app.js` 通过；无头 Edge + CDP 在 1440×900、1920×1080、1024×768、900×1200、781×700、640×800 实测 `problems: []`（片段不裁切、闸室不溢出、模型下拉/按钮不溢出、接触走线净距 48/42px、机壳上下与首末泳道齐平）、连线采样 `crosses: []`；交互实测模型菜单 65 项打开/关闭正常、上游/下游 key 显示→隐藏与复制按钮显隐正常（无头环境剪贴板权限被拒时走回退提示）。

### 10.9 片段修正、统计换行、机壳核心标题、下游客卡自适应、走线流动与抽屉浮层（同日）

- **配置片段**：`PSNIPPET` 统一为无密钥片段——`openai-responses` 显示 `OPENAI_BASE_URL=http://127.0.0.1:10110/v1` 与 `wire_api = "responses"` 两行（`.lane-snippet` 改 `white-space: pre-wrap`），`openai-chat` 只显示 `OPENAI_BASE_URL`，`anthropic` 去掉 `ANTHROPIC_API_KEY=sk_own_…` 只留 `ANTHROPIC_BASE_URL`；点击复制仍按 `PPATH + 片段`。`GW_BASE` 抽为常量便于改端口。
- **统计换行**：泳道头右侧新增 `.lane-stats` 纵向列——`健康 x/y`、`当前 xxx`（有活动时）、`Key n` 各占一行，与片段并排；≤860px 改回横向 wrap 以控制头部高度。
- **机壳核心标题**：`.chassis-label` 改两行居中——主名 `HA Gateway`（13px / 700 / `#2f3d4f`）+ 副标 `单进程 · 单端口`（9.5px muted），仍限制在 140px 机壳内（实测 91.7px 宽不溢出）。
- **下游客卡自适应内容**：`.pool-down .card` / `.card.add` 改 `width: auto; max-width: 100%`（保留 `align-items: flex-end` 右对齐），长 key 展开或 640px 下仍按 max-width 换行；删除宽屏/窄屏两处固定 `clamp(...)` 宽度覆盖。
- **走线与流动**：基础线宽 1.6→2px、opacity .3→.36；`.wire.active` 2.8px / .92 并叠加 `wireflow` 流动虚线（`stroke-dasharray: 18 10`，排除 bad/degraded/excluded/flash），hover 3.2px、locked 3.4px；`.stream-core` 3.6px、halo 10px、0.95s 循环；`anim-off` 与 `prefers-reduced-motion` 下停用流动。
- **右侧抽屉改浮层**：`main` 设 `position: relative`，`.drawer` 改 `position: absolute; top:0; right:0; bottom:0; width: min(392px, 100%); z-index:40` 并加左侧阴影与 160ms 滑入；打开/关闭不再改变 `.stage` 宽度（1440/1920/1024 实测 1440→1440、1920→1920、1024→1024），窄屏维持全宽覆盖。
- 验证：`node --check ha_gateway/web/app.js` 通过；无头 Edge + CDP 在 1440×900 / 1920×1080 / 1024×768 / 900×1200 / 781×700 / 640×800 实测 `problems: []`；`wire.active` 计算样式 `2.8px/0.92/wireflow 0.9s`；抽屉打开前后 stage 宽度一致；下游卡实测宽 137–166px（内容自适应）。

### 10.10 下游 Key 抽屉左停靠与标题去重（同日）

- **标题去重**：抽屉头部 `#dockTitle` 已显示「下游 Key / 新增下游 Key」，表单内重复的 `h3` 标题移除（已有 Key 表单与新建 Key 表单均只保留抽屉标题；上游表单仍保留 h3 以显示通道名与未保存标记）。
- **左右避让**：抽屉按编辑对象选择停靠侧——`draft.kind === "key"` 时 `#drawer` 加 `.left` 停靠左侧（`left:0; right:auto; border-right` + 左向阴影与 `drawerInLeft` 滑入），让右侧 Key 卡与同 key 联系线完全可见；上游凭据 / 全局设置 / 管理概览仍停靠右侧，让左侧上游卡可见。`renderDrawer()` 与 `openDrawer()` 均同步 `.left` 类，概览切换回右侧。
- 验证：1440×900 点击下游 Key 卡 → `drawer left` 矩形 `0..392`，右侧 Key 卡 `1215..1381` 不被遮挡，`h3s: []`；上游抽屉/全局设置仍在右 `1048..1440`；新建下游 Key 同样左停靠且无重复标题。

### 10.11 闸室按上下游节点原点居中（同日）

- **不再按屏幕居中**：新增 `layoutChamberShift()`（`layoutWires` 最前执行），实测三条泳道全部 `.pool-up .card` 的右缘最大值 `maxUpRight` 与 `.pool-down .card` 的左缘最小值 `minDownLeft`，目标机壳中心 `= (maxUpRight + minDownLeft) / 2`；横向偏移通过 `.lanes-stack` 的 `--chamber-shift` 变量施加到 `.chamber-slot` 的 `translateX`（以及 `.lane-slots` 事件徽标的 `left: calc(50% + var(--chamber-shift))`），机壳/闸室/连线全部随 `getBoundingClientRect` 自动跟随，不改两侧卡片网格列宽（避免上游列数突变）。
- **约束**：机壳与两侧卡片保留至少 `--contact-w` 的接触走线净距（48px / 窄屏 42px），且不覆盖泳道头 `.lane-head-main` / `.lane-meta` 文本；空间不足时取可行区间中点夹紧，窄屏自然回落到接近 0。
- **实测（gapL / gapR 为机壳外缘到上游卡右缘 / 下游卡左缘）**：1440×900 → shift 192.5px，机壳 844..984，lane1 gap 231.5/231.1、中心 914 对原点中点 913.8；1920×1080 → shift 312.5px，gap 351.5/351.1；1024×768 → shift 86px，gap 125/125.1；900×1200 → 48px（受头部约束微夹紧）；781×700 → 25px；640×800 → 0.5px。6 视口 `problems: []`、连线采样 `crosses: 0`（无穿卡）。

### 10.12 上游右边缘拖动调宽、均衡分列、闸室基准修正与删除重复复制按钮（同日）

- **拖动把手**：每条泳道 `.lane-body` 右缘放一段把手（实际挂在 `#stage > #upHandles` 顶层，`z-index: 8` 高于 `#wires`(6)/`#overlay`(7)；`layoutUpResizer()` 依据池子右缘与 body 矩形逐条定位）。虚线导引 + 竖向药丸握把；hover/拖动变蓝。指针事件委托在 `document`，`pointerdown` 记录 `startW = pool 宽度`，`pointermove` 计算 `clamp(startW + dx, minW, maxW)` 写入 `.lanes-stack` 的 `--up-w`（`rAF` 节流重算 `layoutWires`），所有泳道一起动；`pointerup` 写 `localStorage["ha.upColW"]`，刷新恢复；双击清除并恢复默认；空间不足（`maxW - minW < 12`）隐藏。
- **布局接入**：`.lane-head` 与 `.lane-body` 三列网格改为 `var(--up-w, minmax(0, 1fr)) var(--chamber-w) minmax(0, 1fr)`。`upColBounds()` 以 body 可用宽、`--chamber-w`、`--contact-gap`、`--rail-w`、列数与卡片最小/最大宽度计算拖动范围：`minW = rail + (cols-1)*ugap + cols*minCard`（176 / 窄屏 150），`maxW = avail - 2*bgap - chW - minRight`（`minRight = min(330, max(180, 0.3*avail))`）并封顶 `cols*460`；保证卡片既不太窄也不压到下游 Key 卡与闸室。
- **均衡分列**：上游网格改由 `layoutUpGrids()` 计算——用「默认对称列宽 `(bodyContent - 2*bgap - chW)/2`」按 `--up-card-min`（236 / ≤860 210 / ≤640 168）求 `maxCols`，再 `rows = ceil(n / maxCols)`、`cols = ceil(n / rows)` 以尽量排满每行；卡片 `1fr` 等宽、右缘贴齐拖动线；列数只随窗口变化，**拖动只缩放列宽不翻列**；空泳道单张 `＋凭据` 保持 `min(250px, 可用宽)` 小卡，并把 `cols` 写入 `dataset.cols` 供把手下限使用。
- **闸室基准修正**：`--up-w` 非对称后原按 body 中点算 `--chamber-shift` 会过冲压到下游卡。`layoutChamberShift()` 改为以未平移槽位中心 `bodyRect.left + slot.offsetLeft + slot.offsetWidth/2` 为基准求 `shift` 与上下界（`offsetLeft` 不受 transform 影响）；`.lane-slots` 改 `left: calc(var(--chamber-base, 50%) + var(--chamber-shift, 0px))`，`--chamber-base` 由 JS 写入各泳道相对 lane 内边距盒的偏移。
- **删除重复按钮**：移除上游凭据抽屉里与泳道头重复的「复制配置片段」按钮（`renderUpstreamForm` 保存行仅留 保存/添加）；泳道头片段点击改走 `copyPlain`（Clipboard API + execCommand 回退），失败会提示而不是假成功。
- **验证**：`node --check ha_gateway/web/app.js` 通过；无头 Edge + CDP 在 1440×900 / 1920×1080 / 1024×768 / 900×1200 / 781×700 / 640×800 实测 `problems: []`、连线采样 `crosses: 0`；真实鼠标拖动 -100px：`--up-w=491px`、卡片右缘 612.5→513、`localStorage.ha.upColW=491`、刷新保留、双击恢复默认；卡片点击仍能打开上游抽屉且抽屉内无「复制配置片段」按钮；无 JS 报错。

### 10.13 模型下拉稳定性、接入地址直显、健康计数归左、锁/排边框语义（同日）

- **拖动热区去装饰**：删除 `.up-resizer::before`（虚线导引）与 `::after`（药丸握把），热区改 12px 居中透明覆盖卡片右边框（`margin-left:-6px`），仅保留 `cursor: col-resize`；通道边框本身即把手。
- **KEY 列对齐**：上游第三排 `layoutUpKv()` 用 canvas `measureText` 量出全部 `.cs-host` 最大自然宽 + 4 字符宽写入 `--up-kv-col`，`.up-kv` 第一列用该变量、`column-gap:0`；所有卡片 KEY 垂直对齐；卡片过窄时 clamp 到 `minAvail-90` 允许最宽 host 换行，≤640 仍走单列回退。实测 1440 宽 col=127px（最宽 host 103.9 + 4ch 23.1）。
- **模型下拉稳不住**：原因是 (1) 菜单捕获 `window scroll` 立即关闭，日志面板自动滚动/泳道滚动/菜单自身滚动都会误关；(2) 2 秒一次 `loadState()` 状态变化触发 `renderLanes()`，首行 `closeUpModelMenu()` 并重建按钮。修复：`onScroll` 改为按锚点 `place()` 跟随重定位（rAF 节流），不动其他区域滚动不关闭；菜单加 `overscroll-behavior: contain` 与 `onWheel`（内容不超高时阻止链式滚动页面）；`loadState()` 在 `upModelMenu` 打开时置 `lanesStale=true` 延后泳道重建，菜单关闭后 `requestAnimationFrame(flushStaleLanes)` 补渲染。实测 65 项菜单打开后滚轮滚到 scrollTop 240、等 4.5s（2 个轮询周期）仍存在、滚过菜单项不改变选中、Esc 后正常重渲染。
- **接入地址直显直复**：`PSNIPPET` 改为完整端点 URL——`GW_BASE + /v1/responses`、`/v1/chat/completions`、`/v1/messages`；泳道头 `.lane-snippet` 显示与点击复制均为该 URL（不再拼 `PPATH` 前缀，也不再显示 `wire_api = "responses"`）。
- **健康计数归左**：`健康 x/y` 从 `.lane-stats`（机壳右侧）移到 `.lane-head-main` 末尾 `.lane-health`（`margin-left:auto` 贴齐 HA 左侧区域右缘）；右侧 `lane-stats` 仅留 当前/Key/最近事件。实测 1440 宽 health right=603 < chassis left=834。
- **锁定/排除边框**：`.card.locked` 四周边框改协议主色 `var(--pc)`（左 3px / 其余 1px）+ 1.5px 协议色外描边，`.card.locked.dim` 透明度提到 .85 避免淡化边框；`.card.excluded` 四周统一协议色虚线（`color-mix(--pc 70%, --line)`，左 3px 粗虚线），删除 `.card.down.excluded` 的左实线特例。实测 locked：1px/3px solid rgb(37,99,235) + 1.5px halo；excluded：四边全 dashed。

### 10.14 联系线改名/对齐避让、连线实体分色与悬停联动、闸室收纳开关与健康、头部单行（同日）

- **联系线改名**：左侧走线标签 `同源同 key` → `同源同秘钥`，右侧 `同一把 key` → `同秘钥`；上游抽屉同源组说明改 `同源同秘钥组`；图例改 `同源同秘钥 / 同秘钥（分色）`。
- **标签中线对齐 + 节点避让**：`drawBracket` 的竖排 `.link-label` 的 x 改为与走线同 x（`text-anchor:middle; dominant-baseline:central`），CSS 加白色描边（`paint-order:stroke; stroke:#fff; stroke-width:3.6px`）让文字压在线上仍清晰；纵向收集主线端点、每条支线 T 形节点 `p.y` 与多列遮挡绕行的转折点 `p.top-7`，按相邻节点分段取能容纳 `getBBox().height` 的最大空档中心放置（空间不足时退到最大空档或整段中点）。实测 1920/1440/1024/900/781/640 宽：`aligned:true`、`overlaps:0`。
- **连线按实体分色**：新增 `WIRE_PALETTE`（10 色，避开琥珀/红错误色），`buildWireColorMap()` 每次 `renderLanes` 按实体分配颜色（同源同秘钥组按 `groupKeyOf` 跨泳道同色、下游 Key 按 key id 跨泳道同色，同泳道内避撞色）。上游/下游边的 `--pc` 与流向流带（`.stream-core/.stream-halo`）、光点（`.dot-req/.dot-ret`）均改用实体色；联系线路径/标签同色；卡片端口 `.port`、呼吸/锁定圈改用 `--wc` 与对应连线同色。
- **悬停联动高亮**：`setHoverHL/renderHoverHL` 支持三类上下文——上游卡/线按 `groupKeyOf` 高亮所有同源同秘钥卡+连线+对应闸室+左侧联系线；下游 Key 卡/线按 key id 高亮各泳道同 key 卡+连线+闸室+右侧联系线；闸室按协议高亮本泳道全部卡片/连线。`#stage.hl-on` 下无关 `.wire/.stream/.dot/.link-*/.card/.chamber` 压暗（线 .1、流带 .05、联系线 .14、卡片 .45、闸室 .5），相关 `.hl` 线加粗到 3.4px/opacity 1；卡片/闸室加协议/实体色描边。联系线路径 `pointer-events: stroke` 也可悬停/点击旁路高亮。事件委托在 `#lanes`（卡片/闸室）+ 连线既有 `mouseenter/leave`，`layoutWires` 末尾按 `hoverHL` 重贴高亮。
- **开关与健康进闸室**：协议启用 `.switch` 从容纳在泳道头移入对应 `.chamber` 顶部（`.chamber-switch` 绝对定位 `top:3px` 居中，24×13 迷你开关），点击 `stopPropagation` 只切协议不打开全局抽屉；闸室副文由 `仅本池路由 · n 上游` 改为合并文案 `健康${healthy}/上游${n}`（title 给说明）；未启用从副文移到 `.chamber-badge.off` `未启用 · 404`，其余 badge 逻辑保留；`layoutChassis` 闸室高度范围 64–86 → 72–92。
- **头部单行**：`.lane-head-main` 改 `flex-wrap: nowrap; overflow:hidden`，`.lane-path` 可收缩省略（`flex:0 1 auto; min-width:0; text-overflow:ellipsis`），`.mode-bar` 与 `.mode-pill` 可收缩省略（`auto` 固定不缩），`自动` 等模式药丸与通道名/路径同一行，减少纵向空间。实测 1920/1440/1024/900/781/640：头部高度 20px、无溢出无换行。
- **验证**：`node --check ha_gateway/web/app.js` 通过；无头 Edge + CDP（`problems` 无 JS 报错）：labels 对齐/避让、每泳道线色互不相同、端口色=连线色、悬停卡片（同组跨泳道）/通道4（跨三泳道）/Key/联系线均精准高亮且无关项压暗、空白处清除；6 视口无横向溢出。设计稿本节。

### 10.15 闸室上下留白对称/开关协议色胶囊、新增卡片同行自适应（同日）

- **闸室留白对称**：`.chamber` padding 由 `17px 4px 4px` 改为 `6px 4px`，`.chamber-switch` 去掉绝对定位改为内容流首项（整块 `justify-content:center` 垂直居中）；`.chamber-name/.chamber-badge` 明确行高 1.35/1.25；`layoutChassis()` 闸室高度夹紧范围 `72–92` → `82–96`。实测 6 视口 topGap≈bottomGap（11.73/11.75 或 12.41/12.42）、无内容溢出。
- **开关外框协议色**：`.switch` 重置按钮默认外观，改胶囊样式（`font-family:inherit`、`border:1px solid color-mix(--pc 36%)`、浅协议色底、圆角 999px、padding 2px 7px 2px 4px），hover/on 加深协议色边框与底色；轨道关闭态改 `color-mix(--pc 20%, #d5dae1)`。实测 computed border 为各泳道协议色（蓝/青/紫）半透明而非黑色。
- **新增卡片同行自适应**：`.card.add` 改 `inline-flex` 横向居中（+ 与文字同行、gap 5px、宽度随内容、hover 协议色）；文案 `凭据` → `添加上游供应商`、`Key` → `下游API-KEY`；`.pool-up .card.add` `width/height: fit-content; justify-self/align-self:start; min-width:132px; padding:8px 10px` 避免在网格行中被拉伸。实测 6 视口上/下游新增卡均为 33/32.4px 高、同行且不溢出。

### 10.16 联系线标签避让背景文字、下游 Key 卡“协议口”文案明确化（同日）

- **标签避让背景文字**：新增 `collectStageTextRects(stage, sb, viewW, viewH)` 用 `TreeWalker + Range.getClientRects()` 采集舞台内（除 SVG/浮层外）所有可见文字矩形；`drawBracket` 将「节点（分支/转折点）」与「文字障碍（协议名、POST 路径、模式药丸、配置片段、Key 计数、卡片文字等）」统一换算为禁止标签中心落入的区间（各留 3px 余量，纵向夹在联系线 `yMin..yMax` 内），合并后取最长可用空档中心（平局取离整段中点最近者）；空间不足时退回整段中点并夹紧。文字障碍惰性采集，仅在有联系线组时执行。实测 6 视口 × 顶部/中部/底部滚动共 18 种状态：可见区域内标签与任意 DOM 文字 `hits: []`，且不越出连线纵向范围。
- **下游 Key 卡文案**：`允许 N 通道 · ${PLABEL} 口` → `允许 N 通道 · ${PLABEL} 协议口`，消除孤立的“口”字歧义（它原指该泳道的协议口）。

### 10.17 顶栏单行化与 exe 重新打包（同日）

- **顶栏控件同一行**：`.topbar` 由 `flex-wrap: wrap` 改为 `flex-wrap: nowrap; overflow: hidden; gap: 6px; padding: 6px 9px`，所有直接子项 `flex: 0 0 auto`；`.btn` 在顶栏内收窄为 `padding: 3px 8px`；品牌 `14.5px/字距 .5/padding-right 7`、地址 `12px`、协议胶囊 `11px/1px 6px/gap 4`、HUD 统计 `11.5px/gap 8`、速度滑块 `68px`、跟随标签 `11.5px/gap 4`。
- **窄屏收缩策略**：≤1120px 顶栏 gap 5px/padding 6px 8px、统计 gap 6px、胶囊 padding 1px 5px；≤960px 隐藏速度滑块；≤920px 隐藏品牌标题；≤840px 隐藏 HUD 后两项（切换·5m、协议 n/3）；≤680px 隐藏协议胶囊（协议状态在泳道内仍完整可见）。关键操作「全局设置」「刷新」在所有宽度始终保留并贴右同一行。
- **验证**：无头 Edge + CDP 在 1920/1440/1280/1024/900/781/640 实测顶栏高度均 40.5px、`scrollWidth <= clientWidth`、`overflow 0`、「全局设置」「刷新」与上一行同一水平线且完整可点；截图复核 1024/900 无裁切、无 JS 报错。`layout` 其余页面 stage 尺寸未受影响。
- **exe 重新打包**：先备份旧产物至 `dist/backups/HA-Gateway.before-20261219-090657.exe`，用 `D:/Tools/Python315/python.exe -m PyInstaller --noconfirm --onefile --windowed --name HA-Gateway --collect-all webview --hidden-import clr --hidden-import clr_loader --hidden-import ha_gateway.tray --hidden-import ha_gateway.branding --hidden-import ha_gateway.desktop --add-data "ha_gateway/web;ha_gateway/web" main.py` 重新生成 `dist/HA-Gateway.exe`（约 27 MB）。用 `CArchiveReader` 校验归档内 `ha_gateway/web/style.css`（42045 字节）含 `flex-wrap: nowrap`/`max-width: 960px`/`.topbar > *`，`app.js`（142948 字节）含 `collectStageTextRects`/`协议口`，`index.html` 正常；隔离冒烟（`HA_GATEWAY_RELEASE_TEST=1`、`HA_GATEWAY_NO_BROWSER=1`、临时 DB、端口 10310/10311）启动成功，页面 200、`/api/state` 返回上游 1 条、静态样式含新规则。

### 10.17 顶栏单行化与 exe 重新打包（同日）

- **顶栏控件同一行**：`.topbar` 由 `flex-wrap: wrap` 改为 `flex-wrap: nowrap; overflow: hidden; gap: 6px; padding: 6px 9px`，所有直接子项 `flex: 0 0 auto`；`.btn` 在顶栏内收窄为 `padding: 3px 8px`；品牌 `14.5px/字距 .5/padding-right 7`、地址 `12px`、协议胶囊 `11px/1px 6px/gap 4`、HUD 统计 `11.5px/gap 8`、速度滑块 `68px`、跟随标签 `11.5px/gap 4`。
- **窄屏收缩策略**：≤1120px 顶栏 gap 5px/padding 6px 8px、统计 gap 6px、胶囊 padding 1px 5px；≤960px 隐藏速度滑块；≤920px 隐藏品牌标题；≤840px 隐藏 HUD 后两项（切换·5m、协议 n/3）；≤680px 隐藏协议胶囊（协议状态在泳道内仍完整可见）。关键操作「全局设置」「刷新」在所有宽度始终保留并贴右同一行。
- **验证**：无头 Edge + CDP 在 1920/1440/1280/1024/900/781/640 实测顶栏高度均 40.5px、`scrollWidth <= clientWidth`、`overflow 0`、「全局设置」「刷新」与上一行同一水平线且完整可点；截图复核 1024/900 无裁切、无 JS 报错。`layout` 其余页面 stage 尺寸未受影响。
- **exe 重新打包**：先备份旧产物至 `dist/backups/HA-Gateway.before-20261219-090657.exe`，用 `D:/Tools/Python315/python.exe -m PyInstaller --noconfirm --onefile --windowed --name HA-Gateway --collect-all webview --hidden-import clr --hidden-import clr_loader --hidden-import ha_gateway.tray --hidden-import ha_gateway.branding --hidden-import ha_gateway.desktop --add-data "ha_gateway/web;ha_gateway/web" main.py` 重新生成 `dist/HA-Gateway.exe`（约 27 MB）。用 `CArchiveReader` 校验归档内 `ha_gateway/web/style.css`（42045 字节）含 `flex-wrap: nowrap`/`max-width: 960px`/`.topbar > *`，`app.js`（142948 字节）含 `collectStageTextRects`/`协议口`，`index.html` 正常；隔离冒烟（`HA_GATEWAY_RELEASE_TEST=1`、`HA_GATEWAY_NO_BROWSER=1`、临时 DB、端口 10310/10311）启动成功，页面 200、`/api/state` 返回上游 1 条、静态样式含新规则。

### 10.18 联系线悬空尾巴清理、上游卡片横向间距加宽（同日）

- **删除半截悬空线条**：`drawBracket` 的主竖线范围原本取 `min/max(p.y, blocked?p.top-7)`，被左侧同排卡片挡路的支线从 `yT=p.top-7` 拐出后，`p.y` 仍被计入范围，导致竖线在最后一个接入点下方多出一截不接任何卡片的尾巴（responses/chat 蓝组与 purple 组各一处，位于 chat/anthropic 左侧）。现将范围改为各支线真实接入高度 `attachY(p)= side==="left"&&p.blocked ? p.top-7 : p.y`，标签避让节点集合同步改用 `attachY`。实测 8 视口 4 条联系线 rail 起止与分支 min/max 完全一致（`railOk true`），标签与可见文字矩形重叠 0，无 JS 报错。
- **上游卡片横向间距加宽**：`.pool-up` 列间距 base `18px → 24px`、宽屏（≥1180px 且 16:10 以上）`20px → 32px`、≤860 `16 → 20px`、≤640 `14 → 16px`（行距保持 14/12）。1920 宽下相邻上游卡片实测净距 20px → **32px**，chat/anthropic 仍保持 3 列（卡宽 248.7 → 240.7px）；1600/1440 保持 2 列（303→297 / 263→257px）；1280/1024 仍 1 列；文档流 `docOverflow 0`。
- **最新 exe**：再次 PyInstaller 打包 `dist/HA-Gateway.exe`（前版备份 `dist/backups/HA-Gateway.before-20261219-0930xx.exe`），归档校验含 `attachY` 与 `gap: 14px 32px`；已停止旧 exe 并以新 exe 重新提供 `http://127.0.0.1:10111/`，回归 8 视口通过。

### 10.18 联系线悬空尾巴清理、上游卡片横向间距加宽（同日）

- **删除半截悬空线条**：`drawBracket` 的主竖线范围原本取 `min/max(p.y, blocked?p.top-7)`，被左侧同排卡片挡路的支线从 `yT=p.top-7` 拐出后，`p.y` 仍被计入范围，导致竖线在最后一个接入点下方多出一截不接任何卡片的尾巴（responses/chat 蓝组与 purple 组各一处，位于 chat/anthropic 左侧）。现将范围改为各支线真实接入高度 `attachY(p)= side==="left"&&p.blocked ? p.top-7 : p.y`，标签避让节点集合同步改用 `attachY`。实测 8 视口 4 条联系线 rail 起止与分支 min/max 完全一致（`railOk true`），标签与可见文字矩形重叠 0，无 JS 报错。
- **上游卡片横向间距加宽**：`.pool-up` 列间距 base `18px → 24px`、宽屏（≥1180px 且 16:10 以上）`20px → 32px`、≤860 `16 → 20px`、≤640 `14 → 16px`（行距保持 14/12）。1920 宽下相邻上游卡片实测净距 20px → **32px**，chat/anthropic 仍保持 3 列（卡宽 248.7 → 240.7px）；1600/1440 保持 2 列（303→297 / 263→257px）；1280/1024 仍 1 列；文档流 `docOverflow 0`。
- **最新 exe**：再次 PyInstaller 打包 `dist/HA-Gateway.exe`（前版备份 `dist/backups/HA-Gateway.before-20261219-0930xx.exe`），归档校验含 `attachY` 与 `gap: 14px 32px`；已停止旧 exe 并以新 exe 重新提供 `http://127.0.0.1:10111/`，回归 8 视口通过。
