# CryptoGuard

本地优先、可恢复、可审计的多 Agent 加密货币研究与投资风控系统，附带一个**本地研究台**（只读监督界面）。
默认完全离线，使用虚构 AUR / HLT 夹具；只读研究、回测和模拟，**没有真实下单、转账、授权或合约调用能力**。

## 已验证能力

- 研究目标 → 数据收集 → 项目尽调 → 独立风险审查 → 模拟策略 → 红队 → 自动评估 → 报告。
- **对话问答**：对本地知识库提问，答案必须带可解析引用；无依据时明确拒答，不猜测。
- **本地知识库（RAG）**：BM25 词法检索（中文 bigram）+ 覆盖率门槛 + 资产代码加权；支持文本 / URL / 研究报告入库。
- **记忆**：显式写入或模型抽取后人工确认；记忆只作背景，禁止当作证据引用，可随时删除。
- **递归自我改进（RSI）**：改进检索策略，评估器与安全内核冻结，只有指标提升且无子指标退化才采纳，可回滚。
- **确定性规则是底线，模型是增量**：规则命中的风险永远计算；模型输出必须带可解析的 evidence_id，否则被丢弃并计数。
- 九个统一工具：行情、链上、项目事实、代币经济学、风险事件、本地检索、回测、**DeepSeek 网页搜索/抓取**（可离线降级）。
- **DeepSeek `deepseek-flash`（V4.1-Flash）引擎**：真实 token 计量、人民币成本、JSON 修复重试、失败显式降级。
- SQLite 状态、版本化产物、检查点、审批、工具审计、事件回放与故障恢复；v1→v2 迁移阶梯。
- 步数、墙钟、工具调用、模型调用、token 与成本六类预算；**跨 resume 累计，不可绕过**。
- 提示注入隔离、秘密脱敏、真实资产操作硬拒绝；外部文本进入模型前被 `<untrusted_data>` 包裹。
- 评估分两层：**不变量**（与资产无关，决定通过与否）+ **黄金用例期望**（写在 `examples/eval_cases.json`）。
- t−1 信号 / t 日开盘执行、费用与滑点、复现哈希、报告原子写入。
- 本地研究台：运行队列、待处理队列、11 阶段流水线、证据链、风险矩阵、回测曲线、审计时间线、审批操作。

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
```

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
python3 -m cryptoguard tools                # 工具清单（模式/只读/模拟/网络）
python3 -m cryptoguard evaluate             # 黄金套件 v2：5 个用例
python3 -m unittest discover -s tests -v    # 109 项测试
```

## 代码导览

| 路径 | 职责 |
|---|---|
| `src/cryptoguard/cli.py` | 命令行、审批、恢复、回放、黄金评估、控制台入口 |
| `src/cryptoguard/orchestrator.py` | 状态机、检查点、预算、终止、故障注入 |
| `src/cryptoguard/agents/roles.py` | 数据、尽调、风险、策略、红队；规则底线 + 模型增量 + 引用校验 |
| `src/cryptoguard/tools/base.py` | 工具注册、Schema、权限、超时、重试、缓存、审计、**持久化预算计数** |
| `src/cryptoguard/tools/mock.py` | 7 个夹具工具，统一符号契约 |
| `src/cryptoguard/tools/web.py` | DeepSeek Search / Fetch（含离线同契约 Mock） |
| `src/cryptoguard/model.py` | 模型接口、`deepseek-flash` 适配器、token 计量与人民币定价 |
| `src/cryptoguard/storage.py` | SQLite 迁移阶梯、Run/产物/事件/工具/审批、聚合查询 |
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
| `examples/` | 虚构夹具、黄金研究用例、`kb_seed.json`、`rag_eval.json` |
| `tests/` | 109 项：不变量、预算、恢复、安全、DeepSeek 适配器、控制台 API、知识库、问答、RSI、外壳契约 |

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

## 当前边界

- 真实数据只有 DeepSeek 搜索/抓取一路，且默认关闭；行情、链上与项目事实仍为虚构夹具。
- 检索是**词法**（BM25），没有向量嵌入，同义改写召回不到；规模上限约 1 万切块。
- RSI 只改进检索策略（6 个基因），不改提示词、工具或模型权重；评估只看检索与拒答，不看答案文采。
- Agent 仍按固定顺序取数，模型不参与工具选择（I1-1 未做）；多 Agent 相对单 Agent 的质量增益尚未量化（I1-5 未做）。
- 无跨源冲突检测、无外部分布式队列、无多租户与鉴权；控制台与记忆都是本地单人使用。
- 回测仅 15 个虚构日观测，不构成有效策略研究。
- 杠杆、衍生品、跨链桥、低流动性资产和高收益 DeFi 可能造成快速或全部损失；重大资金、税务、法律与合规决策必须由对应专业人士确认。
