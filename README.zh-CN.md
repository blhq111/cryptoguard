# CryptoGuard

本地优先、可恢复、可审计的多 Agent 加密货币研究与投资风控系统，附带一个**本地研究台**（只读监督界面）。
默认完全离线，使用虚构 AUR / HLT 夹具；只读研究、回测和模拟，**没有真实下单、转账、授权或合约调用能力**。

## 已验证能力

- 研究目标 → 数据收集 → 项目尽调 → 独立风险审查 → 模拟策略 → 红队 → 自动评估 → 报告。
- **对话问答**：对本地知识库提问，答案必须带可解析引用；无依据时明确拒答，不猜测。问候与能力类问题走确定性快路径，不会被当成“无依据”而拒答。
- **模型服务商可在界面配置**：服务商 / 端点 / 模型 / 密钥，密钥写入 macOS Keychain（不可用时降级为 0600 文件），永不回显；「测试连接」发真实请求，不假设保存即可用。
- **macOS 原生应用**：`scripts/build_macos_app.sh` 产出 `dist/CryptoGuard.app`，Swift + WKWebView 壳在空闲端口拉起本地服务，壳内无业务逻辑。
- **本地知识库（RAG）**：BM25 词法检索（中文 bigram）+ 覆盖率门槛 + 资产代码加权；支持文本 / URL / 研究报告入库。
- **记忆**：显式写入或模型抽取后人工确认；记忆只作背景，禁止当作证据引用，可随时删除。
- **递归自我改进（RSI）**：改进检索策略，评估器与安全内核冻结，只有指标提升且无子指标退化才采纳，可回滚。
- **确定性规则是底线，模型是增量**：规则命中的风险永远计算；模型输出必须带可解析的 evidence_id，否则被丢弃并计数。
- 九个统一工具：行情、链上、项目事实、代币经济学、风险事件、本地检索、回测、**DeepSeek 网页搜索/抓取**（可离线降级）。
- **三类免密钥实时只读数据源**（`--enable-live-data`，默认关闭）：新闻 RSS 4 家、Blockchair 链级统计、OKX 永续合约 + CoinGecko 跨源价格校验；统一信封带来源/观测时间/新鲜度/口径/质量标记，冲突并列不取平均，源故障记显式缺口，**不以 Mock 冒充实时**。
- **录制回放**（`--live-replay`）：16 个真实端点响应可离线重放，恒标 `mode=replay`，使实时链路在 CI 与无凭证环境下可复现。
- **DeepSeek `deepseek-flash`（V4.1-Flash）引擎**：真实 token 计量、人民币成本、JSON 修复重试、失败显式降级。
- SQLite 状态、版本化产物、检查点、审批、工具审计、事件回放与故障恢复；v1→v6 迁移阶梯；事件哈希链 + `verify <run_id>` 篡改校验（事件、产物、报告文件三层）；五级 span 树 + `trace <run_id>`（含成本覆盖率 100% 校验）。
- 步数、墙钟、工具调用、模型调用、token 与成本六类预算；**跨 resume 累计，不可绕过**。
- 提示注入隔离、秘密脱敏、真实资产操作硬拒绝；外部文本进入模型前被 `<untrusted_data>` 包裹。
- 评估分两层：**不变量**（与资产无关，决定通过与否）+ **黄金用例期望**（写在 `examples/eval_cases.json`）。
- t−1 信号 / t 日开盘执行、费用与滑点、复现哈希、报告原子写入。
- 本地研究台：运行队列、待处理队列、11 阶段流水线、证据链、风险矩阵、回测曲线、审计时间线、审批操作。
- **模型代理桥**：`--model-provider bridge` 把推理交给外部 WorkBuddy 模型（文件桥、可审计、可录制回放）；超时或未命中时显式降级，不伪造结论。
- **可重复端到端测试**：`scripts/e2e_cli.py` / `e2e_api.py` / `e2e_bridge.py` 三套用例 + `context_ab.py` 上下文 A/B + `agent-browser` 真实点击，共 182 项检查。
- **计划驱动执行**：`plan.steps` 经声明式阶段表校验（依赖闭合、强制阶段、未知阶段拒绝）后驱动状态机；跳过阶段时评估按声明产物验收，未执行的检查记为 `not_applicable`，并强制 `plan_matches_execution` 一致。支持 `--plan-steps` 由人工声明窄计划（跳过规划调用，仍走同一校验）。
- **成本准入用最坏上界**：按 prompt 估算 + 模型输出上限计价，而非固定常数；缓存命中率由事件流聚合展示。
- **受限工具选择循环**（`--agent-loop`，默认关闭）：模型在角色白名单内**提议**工具调用，网关执行二次校验；`symbol` 由编排层强制、网络工具不在任何白名单、轮数与每轮调用数硬上限，任何降级都由确定性序列补齐证据包并标 `degraded`。
- **三态交付验收 + 零依赖离线门禁**：`PASS / FAIL / SKIP` 分开统计，`passed` 与 `fully_verified` 双字段；`scripts/check.py` 在纯标准库环境下一条命令跑完 12 层离线检查，无需凭证与浏览器。
- **可证伪的对照实验**：`scripts/ab_agents.py` 对 `single / multi_fixed / multi_loop` 三臂输出质量、工具调用、时延、成本四联表，并如实报告负结果。

## 快速开始

要求 Python 3.11+，运行时无第三方依赖。

```bash
export PYTHONPATH="$PWD/src"
python3 -m cryptoguard demo
```

输出包含 `COMPLETED`、Run ID、步数、模型调用数、token 与人民币成本；报告写入 `reports/<run_id>.md` 与 `.json`。

历史报告按月份归档在 `reports/archive/<年-月>/`，根目录只保留当前演示与最近运行的报告；`evaluate` 的汇总始终写到 `reports/evaluation-latest.json`。归档只是移动，可随时复原。

### 本地研究台（可视化）

```bash
python3 -m cryptoguard serve --open          # 默认 http://127.0.0.1:8787

bash scripts/build_macos_app.sh              # 打包为 macOS 应用
open dist/CryptoGuard.app

PYTHONPATH=src python3 scripts/acceptance.py             # 交付级验收：8 层一次跑完
PYTHONPATH=src python3 scripts/acceptance.py --offline    # 不注入模型配置、不发起真实请求
PYTHONPATH=src python3 scripts/check.py                  # 零依赖离线门禁：17 项
PYTHONPATH=src python3 scripts/ab_agents.py              # 三臂对照实验

# 实时公开数据（免密钥，默认关闭；不加开关则完全离线）
PYTHONPATH=src python3 -m cryptoguard demo --enable-live-data
PYTHONPATH=src python3 -m cryptoguard demo --enable-live-data --live-replay   # 离线回放
PYTHONPATH=src python3 -m cryptoguard live --limit 5                         # 直接查询实时快照
PYTHONPATH=src python3 -m cryptoguard live --live-replay --limit 5            # 离线快照查询
PYTHONPATH=src python3 -m cryptoguard tools --enable-live-data                # 查看工具清单
PYTHONPATH=src python3 scripts/record_live.py                                # 刷新回放夹具
```

验收覆盖单元测试、CLI、HTTP API、桥接降级、浏览器交互（8 视图 / 3 弹窗 / 全部输入框）、界面完整对话、以及真实模型的知识库内外问答。结果写入 `reports/acceptance.json`：三种状态 `PASS / FAIL / SKIP` 分开，`passed` 表示无失败，`fully_verified` 表示**既无失败也无跳过**；缺浏览器工具或缺凭证记 SKIP 而非 FAIL，`--require-live` 可将 SKIP 提升为 FAIL 用于交付前门禁。

`scripts/check.py` 是 CI / 干净克隆的主入口：只依赖标准库，依次跑编译、单测、黄金评估、三套端到端、安全内核断言、离线 demo、工具选择循环、对照实验、实时数据回放与事件链/产物/报告完整性篡改校验，共 17 项，结果写入 `reports/check.json`。

**实时数据边界（务必阅读）**：接入的是**市场上下文层**——行业新闻、BTC/ETH 链级统计、主流永续合约与跨源价格。研究标的（AUR / HLT）的价格、解锁、持币集中度、合约权限与治理事实**仍是虚构夹具**；报告头部把"夹具数据口径时间"与"实时数据观测范围"分列，避免混淆。设计与实测见 `docs/17-live-data-sources.md`。

界面：概览 · **对话** · **资料库** · 研究运行 · **记忆** · **自我改进** · 工具与权限 · 审计回放。

- 首次启动会自动载入 4 篇示例资料（虚构夹具），离线即可体验问答与检索。
- 只绑 `127.0.0.1`，无认证；绑定其他地址会打印明文警告。
- 可以在这里创建研究、审批、恢复、取消、下载报告；这些操作全部落审计（含操作者身份）。
- 页面顶部固定显示"无真实下单 · 无转账 · 无授权"。
- 交互自测：打开 `http://127.0.0.1:8787/?selftest=1`，会自动点击导航、全部视图、运行条目与新建按钮，并把结果写到页面底部（`SELFTEST-PASS` / `SELFTEST-FAIL`）。截图能证明"画出来了"，这个能证明"点得动"。
- 设计与调研结论见 `docs/08-console-design.md`；问答/记忆/RSI 见 `docs/09-chat-rag-memory-rsi.md`。

### 知识库与自我改进（命令行）

```bash
python3 -m cryptoguard kb seed                 # 载入示例资料
python3 -m cryptoguard kb search "解锁 流通量"  # 检索测试
python3 -m cryptoguard kb add-file notes.md    # 导入本地文件
python3 -m cryptoguard rsi status              # 基因组 / 指标 / 演化记录
python3 -m cryptoguard rsi run --generations 3 # 运行 1-3 代
```

### 使用 DeepSeek 引擎

```bash
export DEEPSEEK_API_KEY="sk-..."             # 不写进仓库、不写进 .env 提交
python3 -m cryptoguard run \
  --goal "评估虚构 AuroraDAO 的治理、代币经济学与合约权限风险" \
  --model-provider deepseek --model deepseek-flash \
  --enable-live-data --auto-approve --max-cost-cny 2
```

- 模型 ID 为 `deepseek-flash`（DeepSeek-V4.1-Flash-1017）；`ds-4.1-flash` 等别名会自动归一。
- `--enable-live-data` 才会调用 `POST /v1/tools/search`；未配置 key 时自动回落本地 Mock 并在报告标注。
- 成本按**高峰时段列表价**计量（flash：输入 2 元/M、输出 8 元/M、缓存命中 0.04 元/M），预算估算偏保守。
- 未配置 key 时一切功能仍可离线运行，Mock 模式零成本。

### 让模型选择工具 / 人工声明窄计划（均为显式开关）

```bash
# 默认关闭：确定性固定序列，作为回归基线
python3 -m cryptoguard demo --agent-loop

# 只做「采集 → 评估 → 报告」：跳过规划调用，仍经同一阶段表校验
python3 -m cryptoguard demo --plan-steps collect,evaluation,reporting
```

`--agent-loop` 只让模型**提议**工具；角色白名单、参数 Schema、策略内核、预算、审计全部仍由 `ToolGateway` 决定。模型不能切换研究标的、开启实时数据或触及真实资产操作。跳过的工具由确定性序列补齐，因此产物契约与固定序列完全一致。`--plan-steps` 的窄计划会明确把未执行的检查记为 `not_applicable`，不会伪装成"全部通过"。

### 人工审批流程

```bash
python3 -m cryptoguard run --goal "研究虚构 AuroraDAO 的治理与代币风险"
# 默认停在 AWAITING_APPROVAL，此时没有调用任何业务工具
python3 -m cryptoguard approve <run_id> --actor local-researcher --resume
```

`demo` / `--auto-approve` 只显式批准研究计划，不代表风险审批，更不授权真实交易。

### 故障与恢复

```bash
python3 -m cryptoguard run --auto-approve --fail-tool-once market_data
python3 -m cryptoguard run --auto-approve --crash-after collection
python3 -m cryptoguard list
python3 -m cryptoguard resume <run_id>
```

### 审计、测试与评估

```bash
python3 -m cryptoguard show <run_id>        # 状态 + 产物清单
python3 -m cryptoguard replay <run_id>      # 事件、工具调用、审批
python3 -m cryptoguard verify <run_id>      # 校验事件哈希链、产物摘要与报告文件
python3 -m cryptoguard trace <run_id>       # 输出五级 span 树、耗时与成本覆盖率
python3 -m cryptoguard tools                # 工具清单（模式/只读/模拟/网络）
python3 -m cryptoguard evaluate             # 黄金套件 v2：5 个用例
python3 -m unittest discover -s tests -v    # 277 项测试（主测试入口）
```

项目运行时零第三方依赖，测试主入口是标准库 `unittest`。若偏好 pytest，先 `pip install -e '.[dev]'`（可选开发依赖），再运行 `pytest`；`pyproject.toml` 的 pytest 配置只是兼容项，不是必需入口。

## 代码导览

| 路径 | 职责 |
|---|---|
| `src/cryptoguard/cli.py` | 命令行、审批、恢复、回放、黄金评估、控制台入口 |
| `src/cryptoguard/orchestrator.py` | 状态机、检查点、预算、终止、故障注入；人工声明计划与工具循环开关 |
| `src/cryptoguard/stages.py` | 声明式阶段表：依赖、强制阶段、计划校验与产物验收 |
| `src/cryptoguard/agentloop.py` | **受限动作协议**：角色白名单、参数消毒、轮数上限、降级补齐、逐轮审计 |
| `src/cryptoguard/agents/roles.py` | 数据、尽调、风险、策略、红队；规则底线 + 模型增量 + 引用校验 |
| `src/cryptoguard/tools/base.py` | 工具注册、Schema、权限、超时、重试、缓存、审计、**持久化预算计数** |
| `src/cryptoguard/tools/mock.py` | 7 个夹具工具，统一符号契约 |
| `src/cryptoguard/tools/web.py` | DeepSeek Search / Fetch（含离线同契约 Mock） |
| `src/cryptoguard/tools/live.py` | **实时只读适配层**：统一信封、URL 白名单、限流/超时/重试/缓存、新闻/链上/衍生品、跨源冲突、replay |
| `src/cryptoguard/model.py` | 模型接口、`deepseek-flash` 适配器、token 计量与人民币定价 |
| `src/cryptoguard/storage.py` | SQLite 迁移阶梯（v6）、Run/产物/事件/工具/审批、聚合查询、事件哈希链写入 |
| `src/cryptoguard/integrity.py` | 事件哈希链、产物摘要与报告文件的完整性校验 |
| `src/cryptoguard/trace.py` | 五级 span 树（run/stage/agent/tool/model）、成本覆盖率与持久化 |
| `src/cryptoguard/evaluation.py` | 不变量检查 + 黄金用例期望 + 交付检查 |
| `src/cryptoguard/backtest.py` | 无前视执行的确定性回测 |
| `src/cryptoguard/reporting.py` | Markdown/JSON 报告，原子写入 + SHA-256 |
| `src/cryptoguard/webapp.py` | 本地 HTTP 服务：只读视图 + 研究生命周期写接口 + 对话/资料库/记忆/RSI 接口 |
| `src/cryptoguard/kb.py` | 知识库：切块、BM25 索引、覆盖率门槛、资产加权 |
| `src/cryptoguard/chat.py` | 问答：检索→引用→作答；llm / 检索摘要 / 拒答 三路 |
| `src/cryptoguard/memory.py` | 长期记忆：显式/抽取写入、召回、确认与删除 |
| `src/cryptoguard/rsi.py` | 递归自我改进：基因组、算子权重、冻结评估、采纳与回滚 |
| `src/cryptoguard/services.py` | 组合根：把上面四者装配成一套服务 |
| `src/cryptoguard/web/` | 前端（原生 HTML/CSS/JS + 手写 SVG，无 CDN） |
| `scripts/check.py` | 零依赖离线门禁（17 项），CI / 干净克隆主入口 |
| `scripts/acceptance.py` | 交付级 8 层验收，PASS/FAIL/SKIP 三态 |
| `scripts/ab_agents.py` | 三臂对照实验（质量/调用数/时延/成本） |
| `scripts/record_live.py` | 从真实公开端点录制回放夹具 |
| `examples/live_replay.json` | 16 个真实响应快照（离线回放用，恒标 `replay`） |
| `examples/` | 虚构夹具、黄金研究用例、`kb_seed.json`、`rag_eval.json`、实时回放快照 |
| `tests/` | 277 项：不变量、预算、恢复、安全、DeepSeek 适配器、控制台 API、知识库、问答、RSI、外壳契约、验收契约、工具循环、人工计划、对照实验、实时数据源契约、事件链完整性、五级 trace |

完整调用链：

```text
CLI.run/demo  ──► Orchestrator.create ──► [审批闸门] ──► Orchestrator.resume
                                                          │
   ┌──────────────────────────────────────────────────────┘
   ▼
DataAgent（5 个夹具工具 + 本地检索 + web_search）
   ▼
DueDiligenceAgent（规则计算 + 模型主张，引用不可解析即丢弃）
   ▼
RiskSecurityAgent（规则命中为底线 + 模型补充风险）
   ▼
StrategyAgent + BacktestTool（可证伪假设、情景、模拟阻断）
   ▼
RedTeamAgent（引用检查、前视检查、注入隔离、反例）
   ▼
evaluate_workflow（不变量 + 声明期望）──► render_report（原子写入）──► COMPLETED
```

## 配置

复制 `.env.example` 中的变量到环境或自行管理；项目不会自动读取 `.env`。常用变量：

- `CRYPTOGUARD_DB_PATH`、`CRYPTOGUARD_REPORT_DIR`
- `CRYPTOGUARD_MODEL_PROVIDER=mock|deepseek`
- `DEEPSEEK_API_KEY`、`DEEPSEEK_BASE_URL`、`DEEPSEEK_MODEL`
- `CRYPTOGUARD_LLM_ESTIMATE_CNY`（单次调用预算估值，不是账单）

真实密钥只从环境读取，不写入 Run 配置、不写入数据库、不进日志。启用外部模型前须评估数据出域与隐私。

## 文档

1. `docs/01-research.md`：业界调研、能力边界、选型与演进。
2. `docs/02-prd.md`：完整产品 PRD 与指标。
3. `docs/03-design.md`：架构、工具、状态、恢复、安全、评估和部署设计。
4. `docs/04-learning.md`：阶段教学、调用链、练习和学习路线。
5. `docs/05-test-report.md`：51 项测试的实际命令与结果。
6. `docs/06-evaluation-report.md`：不变量口径、黄金套件结果、未测项。
7. `docs/07-iteration-plan.md`：缺陷清单、优先级矩阵、迭代路线与**实施状态**。
8. `docs/08-console-design.md`：界面调研、设计原则、视觉系统与安全边界。
9. `docs/09-chat-rag-memory-rsi.md`：问答、知识库、记忆与递归自我改进的设计与实测。
10. `docs/10-context-engineering-review.md`：上下文工程复盘（Inline/Spill、链式召回、前缀缓存），含代码级诊断、实测压缩数据与改进路线。`context.py` 后续已接入 `chat.py`（四分区预算）与 `DueDiligenceAgent`（不可信文本装配），接入证据见 `docs/13-remediation-report.md` §4–5。
11. `docs/11-e2e-test-plan.md`：端到端测试方案（7 层 30+ 用例）与逐条真实执行记录、缺陷登记。
12. `docs/12-e2e-closure-report.md`：测试→模型代理→浏览器→迭代的全链路闭环报告。
13. `docs/13-remediation-report.md`：两个 P0（计划不生效、成本假精度）+ 登记缺陷 + 四项工程债的修复报告与证据。
14. `docs/14-desktop-and-model-config.md`：对话意图分流、模型服务商配置与密钥存储、本地 WorkBuddy 接入范围、macOS 应用打包。
15. `docs/15-goals-and-gap-analysis.md`：**目标声明与差距分析（v0.5）**——实测基线、"测试不能通过"的根因、差距矩阵、本轮范围与验收判据。
16. `docs/16-iteration-report.md`：本轮交付与验证报告，含关键决策、工程陷阱、能力清单、动手练习与下一阶段方向。
17. `docs/17-live-data-sources.md`：**实时只读数据源接入**——可达性实测、统一信封、口径与跨源冲突、降级矩阵、安全合规、验证结果与教学。

## 当前边界

- 真实数据包含免密钥公开源（新闻 / 链级统计 / 主流永续与聚合价）与需密钥的 DeepSeek 搜索，全部默认关闭；**研究标的的基本面、代币经济学、持币集中度与合约权限仍为虚构夹具**，详见 `docs/17` §0 与 §8.5。
- 检索是**词法**（BM25），没有向量嵌入，同义改写召回不到；规模上限约 1 万切块。
- RSI 只改进检索策略（6 个基因），不改提示词、工具或模型权重；评估只看检索与拒答，不看答案文采。
- 工具选择循环（I1-1）已在 `collect` 阶段实现但**默认关闭**，尚未扩展到尽调/风险角色的自主取证；对照实验（I1-5）目前只有确定性 Mock 下的结构性口径，**真实模型的质量增益仍未测量**，不得据现有结果宣称"多 Agent 更优"。
- 事件链为本地哈希篡改证据（非签名账本，见 `docs/18-event-integrity.md`）；无样本外回测、无独立预警调度器、无任务模板路由；无外部分布式队列、无多租户与鉴权，控制台与记忆都是本地单人使用。
- 回测仅 15 个虚构日观测，不构成有效策略研究。
- 杠杆、衍生品、跨链桥、低流动性资产和高收益 DeFi 可能造成快速或全部损失；重大资金、税务、法律与合规决策必须由对应专业人士确认。
