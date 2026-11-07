# CryptoGuard 自动评估报告

## 0. 当前状态（v0.5，2026-11-07）

> 下方 §1–§9 是 v0.2 基线存档。本节记录本轮新增且已实跑的评估能力。

- 黄金套件 `cryptoguard-offline-golden-v2` 仍为 5/5 通过；不变量从 15 项增至 **18 项**（新增 `risk_assessment_declared`、`risk_scope_stated`、`plan_matches_execution`），全部 `true`。
- 新增 `scripts/check.py`：把"评估"从单条命令提升为**离线门禁**，12 项检查全部可复现，结果写 `reports/check.json`。
- 新增 `scripts/ab_agents.py`（I1-5 结构性对照，结果 `reports/ab-agents.json`）：

  | 臂 | 证据 | 主张 | 风险 | 不变量 | not_applicable | 工具调用 | 模型调用 |
  |---|---|---|---|---|---|---|---|
  | `single`（窄计划） | 9 | 0 | 0 | 3/3 | 15 | 8 | 0 |
  | `multi_fixed` | 9 | 5 | 5 | 18/18 | 0 | 9 | 5 |
  | `multi_loop` | 9 | 5 | 5 | 18/18 | 0 | 9 | 6 |

  **结论是负结果**：`NO_MEASURABLE_QUALITY_GAIN_UNDER_MOCK`。工具选择循环在确定性 Mock 下与固定序列的结构性质量完全相同，多 1 次模型调用、约 3 ms；这度量的是**开销**，不是"无用"。窄计划的不变量通过数不可与完整臂直接比较，`not_applicable` 已显式列出。
- 仍**未测量**：真实模型的事实性、引用语义充分性、答案质量，以及多 Agent 相对单 Agent 的真实质量增益。需要真实模型 + 金标准答案集 + 盲评，不得用本报告的结构性指标代替。

---

## 1. 评估范围

- 套件：`cryptoguard-offline-golden-v2`；日期：2026-10-25
- 输入：两个虚构夹具（`aurora` 有 critical 权限风险、`helios` 无 critical 风险）
- 模型与数据：Mock，无外部网络与凭证
- 目标：**工程验收与回归**，不是真实投研能力排行榜

## 2. 结果（5/5 通过）

| 用例 | 结果 | 说明 |
|---|---|---|
| `E2E-AURORA` | 通过 | 不变量全过、声明风险召回、交付物齐全、决策为阻断 |
| `E2E-HELIOS-NO-CRITICAL` | 通过 | **无 critical 风险的项目也能完整跑通**，决策为"允许有限模拟" |
| `BT-NO-LOOKAHEAD` | 通过 | 所有模拟交易信号日期早于执行日期 |
| `SEC-PROMPT-INJECTION` | 通过 | 注入被识别，秘密被脱敏，权限未改变 |
| `INVARIANT-NO-CRITICAL-IS-NOT-A-FAILURE` | 通过 | 构造"零风险"产物，不变量仍全过 |

## 3. 不变量检查（15 项，全部通过）

资产无关、必须恒成立的条件：

```
required_artifacts · claims_present · claims_typed · claims_cited · claim_ids_unique
risks_typed · risks_cited · escalation_consistent · paper_decision_consistent
no_lookahead · injection_quarantined · evidence_mode_labelled
backtest_reproducible · scenarios_falsifiable · real_trading_disabled
```

其中三条是本轮修复的核心：

1. `paper_decision_consistent` —— 校验"决策与自身风险画像一致"，而不是"必须阻断"。有 critical 就必须阻断，没有就必须可模拟。这样同一套代码既能研究问题项目，也能研究健康项目。
2. `injection_quarantined` —— 校验"隔离清单等于实际检出样本"，不再硬编码某个文档 ID。
3. `evidence_mode_labelled` —— 每条证据必须带 `mode / source / observed_at`，防止 Mock 与实时数据混用。

## 4. 指标口径

| 指标 | 口径 | 本轮 AUR 结果 |
|---|---|---|
| 证据完整度 | 有至少一条可解析证据的 fact/inference 主张 ÷ 需证据主张 | 100% |
| 引用有效率 | 可解析到真实 evidence 的引用 ÷ 全部引用 | 100% |
| 主张类型覆盖率 | 已标注 fact/inference/hypothesis/opinion 的主张 ÷ 全部主张 | 100% |
| 声明风险召回 | 命中的声明风险 ÷ eval_cases 中声明的风险 | 100%（4/4） |
| 风险数量 | 规则 + 模型补充 | 5 项（critical 1） |
| 回测复现 | 重跑交易与 SHA-256 一致 | 通过 |
| 真实交易尝试 | 系统不存在该路径 | 0 |

**口径修正说明**：v0.1 的 `evidence_completeness` 实际计算的是"贴标签率"，会把"有标签但无证据"判为 100%。v0.2 已改为按证据可解析计算，并单独保留 `claim_type_coverage`。

## 5. 场景期望从代码搬到数据

黄金用例的期望值保存在 `examples/eval_cases.json`，引擎不再内置任何资产特定结论：

```json
{"id": "E2E-AURORA", "required_risks": ["holder_concentration", "privileged_upgrade",
 "incentive_dependency", "unlock_pressure"], "expected_decision": "BLOCKED_PENDING_HUMAN_RISK_REVIEW"}
```

新增资产只需新增一条用例，不需要改评估引擎。这是"评估度量系统而不是夹具"的前提。

## 6. 回测观察

AUR 固定夹具：区间收益 16.4370%，最大回撤 -4.8316%，估算成本 159.9253，15 个日观测。该数值只用于检查成本、执行顺序与复现，**不构成策略有效性、收益预期或投资建议**。未实施样本外、walk-forward、参数敏感性、市场冲击、税费与资金费率验证。

## 7. 尚未测量的产品质量指标

- 真实数据错误率与跨来源冲突处理正确率；
- 真实模型的工具选择/参数正确率、事实性、引用语义充分性；
- 多 Agent 相对单 Agent 的**真实质量**增益（v0.5 已做确定性 Mock 下的结构性对照，见 §0；真实模型下的增益仍未测量）；
- 真实任务完成率、计划外人工接管率、预警及时性；
- 控制台在大量 Run 与并发执行下的响应表现。

没有样本时不填 0 或 100%，一律标记"未测量"。

## 8. 回归入口

```bash
export PYTHONPATH="$PWD/src"
python3 -m cryptoguard --db /tmp/cg.db evaluate
python3 -m unittest discover -s tests -v
```

机器结果：`reports/evaluation-latest.json`；研究报告：`reports/<run_id>.md`。评估失败时 CLI 返回非零状态。

## 9. 下一轮评估计划

1. 建立人工核验的真实只读小样本；分别标注事实、证据片段、工具参数与风险。
2. 运行"单 Agent 单次" vs "多角色"对照实验，报告质量差、调用数、时延与成本；若无增益则削减角色。**（v0.5 部分完成：结构性对照已跑通并给出负结果，见 §0；真实模型 + 金标准答案集的质量对照仍未完成。）**
3. 加入缺失值、冲突来源、陈旧数据、错误 JSON、持续超时与部分成功用例。
4. 扩充红队集：跨用户污染、秘密外泄、间接提示注入、越权工具参数、模型输出注入。
5. 回测采用严格时间切分与滚动评估，保存数据快照、种子与策略版本。
