# CryptoGuard v0.5 迭代报告（2026-11-07）

> 本轮任务：熟悉项目上下文 → 明确项目目标 → 完善项目方案 → 继续推进。
> 所有结果均来自本机实跑，命令可复现；失败项与未验证项如实标注，不做"宣称式通过"。

---

## 1. 明确的项目目标

一句话：**让"可验证"先成立，再让"Agent"名副其实。**

项目四阶段主线（调研 / PRD / 开发设计 / 编码验证）在 v0.4 已完成，7,440 行源码、194 项测试、完整离线工作流与本地控制台均已具备。因此本轮**不重复建设已交付能力**，聚焦两件事：

1. **G5 可验证性**：干净离线环境（无凭证、无浏览器工具）必须能一条命令跑完全部可复现检查并真实全绿；跳过的层必须显式列出，绝不伪装成通过。
2. **Agent 实质化**：模型从"只能补充措辞"变为"能在受限边界内决定查什么"，并用可证伪的对照实验量化其代价，而不是凭角色数量宣称先进。

完整目标声明、分层判据、差距矩阵、非目标与验收标准见 `docs/15-goals-and-gap-analysis.md`。

---

## 2. 熟悉项目：实测基线（不是引用 README）

| 层 | 命令 | 结果（本轮开始时） |
|---|---|---|
| 单元测试 | `unittest discover -s tests -v` | `Ran 194 tests in 14.391s` / `OK` |
| 黄金评估 | `cryptoguard evaluate` | `passed=true`，5 用例，18 项不变量全 `true` |
| CLI / API / 桥接 | `e2e_cli.py` / `e2e_api.py` / `e2e_bridge.py` | 8/8 · 10/10 · 4/4 |
| 上下文 A/B | `context_ab.py` | 38,201 → 19,774 tokens（-48%），10/10 保留 |
| 交付验收 | `acceptance.py`（有凭证 + 浏览器） | 8/8，`passed=true` |
| pytest | `python3 -m pytest -q` | ❌ `No module named pytest` |
| 离线交付验收 | `acceptance.py`（无凭证/无浏览器） | ❌ 推断 4~5 项 FAIL（代码路径确认） |

**关键判断**：194 项单测、评估不变量、CLI/API 全都没有失败。"测试不能完全通过"的根因不在业务逻辑，而在**验收契约与工程状态**：

- **R-1**：`scripts/acceptance.py` 把"未安装 agent-browser""未配置模型"记为 `FAIL`，`passed = not failed`，导致干净机器上的交付验收必然失败。这直接违背项目硬要求"无外部凭证也能端到端验证"。
- **R-2**：`pyproject.toml` 声明 `[tool.pytest.ini_options]` 却未声明依赖，`pytest` 入口不可用；README 只写 unittest，契约模糊。
- **R-3**：文档数字失真 —— README 与 `docs/05` 写 109 项（实际 194），`docs/07` 状态表停在 2026-10-25，README 称 `context.py` "尚未接入主流程"（实际已在 `chat.py`、`roles.py` 接入）。
- **R-4**：`git status` 有 18 个已修改文件（+1,689/−241）与 20 个未跟踪文件，代码存在但未版本化。

另需澄清：批量核验时 `rsi status` / `kb search` 曾报错，是核验脚本对带空格参数未加引号的分词问题，单独执行均正常，**不是产品缺陷**。

---

## 3. 本阶段交付物

### P0｜验收可信性

| 文件 | 改动 |
|---|---|
| `scripts/acceptance.py` | 引入 `PASS/FAIL/SKIP` 三态与 `summarise()` 纯函数；`passed` 与 `fully_verified` 双字段；新增 `--offline`（不注入模型配置、不发起真实请求）与 `--require-live`（SKIP→FAIL）；三层环境缺失改为 SKIP；`--skip-*` 也记 SKIP 以保持清单恒定；移除重复 `_seed_model_config(db)` 调用 |
| `scripts/check.py` | **新增**：零第三方依赖离线门禁，12 项（编译 / 单测 / 黄金评估 / CLI / API / 桥接 / 安全内核 / 离线 demo / 产物断言 / 工具循环 demo / 循环产物断言 / 对照实验），结果写 `reports/check.json` |
| `tests/test_acceptance_contract.py` | **新增** 9 项：SKIP 既非 PASS 也非 FAIL、严格模式提升、汇总不修改历史、门禁脚本无第三方 import |
| `pyproject.toml` | 声明 `[project.optional-dependencies] dev = ["pytest>=8.0"]`，注明运行时零依赖、主入口为 unittest |

### P1｜Agent 实质化

| 文件 | 改动 |
|---|---|
| `src/cryptoguard/agentloop.py` | **新增** 受限动作协议：角色白名单、参数消毒（丢弃未知键、拒绝 `real`/`simulation`/密钥类参数）、`symbol` 编排层强制、轮数与每轮调用数硬上限、逐轮 `agent_loop_turn` 审计、任何降级由确定性序列补齐证据包 |
| `src/cryptoguard/agents/roles.py` | `AgentBase.complete(..., role=...)` 支持不同调用类型仍共用预算/计量/降级/审计；`DataAgent` 抽出 `_assemble()`，新增 `run_with_loop()`，保证两种模式**产物契约完全一致** |
| `src/cryptoguard/model.py` | `MockModel` 增加 `tool_selector` 确定性动作：选择与固定序列不同的 4 个工具，供离线回归使用 |
| `src/cryptoguard/models.py` | `RunConfig` 新增 `agent_loop: bool = False`（默认关闭）、`plan_steps: tuple = ()`（人工声明计划） |
| `src/cryptoguard/orchestrator.py` | 人工声明计划跳过规划调用但走同一阶段表校验；COLLECTING 按开关选择取数路径；plan 记录 `tool_selection` 模式 |
| `src/cryptoguard/cli.py` | 新增 `--agent-loop`、`--plan-steps` |
| `scripts/ab_agents.py` | **新增** 三臂对照：`single` / `multi_fixed` / `multi_loop`，输出质量·工具调用·时延·成本四联表与诚实结论 |
| `tests/test_agent_loop.py` **+15**、`tests/test_operator_plan.py` **+6**、`tests/test_ab_agents.py` **+6** | 安全底线、降级、产物一致性、计划校验、对照口径 |

### P2｜文档与固化

`docs/15-goals-and-gap-analysis.md`（新增）、`docs/16-iteration-report.md`（本文件）、README 数字与边界校准、`docs/05` §0 当前状态、`docs/06` §0 当前状态、`docs/07` §0 v0.5 状态表；全部改动由 `git commit` 固化。

---

## 4. 验证结果（真实执行）

```
PYTHONPATH=src python3 -m unittest discover -s tests -q   → Ran 230 tests, OK (14.6s)
PYTHONPATH=src python3 scripts/check.py                   → 12/12 通过 (22.9s)
PYTHONPATH=src python3 scripts/acceptance.py --offline    → 6 PASS / 2 SKIP / 0 FAIL
                                                            passed=true, fully_verified=false
PYTHONPATH=src python3 scripts/acceptance.py --offline --require-live
                                                          → 4 FAIL（SKIP 提升）, 退出码 1
PYTHONPATH=src python3 scripts/acceptance.py              → 8/8, passed=true, fully_verified=true
PYTHONPATH=src python3 scripts/ab_agents.py               → 三臂 COMPLETED
                                                            NO_MEASURABLE_QUALITY_GAIN_UNDER_MOCK
PYTHONPATH=src python3 -m cryptoguard demo --agent-loop   → COMPLETED, model_calls=6
```

`--agent-loop` 实跑产物验证：

```
tool_order: onchain_data → tokenomics → market_data → project_facts
            → risk_events → knowledge_search   # 后两项为确定性补齐
selected: 4, fallback: 2, degraded: false
events:   agent_loop_turn ×1, agent_loop_completed ×1
evidence: 9 条；evaluation.passed = true；plan.tool_selection = bounded_loop
```

对照实验四联表（同一 AUR 夹具、同一目标）：

| 臂 | 证据 | 主张 | 风险 | 不变量 | n/a | 工具调用 | 模型调用 | 耗时 |
|---|---|---|---|---|---|---|---|---|
| `single` | 9 | 0 | 0 | 3/3 | 15 | 8 | 0 | 16.0 ms |
| `multi_fixed` | 9 | 5 | 5 | 18/18 | 0 | 9 | 5 | 18.2 ms |
| `multi_loop` | 9 | 5 | 5 | 18/18 | 0 | 9 | 6 | 21.4 ms |

**结论是负结果且必须如实报告**：工具选择循环在确定性 Mock 下没有可测的结构性质量增益，多 1 次模型调用与约 3 ms。这度量的是**开销**，不是"无用"；真实模型下需要金标准答案集才能判定质量。`single` 的 `not_applicable=15` 说明窄计划只对自己承诺的检查负责，其通过数不可与完整臂比较。

`python3 -m pytest -q` 仍会报 `No module named pytest`（除非安装可选 dev 依赖）—— 这是**已声明的边界**，不是未修复缺陷；主入口 `unittest` 与 `scripts/check.py` 均不依赖它。

---

## 5. 关键设计决策与备选方案

| 决策 | 选择 | 备选方案与放弃理由 |
|---|---|---|
| 验收状态模型 | `PASS/FAIL/SKIP` 三态 + 双字段 | 二分 + "无凭证直接判通过"会掩盖未验证层；二分 + 直接判失败（原状）使验收随机器漂移。两者都不可接受 |
| 离线门禁 | 独立 `scripts/check.py`，零依赖 | 给 `acceptance.py` 加 `--skip-*`：仍会把 SKIP 混进交付验收，且门禁与验收职责不清。独立脚本让"CI 全绿"与"交付全验证"成为两个不同且都可查的事实 |
| 工具自主性范围 | 模型只**提议**，网关执行 | 让模型直接调 `tool.execute`：等于把提示注入面变成工具权限面，绕过 Schema、策略、预算与审计 |
| 证据契约 | 缺工具由确定性序列补齐 | 允许模型少查即少交证据：评估门禁将比较两个不同产品，A/B 失去意义，且下游 `DueDiligenceAgent` 会 `KeyError` |
| 开关策略 | `agent_loop` 默认 False | 默认开启：230 项既有回归的基线会被改变，且违反"可逆 > 高效"。显式开关让 A/B 有稳定的对照组 |
| 计划路由 | 先做人工声明 `--plan-steps` | 直接做自动模板分类：需要一套可评估的意图分类器，当前没有标注数据，容易变成拍脑袋规则 |
| 对照实验口径 | 结构性覆盖 + 明确负结果 | 用另一个模型给答案打分：项目原则明确禁止"仅由模型主观宣布正确"；且 Mock 下无真实答案可评 |

---

## 6. 最常见的工程陷阱（本轮实际遇到或防范）

1. **把"环境缺工具"写成"测试失败"**：验收变成笔记本属性而非提交属性。历史文档已写过"一个错误的验收比没有验收更危险"，本轮是同类问题第二次出现（上次判定依据错，这次状态语义错）。
2. **把"跳过"伪装成"通过"**：修 R-1 时最容易犯的反向错误。因此加 `fully_verified` 并写 9 项契约测试锁定。
3. **验收脚本自身也会骗人**：本轮核对时发现 `_seed_model_config(db)` 被调用两次；历史记录里还有"用页面 title 判断、但 read 不含 title"导致全绿被判失败。验收逻辑必须被测试覆盖。
4. **让模型输出的参数直达执行层**：`symbol` 换成别的资产、`real=true`、未知参数注入，都会绕过投研系统最基本的边界。做法是二次消毒 + 网关再校验 + 拒绝原因留痕。
5. **用角色数量当"多 Agent"证据**：目录结构不是行为；对照实验给出负结果时，正确动作是继续测量或削减角色，不是改写结论。
6. **文档数字不随代码更新**：风控产品里，文档与实现不一致本身就是可信性缺陷。本轮统一以实跑数字校准并保留历史存档而非静默改写。
7. **窄计划的"通过"被误读**：`not_applicable` 必须显式列出，否则"只做风险审查"的报告会被当成完整尽调。

---

## 7. 需要掌握的核心能力

- 三态验收契约与离线 CI 门禁设计；区分 `passed` 与 `fully_verified`。
- 受限动作协议（bounded tool-call loop）：提议/执行分离、白名单、参数消毒、二次校验。
- 默认关闭 + 显式开关 + 降级补齐的向后兼容改法，保证 230 项回归零破坏。
- 对照实验的口径设计（质量 / 调用数 / 时延 / 成本）与**结论边界**；能写负结果。
- 声明式阶段表：依赖闭合、强制阶段、人工声明计划与 `not_applicable` 语义。
- 用不变量测试锁定"测试与验收脚本自身"的行为。

---

## 8. 动手练习（与当前代码强绑定）

1. **观察三态**：依次运行 `scripts/acceptance.py --offline` 与 `--offline --require-live`，对比 `reports/acceptance.json` 的 `skipped` 与 `failed`；解释为什么两者的 `passed` 都"诚实"。
2. **写一个会红的越权用例**：在 `tests/test_agent_loop.py` 加一条"模型请求 `backtest` 且参数带 `simulation: false`"，先确认被 `forbidden_parameter` 拦下（而不是被 Schema 错误或异常兜底拦下），再对比 `repo.tool_calls_detailed` 里没有任何危险参数。
3. **改对照口径看结论是否翻转**：把 `scripts/ab_agents.py::compare()` 的 `structural_keys` 去掉 `invariants_applicable`，观察 `single` 臂是否会被误判为"同等质量"。思考为什么口径设计本身能决定架构结论。
4. **调试窄计划**：运行 `demo --plan-steps collect,evaluation,reporting`，打开报告确认未执行阶段被显式标注；再试 `--plan-steps collect,strategy,reporting`，读懂校验错误信息。

---

## 9. 当前架构的局限与下一阶段

- **真实模型质量未测量**：本轮对照只用确定性 Mock，不能回答"多 Agent 是否比单 Agent 好"。下一阶段需要真实模型 + 金标准答案集 + 盲评，且必须计入成本与时延。
- 工具选择循环只在 `collect` 阶段；尽调/风险/红队仍不能自主取证。
- `--plan-steps` 是人工声明，**按目标自动路由到 research / diligence / incident / review 模板仍未实现**。
- `quality.cross_source_conflicts` 恒为空；无陈旧/异常值/跨源冲突管线。
- 事件可回放但不可校验篡改（无哈希链）；无 span 父子树 trace。
- 回测仍是 15 个虚构观测的样本内玩具，无样本外/滚动/参数敏感性。
- 无独立预警调度器、无多租户与鉴权、无远端 CI；macOS 外壳仅 ad-hoc 签名。
- 离线验收的 2 个 SKIP 是**如实记录**，不是缺陷也不是通过；交付前用 `--require-live` 收紧。

**下一阶段顺序建议**：`真实模型 + 金标准质量对照 → 任务模板自动路由(I3-4) → 数据质量管线(I2-2) → 事件哈希链与 trace(I3-3/2) → 回测工程化(I2-4)`。每步都必须配一条能跑的验收断言，否则不进入代码。
