# 乾坤机枢（HA Gateway）

本机前置的高可用 LLM 网关。下游（Codex 等）只连一个地址、持一把网关签发的 key；
网关背后挂多路上游（各自的 provider、各自的 api key），任一路故障时在下游无感的前提下切换。

> 命名取自武侠里的「机关枢纽」：乾坤为势，机枢为枢——正是主备两路互为犄角的意象。

![拓扑](docs/HA-GATEWAY-SPEC.md)

## 快速开始

```bat
run.bat
```

或打包成单文件 exe：

```bat
build.bat
```

产物是 `dist\HA-Gateway.exe`（约 55 MB，onefile）。运行后：

- 弹出一个**内嵌窗口**（Edge WebView2）就是管理页，不再外开浏览器；
- 关窗口只是隐藏到系统托盘，网关继续跑；
- 托盘菜单：打开管理页 / 退出；
- 单实例：重复启动会提示「乾坤机枢 已经在运行了」；
- 没装 WebView2 Runtime 的机器自动降级为系统浏览器打开管理页。

exe 用正式配置目录（`%APPDATA%`），和 `dev.bat` 的临时库**不互通**。

首次使用：

1. 在对应泳道点「＋ 凭据」添加上游：名称、Provider、Base URL、API Key，
   用通道勾选决定这条凭据在哪些协议泳道创建协议口（responses / chat / anthropic 可同时勾选）。
2. 在右侧生成一把 `sk_own_*`，填进 Codex 的 `~/.codex/config.toml`：

   ```toml
   [model_providers.ha]
   name = "乾坤机枢"
   base_url = "http://127.0.0.1:10110/v1/"
   env_key = "HA_GATEWAY_KEY"
   wire_api = "responses"
   ```

3. Codex 侧设置 `HA_GATEWAY_KEY=sk_own_...` 后重启 Codex。

## 网页管理界面

除了桌面窗口，网关还自带一个网页管理界面，**独立端口、只监听本机**：

    http://127.0.0.1:10111

页面是三条协议泳道的驾驶舱：上游凭据在左、闸室居中、下游 Key 在右，
同端址根 + 同 key 的多个协议口以灰色虚线联系线归组。顶栏是运行 HUD（含 P50 与已启用协议数），
点任意卡片打开右侧抽屉就地编辑（通道勾选、锁定/排除/自动、拉取模型、探测、删除），
底部日志窗格可按协议筛选；全局设置（监听地址、切换规则、预算）收在顶栏「全局设置」。

驾驶舱细节：三条泳道共用一个机壳，机壳/闸室横向居中于「上游卡片右缘」与「下游卡片左缘」之间
（不按屏幕正中，左侧多列上游卡时自动右移避让，并保留接触走线净距）；每条泳道上游卡片右缘有竖向拖动把手，
左右拖动可统一调整三条泳道上游卡片的宽度（写入 `localStorage`，双击恢复默认）；闸室旁固定显示事件与流动标注（如失败 `500 · 本地A 失败`、
切换 `429 → 切至 本地B · 0.42s`，3 秒后收成泳道头上一枚状态徽标）；卡片徽标显示
`当前 / 冷却 Ns / 排空 / 切 N / 锁定 / 排除`；泳道头完整显示并可一键复制该协议的客户端配置片段
（不含 API Key，只给 Base URL / `wire_api`）；右侧统计逐行堆叠（健康 / 当前 / Key），下游卡片宽度随内容自适应；
卡片上的模型下拉可点选切换（选中模型完整显示、过窄时自动换行）；上游/下游 Key 默认显示
`首4+***+尾4` 掩码，点「显示」展开完整 key 后出现「复制」按钮；
走线在活动时加粗并带流动虚线（流式另有流带）；悬停或点击连线查看详情并打开对应对象的抽屉，
抽屉以浮层覆盖在画布右侧、不挤压泳道；新建下游 Key 可留空自动生成，也可粘贴已有 key。

调试模式（无控制台、临时数据库）：

```bat
dev.bat
```

LLM 转发端口 10110 与管理端口 10111 分开，管理端口不会暴露到局域网。

## 设计要点

- **切换只发生在下游收到首个响应字节之前**。一旦提交，就不再换人。
- **错误归一化**：能救的故障一律回 502（Codex 只重试 5xx 与传输错误），
  上游的 429 / 400 不会被直接透传下去打死对话。
- **endpoint registry 精确匹配**，不用路径前缀通配，防止路径穿越式误路由。
- **四层防横跳**：会话粘性、健康迟滞（3 败判死 / 5 成恢复）、最小驻留 30 秒、
  单请求最多切换 2 次。
- **上游 key 用 Windows DPAPI 加密**落库，下游 key 只存哈希。
- **单进程 + 托盘常驻**：关窗口不杀网关。

完整规格见 [docs/HA-GATEWAY-SPEC.md](docs/HA-GATEWAY-SPEC.md)。

## 协议

三协议并行、互不交叉：`openai-responses`（POST /v1/responses）、`openai-chat`（POST /v1/chat/completions）、`anthropic`（POST /v1/messages）。
每条协议泳道有独立的上游池、路由模式（自动 / 锁定 / 排除）、健康状态、会话粘性、模型清单与统计；
在管理页按泳道启用/停用，未启用协议的路径返回 404。每条上游记录只属于一个协议，
同一凭据勾选多个通道时表现为同源组下的多个协议口。

下游鉴权同时接受 `Authorization: Bearer <sk_own_*>` 与 `x-api-key: <sk_own_*>`（两者同时存在且不一致返回 401）。
原生 Anthropic 客户端直接把 base_url 指向网关、`ANTHROPIC_API_KEY` 填 `sk_own_*` 即可：

    ANTHROPIC_BASE_URL=http://127.0.0.1:10110
    ANTHROPIC_API_KEY=sk_own_...

`GET /v1/models` 不合并三路清单：带 `anthropic-version` 或仅 `x-api-key` 走 anthropic 泳道，
其余按主协议 / chat 优先选一条 OpenAI 泳道，只返回该泳道上游的清单。

详细设计见 [docs/HA-MULTIPROTOCOL-DESIGN.md](docs/HA-MULTIPROTOCOL-DESIGN.md)。

## 测试

```bat
python -m pytest tests -q
```
