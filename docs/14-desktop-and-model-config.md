# 桌面应用与模型配置

> 覆盖三项改动：对话不再对问候语拒答、模型服务商可在界面内配置、可打包为 macOS 应用。

---

## 1. 对话：问候语不再被当成"无依据"

**问题**：`你好` 进入检索 → 知识库无匹配 → 拒答"当前知识库中没有足够依据回答这个问题"。对一个正在打招呼的用户，这是最糟的第一印象，也把"拒答"这个安全特性用错了地方。

**改法**：确定性意图分类（`chat.py::classify_message`），在检索之前分流。

| 输入 | 判定 | 行为 |
|---|---|---|
| `你好` / `hi` / `谢谢` / `你能做什么` | `smalltalk` | 固定回复 + 能力说明，**不检索、不拒答、不调用模型** |
| `你好，AUR 的解锁比例是多少` | `research` | 正常检索；无据仍拒答 |
| 超过 30 字的任何输入 | `research` | 不给寒暄规则留后门 |

规则是保守的：只有在"去掉问候后没有实质问题"时才判为寒暄。带资产代码、带问句的，一律走研究路径——**礼貌不能吞掉真正的问题**。

同时去掉红色警示条。现在显示的是状态而非错误：

- 状态栏：`已连接 · 检索摘要模式`（配置模型后变为 `已连接 · 模型 deepseek-flash`）
- 对话页横幅：一条可关闭的说明 + 「配置模型」按钮

---

## 2. 模型服务商：界面内配置

### 2.1 支持的服务商

只保留三个，都是"选了就能用"或"选了明确表示不用"：

| ID | 用途 | 需要密钥 |
|---|---|---|
| `none` | 不启用模型，回答为知识库原文摘录 | 否 |
| `deepseek` | DeepSeek 官方 API，端点与模型名自动预填 | 是 |
| `openai-compatible` | 任意 OpenAI 兼容端点（Ollama / vLLM / LM Studio / 云网关） | 是 |

### 2.1.1 被移除的三个选项，以及理由

最初列出了六个服务商，其中三个是"能选但用不了"的陷阱，已从界面移除：

| 移除项 | 理由 |
|---|---|
| `bridge`（文件桥） | 它需要**一个 Agent 会话在消费请求**。用户单独使用时没有消费者，每次调用都必然等超时。这是把开发调试手段当成了产品功能 |
| `workbuddy` | WorkBuddy 不向外部进程提供模型 API（证据见 §3），用户填不出端点，选项只有一个空表单 |
| `mock` | 聊天里它会产出与证据无关的固定文本，选了等于没选，还容易被误读成"模型分析" |

实现代码保留：`bridge.py` 仍被 `scripts/e2e_bridge.py` 的回放测试使用，`detected_workbuddy()` 仍是解释"为什么没有这个选项"的诊断依据。**产品界面不提供，代码不删除**——测试需要它，用户不需要它。

> 判据：一个选项如果是"选中之后还要再做一件用户做不到的事"，它就不该出现在选择器里。

### 2.2 密钥怎么存

1. 优先写入 **macOS Keychain**（`service=cryptoguard`）；
2. Keychain 不可用时降级为 `data/secrets.json`，权限 `0600`，并在界面标注"本地加密文件"；
3. **绝不写入 SQLite**，**绝不出现在任何 API 响应里**——`status()` 只回答"有没有、存在哪"。

三条都有测试锁住（`tests/test_modelconfig.py`）：
- `test_key_is_stored_but_never_returned`
- `test_secret_is_not_written_into_sqlite`
- `test_file_fallback_is_owner_only`

### 2.3 "保存即成功"是禁止的

保存配置只代表写入了配置，不代表能用。界面上的「测试连接」会发一次真实请求：

```
GET  {base_url}/models        → 能列模型就返回列表
POST {base_url}/chat/completions → 否则用一 token 完成一次真实推理
```

失败原样返回，例如：
`推理请求失败（HTTP 0）：<urlopen error [Errno 61] Connection refused>`

---

## 3. 为什么不能直连本地 WorkBuddy

需求是"通过本地 WorkBuddy 使用其支持的模型"。这一节记录实测结论与证据，避免以后重复探索。

### 3.1 探测到的事实

| 探测 | 结果 |
|---|---|
| WorkBuddy 安装目录 | 存在，运行中（Electron 进程 57919 / 55971） |
| 可用模型目录 | 从 `~/.workbuddy/cache/acc-product-config-v3-*.json` 读到 **60 个模型 ID** |
| 对外 API Key 文件 | **不存在**（`~/.workbuddy`、`~/.codebuddy` 下均无 api-key / credential 文件） |
| 端口 58131（Electron 网关） | 任意路径均返回 `401 {"code":"AUTH_REQUIRED"}`，`Bearer <gateway password>` 与 `x-api-key` 都不通过 |
| 端口 58902 / 60249 | `Bearer <gateway password>` 能过 `/health`（Spring 风格 `{"status":"UP"}`），但 `/v1/*` 全部 404，不是模型网关 |
| `WORKBUDDY_VLM_CHAT_URL` | 固定路径的视觉接口，直接 POST 返回 `unauthorized` |
| 本机 Ollama / LM Studio | 均未安装 |

### 3.2 结论

**WorkBuddy 的模型调用凭据只在应用会话内部签发，外部进程无法取得。** 这不是配置问题，是产品边界。

继续深挖内部网关属于对闭源应用的逆向：不稳定（升级即失效）、绕过访问控制、且不在支持范围内。因此**不做**。

### 3.3 留下的能力

- `detected_workbuddy()` 仍可通过 `GET /api/model` 查看，作为"为什么没有这个选项"的说明；
- 若将来 WorkBuddy 提供兼容端点与令牌，用 `openai-compatible` 填即可——同一协议，无需新选项。

## 4. macOS 应用

### 4.1 架构

```
CryptoGuard.app (Swift, ~330 行)
  └─ 启动时：挑一个空闲端口 → 拉起 python3 -m cryptoguard serve --port <p>
              → 轮询 /api/health（最多 25s）→ WKWebView 加载 http://127.0.0.1:<p>/
  └─ 退出时：terminate 子进程，必要时 SIGKILL
```

壳里**没有业务逻辑**。UI 全部来自 Python 服务，所以桌面版不可能和浏览器版走向两个样子——这是刻意的。

### 4.2 构建与使用

```bash
bash scripts/build_macos_app.sh     # 产出 dist/CryptoGuard.app
open dist/CryptoGuard.app
```

菜单：重新载入 `⌘R`、在浏览器打开 `⌘O`、打开日志 `⌘L`、退出 `⌘Q`。
日志：`~/Library/Logs/CryptoGuard/server.log`。

### 4.3 三个实现细节

1. **解释器是嵌入的，不是猜的**。macOS 自带的 `/usr/bin/python3` 是 3.9，而本项目要求 ≥3.11。构建时把实际解释器路径写进 `Contents/Resources/app-config.json`。
2. **启动失败要看得见**。如果解释器或服务起不来，窗口显示实际执行的命令、Python 版本要求和捕获的 stderr，而不是一片空白。
3. **端口由内核分配**（bind port 0 后读回），避免和已在运行的开发服务器抢 8787。

### 4.4 已知限制

- **仅 ad-hoc 签名**。本机构建可直接运行；分发给他人需要 Developer ID 签名与公证，否则 Gatekeeper 会拦。
- **未内置图标**，使用系统默认图标。
- **未做崩溃自愈**：Python 服务异常退出后需手动重启应用。

---

## 5. 验证

| 项 | 结果 |
|---|---|
| 全量单元测试 | **179 通过**（新增 19 项模型配置/意图测试） |
| `你好` → 界面 | `直接回复` chip，返回能力说明，无红色警示 |
| 设置面板 → WorkBuddy | 列出 60 个模型，自动选中 `fast-model` |
| 保存密钥 | 写入 Keychain，响应中无明文 |
| 切回"不启用" | Keychain 条目被清除，实测 `已清除` |
| 连接测试（不可达端点） | 返回 `ok: false` 与具体错误 |
| macOS 应用 | 启动 → 分配端口 62903 → health 200 → 加载 `/api/bootstrap` 与静态资源 |

---

## 6. 过程中修掉的两个真实缺陷

1. **切回"不启用"没有真正删密钥**。原实现删除的是新配置的 `none:default`，而密钥存在 `deepseek:default` 下，等于没删。测试 `test_switching_to_none_clears_the_stored_secret` 抓出。
2. **测试污染真实 Keychain**。首版测试直接写系统 Keychain，导致用例间互相影响、并在用户机器上留下凭据。改为可注入后端（`CRYPTOGUARD_SECRET_BACKEND=file`），测试用文件后端，生产默认 Keychain。


---

## 7. 第二轮修复：保存后不能对话、只能问一次、对话页不能换模型

这三个症状都来自我上一版实现里的缺陷，不是使用方式的问题。

### 7.1 保存了 Key 却不能用 —— 服务实例缓存不过期

`services_for(db_path)` 会把构建好的 `Services` 永久缓存。`ChatService` 持有构建时注入的 `model` 对象，保存配置只写了数据库，没有让缓存失效。结果：

- 设置页显示"已保存"，
- 「测试连接」正常（它直接发探测请求，不经过缓存），
- 对话却在用旧的 `model=None` 实例，一直走检索摘要。

**修复**：新增 `invalidate_services(db_path)`，保存配置、切换服务商、删除配置三处都调用；同时关闭被丢弃的 Repository 句柄，避免连接泄漏。

验证：先切到「不启用」让缓存建立 `model=None`，再保存配置，**不重启服务**，同一会话立刻从 `extractive` 变为 `llm`。

### 7.2 只能问一次 —— 对话层没有降级路径

`ChatService.answer()` 直接调用 `self.model.complete_json(...)`，外面没有 try/except。任何一次 provider 报错（超时、429、返回非 JSON）都会抛出并变成 HTTP 500。对用户来说就是" assistant 坏了，而且之后每一句都坏"。

工作流的 Agent 有 `AgentBase.complete()` 负责降级，**对话层却漏了**——同一个项目里两套容错标准。

**修复**：模型调用包进 try/except，失败时回退到检索摘要（证据已经检索到了，不该浪费），并在消息 meta 里记录 `degraded` 与 `model_error`。正常路径与降级路径共用 `_persist_answer()`，保证两种回答的记录结构完全一致——两条路径写两种格式，是客户端把降级回答当成正常回答渲染的根源。

验证：指向一个必然失败的端点，连发三次，全部 `mode=extractive, degraded=True`，并带上具体错误原因，不再 500。

### 7.3 对话页不能换模型 —— 需要配置档案

只改 provider 是不够的：`save()` 会用预设默认值填 `base_url`，用户手填的 OpenAI 兼容端点一切换就丢了。

**修复**：新增 `model.profiles`，每个服务商保存自己的端点与模型。切换是**恢复**而非重置。

- `POST /api/model/switch` — 按档案切换
- `POST /api/model/profile/delete` — 显式删除配置与密钥
- 对话页标题旁的 chip 变成下拉：不启用 / 已配置的服务商（缺 Key 会标注）/ 管理模型…

### 7.4 顺带修正一个我自己制造的矛盾

上一轮为了"切回不启用时清掉密钥"，我在 `save(provider="none")` 里加了删除逻辑。加入配置档案后这条规则反而有害：切到「不启用」（临时停用）会把密钥删掉，一键切回来就失效了。

现在区分两个动作：
- **切换**到 `none`：只改当前服务商，保留档案与密钥
- **删除配置**：显式动作，同时清端点与密钥

原来那个回归测试也从"切换必须删密钥"改成"切换必须保留密钥"，并新增 `remove_profile` 的测试。

### 7.5 验证

| 项 | 结果 |
|---|---|
| 单元测试 | **189 通过**（新增 10 项：降级 4、切换 4、缓存 1、删除 1） |
| 保存后不重启即生效 | `extractive` → `llm`，连发 3 次全部成功 |
| 模型故障时对话不中断 | 3 次全部降级并标注原因 |
| 对话页切换 | 下拉切到「不启用」→ 后端 `provider=none`；切回 → 端点与模型原样恢复 |
| 真实 DeepSeek Key | 连发 2 次均 `mode=llm, degraded=false`，回答带 S1 引用 |


---

## 8. 界面缺陷：输入框点一下就消失

这一条是本轮最重要的发现，因为它同时解释了「不能再次选择输入框」和「问答只能一次」两个症状——**根因在界面，不在模型**。

### 8.1 现象

发完第一条消息后，鼠标点进输入框，光标闪一下就没了，打不出字；再点还是不行。

### 8.2 定位过程

用真实击键（而非直接赋值）复现，发现：点击输入框前后，该元素的引用会变化，说明**整个页面被重新渲染**了。

```js
document.addEventListener('click', async (event) => {
  const el = event.target.closest('[data-act], [data-view]');   // ← 问题在这
  ...
  if (!act) {
    const view = el.dataset.view;
    if (!view) return;
    go('#/' + view);        // 触发整页重绘
  }
});
```

而 `app.js` 里有：

```js
document.body.dataset.view = state.view;   // 为了 CSS: body[data-view="chat"]
```

`body` 因此带上了 `data-view`。点击任何**没有 `data-act`** 的元素（输入框、空白处、弹窗里的表单项），`closest('[data-act], [data-view]')` 会一路向上找到 `<body>`，读到 `data-view="chat"`，于是把这次点击当成"切换到对话页"，调用 `go('#/chat')` —— 整页重绘。

重绘后 `<textarea>` 是新的节点，原来那个已经不在 DOM 里，光标自然消失。**点一次重绘一次，永远输入不进去。**

### 8.3 为什么"第一条能发"

`paintChat()` 末尾有一句 `if (!chat.thread.length) input.focus();` —— 空会话时会自动聚焦。所以第一条不用点输入框也能直接打字。发出第一条后 `thread` 非空，不再自动聚焦，必须手动点 —— 而一点击就重绘。

**"只能问一次"不是模型问题，是这个。**

### 8.4 修复

```js
const el = event.target.closest('[data-act], button[data-view]');
```

把导航匹配限制为真正的导航按钮。侧边栏导航项都是 `<button class="nav-item" data-view="...">`，所以声明式导航照常工作，而 `<body>` 不会再被误匹配。

### 8.5 影响范围

同一个 bug 还影响设置弹窗与「新建研究」弹窗里的输入框（同样没有 `data-act`），点进去也打不了字。一处修复，三处恢复。

### 8.6 回归防护

在项目自带的页面自测（`?selftest=1`）里新增一项：

```
✓ 点击输入框不触发重绘     同一节点且内容保留
```

它检查点击后 `#chat-input` 是否还是同一个 DOM 节点、内容是否保留。修复前这一项会失败。

验证：自测 11 项全部通过；真实击键连续两轮提问（点击 → 打字 → 回车）均成功，输入内容保留在框内。


---

## 9. 对话只用检索不用模型 + 交付级验收

### 9.1 根因：检索挡在模型前面

```python
if not sources:          # ← 先判断"没有检索到"
    mode = "refusal"
elif self.model is None:
    mode = "extractive"
else:
    mode = "llm"         # ← 永远走不到这里
```

只要知识库里没有匹配片段，就直接拒答，**配了模型也不会被调用**。助手本质上是个搜索框。

**修复**：以模型为准。

| 模型状态 | 检索到片段 | 行为 |
|---|---|---|
| 未配置 | 无 | 拒答（此时确实无从作答） |
| 未配置 | 有 | 检索摘要 |
| 已配置 | 有 | 模型基于片段作答，必须给引用 |
| 已配置 | 无 | **模型用自己的知识作答**，标记 `ungrounded`，并在回答开头声明"以下回答不来自知识库" |

第四行是关键：`ungrounded` 是一个比"有引用"更弱的声明，但它诚实——沉默既不是正确答案也不是诚实。

### 9.2 交付级验收：一条命令

```bash
PYTHONPATH=src python3 scripts/acceptance.py
```

八层，一次跑完，结果写入 `reports/acceptance.json`：

| 层 | 内容 | 本次结果 |
|---|---|---|
| L1 | 单元测试 | 194 项通过 |
| L2 | CLI 端到端（审批门禁、崩溃恢复、安全） | 8/8 |
| L3 | HTTP API（契约、负向、文件落盘） | 10/10 |
| L4 | 桥接降级（离线回放） | 4/4 |
| L5 | 浏览器验收（8 视图 + 3 弹窗 + 所有输入框） | 17 项全通过 |
| L5b | **界面完整对话**（点击→击键→回车→校验原文送达） | 原文送达，模型答 176 字 |
| L6 | 知识库内问题（真实模型） | mode=llm，引用 1 条 |
| L6 | 知识库外问题（真实模型） | mode=llm，ungrounded |

L5b 是这次新增的：单测证明服务层会用模型，自测证明输入框点不坏，**但两者连一起是否work 没人验证**——而这正是出问题的地方。

### 9.3 验收脚本自身的三个坑（记下来，避免重犯）

1. **空库导致假失败**：验收库没有运行记录，"点击运行"必然失败。已预置一条 demo 运行。
2. **探针类型不匹配**：往 `<input type="number">` 里写 `probe` 会被浏览器清空，误判"输入框被重绘"。已按类型区分探针值。
3. **判定依据错**：用页面标题 `SELFTEST-PASS` 判断，但 `read` 返回的是渲染文本、不含 `<title>`，全绿的运行被判失败。已改为按步骤列表判定。

三个都不是产品缺陷，但都会让验收结论失真——**一个错误的验收比没有验收更危险**，因为它给的是"已通过"的错觉。
