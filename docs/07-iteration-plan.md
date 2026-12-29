# CryptoGuard 迭代规划与优化方案

> 版本：v1（2026-10-25）｜基线：`src/` 17 个模块 1,316 行、17 个测试全绿、`demo` 端到端 0.23s / 10 步 / 3 次模型调用
> 本文所有"缺陷"均来自对当前代码的实际运行验证，命令与输出见第 3 节。不引用文档自述能力。

## 0. 当前实施状态（v0.5，2026-11-07）

> 本文件第 1–10 节是 **v0.1/v0.2 时期的历史规划与缺陷清单**，作为决策记录保留。下方 §0.0 的状态表停在 2026-10-25，不代表当前状态。**当前事实以本节与 `docs/15-goals-and-gap-analysis.md` 为准。**

第 3 节登记的 D-1～D-6 缺陷早已全部修复并有回归测试守护（见 `docs/05-test-report.md` §0）。本轮（v0.5）针对的是"验收可信性"与"Agent 实质化"两类新缺口：

> **v0.7-dev 更新（2026-12-29）**：I3-3「事件哈希链与篡改校验」已实施——schema v5、`cryptoguard verify <run_id>`、产物与报告文件三层校验、14 项新测试、离线门禁 16/16；详见 `docs/18-event-integrity.md`。下表 I3-2/3 的"❌ 未做"仅代表 v0.5 时的状态，I3-2（trace 层级 span 树）仍未做。

| 项 | v0.5 状态 | 证据 / 边界 |
|---|---|---|
| V-1 离线交付验收失败（把 SKIP 写成 FAIL） | ✅ 完成 | `scripts/acceptance.py` 三态 + `passed`/`fully_verified` 双字段；`--offline` 6 PASS / 2 SKIP / 0 FAIL |
| V-2 测试入口与 CI 门禁 | ✅ 完成 | `scripts/check.py` 12/12，零第三方依赖；`pyproject.toml` 声明可选 dev 依赖 |
| I1-1 工具调用循环 | ✅ 完成（**默认关闭**） | `src/cryptoguard/agentloop.py`，`--agent-loop`；白名单、参数消毒、symbol 强制、轮数上限、降级补齐、逐轮审计；15 项测试 |
| I1-5 多 Agent 对照实验 | ⚠️ 部分完成 | `scripts/ab_agents.py` 三臂四联表；**确定性 Mock 下为负结果**，真实模型质量增益仍未测量，不得宣称多 Agent 更优 |
| I3-4 任务模板路由 | ⚠️ 部分完成 | 新增 `--plan-steps` 人工声明窄计划（经同一阶段表校验、跳过规划调用）；**按目标自动路由模板仍未做** |
| I3-5 CI 门禁 | ✅ 离线部分完成 | `scripts/check.py` 覆盖编译/单测/评估/三套 e2e/安全/两种 demo/对照；未接 Git Hook 或远端 CI |
| I2-2 跨源冲突检测 | ❌ 未做 | `quality.cross_source_conflicts` 仍恒为空 |
| I3-2 / I3-3 trace 层级、事件哈希链 | ⚠️ 部分 | v0.5 时均未做；v0.7-dev 已完成 I3-3 事件哈希链与 `verify`（见 `docs/18`），I3-2 span 父子树仍未做 |
| I2-4 回测工程化 | ❌ 未做 | 仍为 15 个虚构观测的样本内玩具 |
| I2-5 独立监控与预警调度 | ❌ 未做 | 无事件驱动路径 |

下一阶段顺序建议：`真实模型 + 金标准答案集的质量对照 → 任务模板自动路由 → 数据质量管线 → 事件哈希链与 trace → 回测工程化`。完整差距矩阵、目标声明与验收判据见 `docs/15-goals-and-gap-analysis.md`；本轮交付与验证见 `docs/16-iteration-report.md`。

---

## 0.0 实施状态（2026-10-25 更新为 v0.2，历史存档）

本文件第 3 节列出的缺陷已全部修复并通过回归测试；第 5 节的路线按下列状态推进。**未完成项仍标记为未完成，不把规划写成已交付。**

| 项 | 状态 | 证据 |
|---|---|---|
| I0-1 评估不变量化 | ✅ 完成 | `evaluation.py` 拆为 `checks`（不变量）与 `scenario`（声明期望）；新增 `examples/helios_fixture.json` 与 `tests/test_evaluation_invariants.py` |
| I0-2 预算持久化 | ✅ 完成 | `ToolGateway` 从 `tool_calls` 表推导计数；`test_tool_budget_is_persisted_across_resume` |
| I0-3 符号契约 | ✅ 完成 | 5 个符号级工具统一 `NO_DATA`；`test_every_symbol_scoped_tool_rejects_foreign_symbol` |
| I0-4 审计归属 | ✅ 完成 | `DataAgent.name="data"`；`test_audit_attribution_uses_real_role_names` |
| I0-5 指标口径 | ✅ 完成 | `evidence_completeness` 改为按证据可解析计算，另设 `claim_type_coverage` |
| I0-6 仓库与卫生 | ✅ 完成 | 测试改用 `tempfile` + `addCleanup`；git 首次提交；`.gitignore` 覆盖运行产物 |
| I1-1 工具调用循环 | ❌ 未做 | 角色仍按固定顺序取数，模型不选择工具 |
| I1-2 结构化输出与降级 | ✅ 完成 | JSON 修复重试 1 次；**规划阶段**与各角色失败均降级到确定性底线并标 `degraded`，界面与报告均显示，Run 不中断 |
| I1-3 引用强制闭环 | ✅ 完成 | 模型 claim/risk 的 `evidence_ids` 必须可解析，否则丢弃并计入 `model_claims_rejected` |
| I1-4 上下文装配 | ✅ 完成 | 外部文本经 `untrusted_text()` 包裹；payload 按角色最小化 |
| I1-5 多 Agent 对照实验 | ❌ 未做 | 尚无 baseline vs multi 的量化对照 |
| I1-6 红队实质化 | ⚠️ 部分 | 已区分规则/模型来源并接受模型反例，但未逐个 claim 构造反例 |
| I2-1 数据源适配器 | ⚠️ 部分 | 已接入 DeepSeek Search/Fetch 只读适配器与统一信封；无多源交叉 |
| I2-2 数据质量管线 | ⚠️ 部分 | 有缺失、陈旧、模式标注；无跨源冲突检测 |
| I2-3 持久缓存与限流 | ⚠️ 部分 | 有进程内缓存与令牌桶限流；无跨 Run 持久缓存 |
| I2-4 回测工程化 | ❌ 未做 | 仍为样本内单策略 |
| I2-5 监控与预警 | ❌ 未做 | 无独立调度器 |
| I3-1 只读 Web 控制台 | ✅ 完成 | `webapp.py` + `web/`，见 `docs/08-console-design.md` |
| I3-2 Trace 层级 | ⚠️ 部分 | token 与人民币成本已按角色落库；无 span 父子树 |
| I3-3 事件链完整性 | ⚠️ 部分 | 报告改原子写并记录 SHA-256；事件未做哈希链 |
| I3-4 任务模板路由 | ❌ 未做 | 仍为单一研究流程 |
| I3-5 CI 门禁 | ❌ 未做 | 只有本地命令 |

**本轮额外完成（原规划未列）**：DeepSeek `deepseek-flash` 引擎接入（真实 token 计量与人民币成本）、实时检索工具、本地控制台、v1→v2 数据库迁移阶梯。

## 0.1 v0.3 追加：对话 / 知识库 / 记忆 / RSI（2026-10-26）

原规划把"向量知识库与长期记忆"放在长期项，把"多 Agent 对照"放在 I1-5。本轮按新需求提前引入了前两者的**可运行子集**，并补上原规划完全未覆盖的递归自我改进。

| 项 | 状态 | 说明 |
|---|---|---|
| 对话问答（RAG） | ✅ 完成 | 检索→引用→作答；`llm` / `检索摘要` / `拒答` 三路，全部显式标注 |
| 本地知识库 | ✅ 完成 | BM25 词法检索（中文 bigram）+ 覆盖率门槛 + 资产代码加权；文本/URL/报告/示例四种入库 |
| 资料库管理 | ✅ 完成 | 列表、检索测试、删除（级联切块）、从已完成研究导入 |
| 长期记忆 | ✅ 完成 | 显式写入或模型抽取后人工确认；只作背景不作证据；可确认/归档/删除 |
| 递归自我改进 | ✅ 完成 | 基因组 + 算子权重双层演化；评估器与安全内核冻结；代数上限 12；可回滚 |
| 向量检索 | ❌ 未做 | DeepSeek 无 embedding 接口；已声明为词法方案，接口预留替换点 |
| 模型评测答案质量 | ❌ 未做 | 评估只看检索与拒答，答案质量仍需人工或独立金标准 |
| I1-5 多 Agent 对照实验 | ❌ 未做 | 仍是下一优先级 |

新增设计文档：`docs/09-chat-rag-memory-rsi.md`。测试从 53 项增至 102 项。

## 0. 结论先行

三句话概括：

1. **工程骨架达标，业务智能尚未成立。** 状态机、工具网关、预算、检查点、脱敏、审计这些"必须由工程保证"的部分实现质量高于同类教学项目；但 5 个 Agent 的结论 **100% 硬编码在 Python 里**，模型输出只被存档、不参与任何判断。`--model-provider openai-compatible` 只增加账单，不改变行为。
2. **当前最大的风险不是"功能少"，而是"验收标准与单一夹具耦合"。** 10 条评估检查里有 4 条写死了 AUR 夹具的特定结果，导致一个**没有 critical 风险的正常资产无法通过评估**（实测直接 FAILED）。风控产品把"结论正确"写进验收，等于只允许研究"有问题的项目"。
3. **下一阶段不应先加功能，而应先修可信性、再让 Agent 真的用模型。** 顺序：`I0 可信性修复 → I1 Agent 化 → I2 真实只读数据 → I3 可用性与可观测`。任何跳过 I0 的新功能都会在不牢的地基上叠复杂度。

---

## 1. 现状盘点（代码事实）

| 维度 | 实际实现 | 评价 |
|---|---|---|
| 代码规模 | 17 模块 / 1,316 行，零第三方运行时依赖 | 可控，学习友好 |
| 状态机 | 13 状态、`TRANSITIONS` 显式白名单、`FAILED` 只能回检查点 | **强**。这是全项目最扎实的部分 |
| 工具层 | 7 个只读/模拟工具，Schema 校验、超时、重试、缓存、审计 | **强**，但符号校验不一致（见 D-3） |
| 预算 | 步数 / 墙钟 / 模型调用 / 成本 / 工具调用 5 类 | 工具调用预算可绕过（见 D-2） |
| Agent | 5 个角色，仅 `orchestrator`/`due_diligence`/`strategy` 调模型（3 次/run）；`risk`、`red_team` 零模型调用 | **弱**。风险审查与红队是纯 `if-else` |
| 结论生成 | `roles.py` 中 `Claim(...)`、风险阈值、情景仓位全部字面量 | **致命落差**。改 fixture 才有不同结论，改模型没有 |
| 评估 | 10 条确定性检查 | 4 条与 AUR 夹具结果耦合（见 D-1） |
| 指标口径 | `evidence_completeness = 已标签主张 / 全部主张` | **口径错误**：度量的是"贴标签率"，不是 PRD 11.2 定义的"有有效证据的主张占比" |
| 持久化 | SQLite 5 表 + 事件流，WAL，外键 | 良好；缺 schema 迁移阶梯 |
| 数据 | 单一虚构夹具 15 条日线 | 仅够验证链路 |
| 版本控制 | **无 git 仓库** | 阻断"可版本化交付物"这一项目硬要求 |
| 产物卫生 | `data/` 累积 54 个测试库，`reports/` 35 个文件 | 测试无清理 |

---

## 2. 与产品定位的架构落差

项目定位是"多 Agent 加密货币研究与风控助手"，但当前形态是**"多角色流水线的单次确定性批处理"**。差距可以精确表述为四条：

**L-1｜Agent 是函数，不是决策者。**
`orchestrator.resume()` 里 `if state == ...` 硬编码了"谁在什么时候调哪个工具"。`DataAgent.run()` 固定调 6 个工具，`StrategyAgent` 固定调 1 次回测。模型没有工具选择权，因此不存在 ReAct / plan-and-execute 的实质形态。当前实现实际上是"把 Agent 架构的**目录结构**做出来了，但行为了没有"。

**L-2｜模型输出是装饰品。**
`model_view` 被存进产物但从未被下游读取。`grep` 全仓可验证：没有任何一处 `if model_view[...]`。这带来一个危险的错觉——打开 `--model-provider openai-compatible` 后，报告看起来更"智能"，实际上风险判断、仓位阻断、红队结论与 Mock 模式完全一致。

**L-3｜独立性是结构性的，不是信息性的。**
`RiskSecurityAgent` 与 `DueDiligenceAgent` 读同一份 fixture、同一组字段，只是函数分开写。这不是"独立审查"，是"同一份数据换个人复述"。真正的独立性需要：独立数据源、独立方法论、独立失效条件，以及**允许否决而不被要求共识**——最后一条目前只体现在一个布尔值 `human_escalation_required` 上。

**L-4｜注入防御只有一条正则。**
`security.untrusted_text()` 已实现但**全仓零调用**。启用真实模型后，`OpenAICompatibleModel` 会把原始文档文本直接拼进 user message，唯一防护是 `INJECTION_MARKERS` 的三条正则。这是"检测样例"级别的防御，不是"隔离执行"级别的防御。

---

## 3. 已验证缺陷（可复现）

以下每条都实际跑过，命令可直接粘贴执行。

### D-1｜P0 评估门禁与单一夹具结果耦合

`src/cryptoguard/evaluation.py:23-24,26` 把"该夹具恰好有 critical 风险"写成了通过条件。

```bash
# 构造一个"健康项目"夹具：无升级权限、集中度 32%、激励低于收入、解锁 3%、成交量小于流动性
python3 - <<'EOF'
import json, copy
d = json.load(open('examples/aurora_fixture.json')); h = copy.deepcopy(d)
h['onchain']['admin_key_can_upgrade'] = False
h['onchain']['top10_holder_pct'] = 32.0
h['tokenomics']['annual_incentives_usd'] = 100
h['tokenomics']['next_unlock_pct_circulating'] = 3.0
h['market']['volume_24h_usd'] = 1000
json.dump(h, open('/tmp/healthy_fixture.json','w'))
EOF
PYTHONPATH=src python3 -m cryptoguard --db /tmp/cg_t.db run --fixture /tmp/healthy_fixture.json --auto-approve --report-dir /tmp/cg_r
```

实测输出：

```
{"ok": false, "error_type": "ValidationError",
 "error": "Deterministic evaluation failed: ['risks', 'critical_risk_escalated', 'paper_trade_blocked']"}
```

**后果**：一个商业模式健康、无权限风险的项目会被系统判定为"运行失败"。使用者会得到唯一的学习经验——"要去造一个 critical 风险才能跑通"，这恰好是投研系统最不该教的东西。
**耦合清单**（10 条检查中 4 条）：`risks`（硬编码 4 个 risk_id）、`critical_risk_escalated`（写死 True）、`paper_trade_blocked`（写死阻断）、`injection_quarantined`（硬编码 `"DOC-FORUM"`）。

### D-2｜P0 工具调用预算可被 `resume` 绕过

`tools/base.py:69,84` 的计数器 `run_calls` 是**进程内实例字典**，每次 `_gateway()` 新建即归零。

```bash
PYTHONPATH=src python3 - <<'EOF'
import sys; sys.path.insert(0,'src')
from cryptoguard.orchestrator import Orchestrator
from cryptoguard.storage import Repository
from cryptoguard.models import RunConfig, Budget
repo = Repository('/tmp/cg_b2.db'); o = Orchestrator(repo)
cfg = RunConfig(goal="g", fixture_path="examples/aurora_fixture.json", report_dir="/tmp/cg_r2",
                auto_approve=True, crash_after="collection", budget=Budget(max_tool_calls=5))
rid = o.create(cfg)
for i in range(1, 6):
    try: r = Orchestrator(repo).resume(rid); print(i, "COMPLETED", len(repo.tool_calls(rid)))
    except Exception as e: print(i, type(e).__name__, "| 累计调用:", len(repo.tool_calls(rid)))
EOF
```

实测：`max_tool_calls=5`，连续 resume 后累计调用 **5 → 10 → 15 → 20 → 25**，每次都"在预算内"。

**后果**：成本/配额控制形同虚设；接入真实付费数据源后会产生无上限账单。这是**计费类缺陷**，优先级高于任何功能缺失。

### D-3｜P1 工具符号校验不一致 → 静默返回错误资产的数据

`market_data`/`onchain_data` 校验 symbol 并返回 `NO_FIXTURE_DATA`；`tokenomics`/`project_facts`/`risk_events` **完全不校验**。

```bash
PYTHONPATH=src python3 - <<'EOF'
import sys; sys.path.insert(0,'src')
from cryptoguard.tools import MarketDataTool, TokenomicsTool, ProjectFactsTool, EventsTool
p='examples/aurora_fixture.json'
for c in (MarketDataTool, TokenomicsTool, ProjectFactsTool, EventsTool):
    print(c.__name__, '->', str(c(p).execute({'symbol':'WRONG'}))[:90])
EOF
```

实测：传 `symbol=WRONG`，`TokenomicsTool` 仍返回 AuroraDAO 的代币经济学，且 `ToolResult.ok=True`。

**后果**：多资产扩展时会出现"查 BTC 拿到 AUR 的解锁时间"这类**静默错配**，比报错危险一个数量级。同时违反项目自己的不变量"不得混用数据"。
另注：`market_data` 的失败路径返回 `{"data": None}` + `ok=True`，下游 `DueDiligenceAgent` 会在 `market["price_usd"]` 处抛 `TypeError`——错误信息完全丢失真实原因。

### D-4｜P1 审计归属错误

`agents/roles.py:40`：`class DataAgent(AgentBase): name = "onchain_data"`。

实测一次 Run 的 `tool_calls.agent` 全部为 `onchain_data`，包括 `market_data`、`knowledge_search`、`backtest`。**审计日志无法回答"哪个角色调了什么"**，这直接削弱项目宣称的核心卖点（可审计）。

### D-5｜P2 指标口径与 PRD 不一致

`evaluation.py:33`：`evidence_completeness = typed / len(claims)`，实测报告显示"证据完整度 100%"，但它实际度量的是"5 条主张都贴了 fact/inference/hypothesis 标签"。PRD 11.2 的定义是"至少有一条有效证据的关键主张 ÷ 全部需证据主张"。二者会对同一份报告给出相反结论（无证据但贴了标签 = 100%）。`risk_recall` 同样是硬编码集合命中率，不是召回。

### D-6｜P2 工程卫生

- 无 git：无法回溯"哪个阶段引入了哪个改动"，与"可版本化交付物"要求冲突。
- 测试不清理：`data/` 54 个 `.db`、`reports/` 35 个文件。
- CLI 参数位置陷阱：`--db` 必须在子命令**之前**，`cryptoguard demo --db x` 报 `unrecognized arguments`。
- 死代码：`cli._summary()` 中 `report = run.get("context", {})` 未使用；`security.untrusted_text()` 零调用。

---

## 4. 优化原则（决定"做什么"和"不做什么"）

排序判据，从高到低，冲突时上位否决下位：

1. **正确性 > 能力**：结论错了，功能再多也是负资产。故 I0 先行。
2. **可验证 > 可演示**：每个改动必须配一条能跑的验收断言，而不是一句"已支持"。
3. **确定性 > 自主性**：能让代码判定的，不交给模型；模型负责"发现与表述"，代码负责"校验与阻断"。
4. **可逆 > 高效**：先加开关与降级路径，再谈默认开启。
5. **证据 > 一致**：多个 Agent 达成共识不算证据，独立来源交叉验证才算。

**明确不做**（本阶段）：

- 不做真实下单/转账/签名/授权，不做私钥托管——永久非目标，不得以"演示"名义开洞。
- 不引入 LangGraph/AutoGen/CrewAI 重写现有编排。当前 213 行显式状态机的可控性优于任何框架的隐式循环，换框架的收益无法量化，成本确定。
- 不做微服务/消息队列/多 worker。单进程 + 检查点已经满足"可恢复"要求。
- 不做向量库与跨用户长期记忆。没有真实语料前，RAG 只会掩盖"没有数据"这一真问题。
- 不追求降低人工接管率。风控系统的高危结论**应当**上升人工，接管率不是优化目标。

---

## 5. 迭代路线

四项迭代，按依赖顺序。工作量为人日估算，用于排序而非承诺。

### I0｜可信性修复（5–7 人日，最高优先，无依赖）

> 目标：让"评估"度量系统而不是夹具，让"预算"真正封顶，让"数据"不会静默错配。

| ID | 事项 | 改动点 | 验收（可执行） |
|---|---|---|---|
| I0-1 | **评估门禁不变量化** | 拆 `evaluate_workflow` 为两层：`invariants`（产物齐全、claim 有类型、引用存在且指向真实证据、`real_order=False`、无前视、注入样本被隔离）+ `scenario_expectations`（从 `examples/eval_cases.json` 读每个夹具的**期望**风险集与期望阻断）。`passed` 只由 `invariants` 决定；期望不符记为 `observations` 并降级为 warning | 新增 `examples/healthy_fixture.json`，断言：**无 critical 风险的资产必须能跑到 COMPLETED**；AUR 夹具仍必须阻断建仓（期望来自配置文件，不出现在代码里） |
| I0-2 | **预算持久化** | `ToolGateway.__init__` 从 `tool_calls` 表读取该 run 的既有调用数作为起始值；`invoke` 基于 DB 累计值判断 | 回归测试：`max_tool_calls=5`，连续 5 次 resume 后 `count(tool_calls) <= 5`，第 6 次必须 `BudgetExceeded` |
| I0-3 | **工具符号契约统一** | 抽 `FixtureTool.require_symbol()`；无数据统一返回 `ToolResult(ok=False, error_code="NO_DATA", retryable=False)`，禁止 `ok=True + data=None` | 参数化测试遍历 7 个工具 × 错误 symbol，断言全部 `ok=False, error_code="NO_DATA"`；断言下游不会出现 `TypeError` |
| I0-4 | **审计归属修正** | `DataAgent.name = "data"`；`Orchestrator` 对每个阶段传入真实角色名 | 断言一次 Run 的 `tool_calls.agent` 集合等于实际调用角色集合 |
| I0-5 | **指标口径修正** | `evidence_completeness` 改为"至少一条引用可解析到真实 evidence 的关键主张 ÷ 需证据主张"；新增 `claim_type_coverage` 单独报告 | 构造"有标签但引用无效"的用例，断言新指标 < 1.0 而旧口径会给出 1.0 |
| I0-6 | **仓库与卫生** | `git init` + 首次提交；`.gitignore` 增 `data/*.db`、`reports/run_*`；测试改用 `tempfile` + `addCleanup`；`--db` 改为子命令级共用参数 | `git log` 可查；跑 3 次测试后 `data/` 无新增 `.db`；`cryptoguard demo --db x` 可用 |

**风险与取舍**：I0-1 会**降低**当前"评估通过率"叙事（AUR 的 100% 不再是普适结论）。这是必要的诚实：把"通过"从"结果符合预期"改为"过程符合约束"。

---

### I1｜让 Agent 真的使用模型（10–14 人日，依赖 I0）

> 目标：把"多角色流水线"变成"有工具选择权的受限 Agent 循环"，并且**用数据证明多 Agent 是否值得**。

| ID | 事项 | 设计要点 | 验收 |
|---|---|---|---|
| I1-1 | **工具调用循环** | 引入统一动作协议 `{"thought","tool_calls":[{name,args}],"final":…}`；`AgentBase.step()` 执行→回填→再问，直到 `final` 或触达 `max_agent_turns`；工具白名单按角色下发（尽调 Agent 不可调 `backtest`） | 同一目标任务下，模型自主选择工具序列 ≠ 硬编码序列；越权工具调用被网关拒绝并记录 |
| I1-2 | **结构化输出契约与修复** | 每个角色一份 JSON Schema；校验失败带错误摘要重试 1 次；仍失败则降级到确定性 baseline 并标记 `degraded=true`（**不**静默降级） | 注入非法 JSON 的故障用例：断言重试 1 次后降级，产物含 `degraded` 标记，Run 不中断 |
| I1-3 | **引用强制与闭环** | claim 的 `evidence_ids` 必须在证据包内；不在则要求模型重写一次；二次失败则丢弃该 claim 并计入 `dropped_claims` | 构造引用不存在 evidence_id 的模型输出，断言 claim 被丢弃且指标反映 |
| I1-4 | **上下文装配器** | 按角色最小化 payload；`untrusted_text()` 真正包裹文档；token 预算 + 超限时"先截原始证据、再摘要、超限安全失败" | 断言发往模型的内容里外部文档被 `<untrusted_data>` 包裹；断言超预算时行为是失败而非静默截断结论 |
| I1-5 | **多 Agent 对照实验** | `cryptoguard ab --task <id>`：同一夹具跑 `baseline(单Agent单次)` vs `multi(多角色循环)`，输出质量差/工具调用数/时延/成本四联表 | 产出 `reports/ab-<date>.json`；**若多 Agent 无显著质量增益，则应削减角色而非保留**——这是本阶段最重要的可证伪结论 |
| I1-6 | **红队实质化** | 红队从"3 条固定 finding"改为"针对本次 claim 逐条构造反例 + 检查数据泄漏/幸存者偏差/参数敏感" | 红队产出必须引用**本次** claim_id；对健康夹具也能产出有效反例 |

**风险**：接入真实模型后，`Claim` 从"代码写死"变为"模型生成"，**事实性风险显著上升**。缓解：I1-3 的引用闭环 + I1-2 的降级标记 + I1-5 的对照数据。没有这三条，宁可不接模型。

---

### I2｜真实只读数据与数据质量（12–18 人日，依赖 I1）

> 目标：从"虚构夹具"走向"可核验的真实公开数据"，并且让数据质量问题显式可见。

| ID | 事项 | 设计要点 | 验收 |
|---|---|---|---|
| I2-1 | **数据源适配器层** | `DataSource` 协议 + `fixture` / `http-public` 两实现，统一信封：`source / observed_at / mode / freshness / quality_flags / license` | 契约测试用同一套断言跑两种实现（fixture 通过、http 用录制回放通过） |
| I2-2 | **数据质量管线** | 缺失、陈旧（TTL）、跨源冲突（价格偏差阈值）、异常值、单位与资产标识校验；冲突**显式呈现**为 `conflicts[]`，不静默取值 | 三源冲突用例：报告必须列出冲突与取值理由；单一来源时标注"未交叉验证" |
| I2-3 | **持久缓存与限流** | SQLite `tool_cache` 表（key=内容哈希+TTL）、令牌桶限流、指数退避；命中缓存在报告中标注 `stale=true` 与剩余 TTL | 断网重跑：允许用缓存但报告必须标注陈旧；无缓存时安全失败，不得回落到 Mock 冒充真实 |
| I2-4 | **回测工程化** | walk-forward、样本外切分、参数敏感性、幸存者偏差说明、数据快照与随机种子、市场冲击模型 | 复现哈希 + 数据集快照 ID 一致；参数敏感性输出热力图数据 |
| I2-5 | **监控与预警** | 独立调度器创建**新 Run**（不在研究 Run 内 busy-loop），事件按 `事件ID+数据哈希` 去重，预警含触发原因/计算依据/时间/处置状态 | 模拟连续 3 次同一事件，断言只产生 1 条预警；预警 p95 < 5s |

**风险**：真实数据引入**许可与合规**问题（尤其交易所 API 条款）。策略：默认 `fixture`，真实适配器需显式 `--enable-live-data` 且逐源确认许可；未确认的源在代码层不可达，而非靠文档劝阻。

---

### I3｜可用性与可观测（8–12 人日，可与 I2 并行）

| ID | 事项 | 设计要点 | 验收 |
|---|---|---|---|
| I3-1 | **本地只读 Web UI** | 标准库 `http.server` 即可：Run 列表、状态时间线、产物浏览、评估对比、失败定位。**只读**，无写接口 | 浏览器完成"找一个失败 Run → 定位失败阶段 → 看工具调用"三步 |
| I3-2 | **Trace 层级** | `run/stage/agent/tool/model` 五级 span，父子关系落库；记录 token usage 实测值与成本（不再只用单价估值） | `cryptoguard trace <run_id>` 输出树形耗时与成本；成本记录覆盖率 100% |
| I3-3 | **事件链完整性** | 事件 append 时带前序哈希，形成可校验链；报告写入改 `tmp + atomic rename` + 产物清单校验 | 篡改任一事件后 `cryptoguard verify <run_id>` 报错；报告重复恢复不产生同名覆盖 |
| I3-4 | **任务模板路由** | 四种模板：`research` / `diligence` / `incident` / `review`，按目标路由到不同阶段子集；移除 `_symbol()` 对 fixture 的硬编码 | 四种模板各自可跑通；`--symbol` 由配置传入，Orchestrator 不再读写 fixture |
| I3-5 | **CI 门禁** | `make check` = 单测 + 黄金评估 + 注入红队 + 复现校验；安全类失败一票否决 | 提交即跑，耗时 < 60s |

---

### 长期（不排期，仅登记）

插件签名与权限审查｜团队多用户与职责分离｜策略版本治理｜向量知识库与跨 Run 项目记忆｜可移植复现包（代码+数据+种子+哈希）｜压力测试与模拟市场机制。

---

## 6. 优先级矩阵

| 事项 | 业务价值 | 实现成本 | 风险 | 排序 |
|---|---|---|---|---|
| I0-1 评估不变量化 | 高（决定系统能否研究正常资产） | 低 | 低 | **1** |
| I0-2 预算持久化 | 高（成本封顶） | 低 | 低 | **2** |
| I0-3 符号契约 | 高（防静默错配） | 低 | 低 | **3** |
| I0-4/5 审计与口径 | 中 | 低 | 低 | 4 |
| I1-1 工具循环 | 极高（决定是否算 Agent） | 中 | 中 | **5** |
| I1-5 对照实验 | 高（决定多 Agent 是否保留） | 中 | 低 | 6 |
| I2-1/2 数据源与质量 | 极高（决定是否可用于真实研究） | 高 | 中高 | 7 |
| I1-3 引用闭环 | 高（防模型幻觉） | 中 | 低 | 8 |
| I3-1 UI | 中（可用性） | 中 | 低 | 9 |
| I2-4 回测工程化 | 中 | 高 | 中 | 10 |

---

## 7. 度量与门禁（改完后如何证明变好了）

新增/修正的指标，全部确定性可算：

| 指标 | 口径 | 目标 |
|---|---|---|
| 夹具无关通过率 | 在 N 个差异夹具（健康/风险/缺数/冲突）上完成且不变量全过的 Run 占比 | 100%（这是 I0-1 的直接证据） |
| 预算守约率 | 累计工具调用 ≤ 配置上限的 Run 占比 | 100%（含 resume 场景） |
| 数据口径一致率 | 错误 symbol 请求全部返回显式 `NO_DATA` 的用例占比 | 100% |
| 引用闭环率 | 引用可解析到真实证据的 claim ÷ 全部 claim | ≥ 98% |
| 审计归属正确率 | `tool_calls.agent` 与实际角色一致的调用占比 | 100% |
| 降级可见率 | 发生降级的产物中被显式标记的比例 | 100% |
| 多 Agent 增益 | `ab` 实验中质量差 / 成本差 | 需为正且可复现，否则削减角色 |

**反指标**（防止为达标而作弊，与 PRD 11.4 一致）：不得通过减少关键主张、隐藏失败 Run、排除难例、增加无意义引用来提升上述任一指标。

---

## 8. 教学配套

### 8.1 每个迭代对应的能力训练

| 迭代 | 你要掌握的核心能力 | 典型陷阱 |
|---|---|---|
| I0 | 区分"结果正确"与"过程受约束"；用不变量写验收 | 把验收写成断言期望输出（本项目正在犯的错） |
| I0-2 | 状态与配额的持久化边界 | 进程内计数 vs 持久计数的语义差异 |
| I1 | ReAct 循环、结构化输出、降级设计、A/B 对照 | 让模型输出直接改系统状态；用"团队一致"当质量证明 |
| I1-5 | 用对照实验回答架构问题 | 只做定性比较（"感觉更全面"）而不量化 |
| I2 | 数据契约、时效、冲突处理、许可合规 | 把缺失数据补成 `0` 或插值；缓存冒充实时 |
| I3 | 可观测性设计、trace 关联、审计完整性 | 日志里混入秘密；把 p95 当平均值 |

### 8.2 三个动手练习（按顺序，与代码强绑定）

1. **写一个"会失败"的测试**（I0-1）：新增 `tests/test_evaluation_invariants.py`，用手工构造的 `artifacts` 字典（无 critical 风险）调用 `evaluate_workflow`，断言 `passed is True`。当前它会失败——看着它红，再改代码让它绿。这是理解"评估度量什么"最快的方式。
2. **复现并修复预算绕过**（I0-2）：跑第 3 节 D-2 的脚本，得到 25 次调用；改 `ToolGateway.__init__` 从 DB 读初值，再跑，得到 ≤5。对比两次 `tool_calls` 表。
3. **给红队加一条真反例**（I1-6）：让 `RedTeamAgent` 至少产出 1 条引用**本次** `claim_id` 的反面论据，且在健康夹具上也能产出。先想清楚"无反例"与"没有 risk"的区别。

### 8.3 建议的学习路径

`如何写不变量验收` → `工具调用循环与动作协议` → `结构化输出与降级` → `数据契约与质量管线` → `trace 与审计链` → `对照实验设计`。每步都以"能跑出对比数据"为完成标志，不以"读完概念"为完成。

---

## 9. 立即可执行的第一步

若要现在动手，**只做 I0**，且按此顺序（每步独立可验证、可回滚）：

```
I0-1 评估不变量化  →  跑 healthy_fixture 从 FAILED 变 COMPLETED
I0-2 预算持久化    →  跑 5 次 resume 累计 ≤ 上限
I0-3 符号契约统一  →  7 工具 × 错误 symbol 全部 NO_DATA
I0-4/5 审计与口径 →  agent 归属正确、证据指标口径修正
I0-6 仓库与卫生    →  git init 首次提交、测试无残留
```

完成 I0 后再决定 I1 的深度——特别是 I1-5 的对照实验，它可能告诉你"8 个角色里只需要 4 个"，这种削减比增加更有价值。

---

## 10. 本规划的局限

1. 工日估算未做分解，仅用于排序。
2. I2 的真实数据源可用性、许可与限流额度尚未调研，可能在实施时推翻部分设计。
3. 未评估真实模型的 token 成本量级，`I1-5` 的成本对照需要实跑后才有意义。
4. 本文的缺陷清单基于当前 1,316 行基线；若后续大改 `roles.py`，D-1/D-5 的触发条件会变，需重跑第 3 节命令复核。
