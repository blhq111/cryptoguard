# 修复报告：两个 P0、一个登记缺陷与四项工程债

> 日期：2026-11-01 · 范围：`docs/10` 与 `docs/12` 列出的全部待修项
> 验证：**160 单元测试 + 8 CLI + 10 API + 4 模型代理 + A/B 评估，全部通过**

---

## 0. 汇总

| # | 项目 | 原严重度 | 状态 | 关键证据 |
|---|---|---|---|---|
| 1 | `plan.steps` 被忽略，审批的计划不生效 | **P0** | 已修 | 窄计划跑完只产 4 个阶段产物；`plan_matches_execution=true` |
| 2 | 成本预算用固定 0.02 元估算，可超支约 25 倍 | **P0** | 已修 | 20k 字符载荷的最坏成本被算成 >0.3 元并被拒绝 |
| 3 | 健康夹具返回空风险列表，零风险＝未评估 | S3 | 已修 | `assessment_status=no_rule_breach` + 强制说明 |
| 4 | `chat.py` 贪心字符填充，截断不留入口 | P1 | 已修 | 分区预算 + 溢出指针 + 一次有界回读 |
| 5 | 尽调外部文本每条 4000 字符，可压过关键数字 | P1 | 已修 | 合成 3×5000 字符语料下上下文 ≤1200 tokens 且 id 全保留 |
| 6 | 前端第三处硬编码（provider/夹具/默认值） | S3 | 已修 | UI 由 `/api/bootstrap` 驱动 |
| 7 | F 层只验结构不验内容；缺上下文 A/B | P2 | 已修 | F-05 质量断言；A/B 压缩 48% 且 10/10 保留、0 静默丢失 |

---

## 1. P0-1：让计划真正驱动执行

### 问题

`plan["steps"]` 被写入、渲染进报告、并由人审批，然后被一串硬编码 `if/elif` 完全忽略。三个后果：

- 审批节点批准的是**一个不生效的文档**，这比没有审批更能制造虚假安全感；
- 每个目标都付全部 7 个阶段的成本；
- 降级计划里写的 `"report"` 与任何阶段名都不匹配，却因为从不校验而从未暴露。

### 改法

新增 `src/cryptoguard/stages.py`：声明式阶段表 + 校验 + 执行序列。

```python
STAGE_TABLE = {
  "collect":       produces ("market_data",),  requires ()
  "due_diligence": produces ("due_diligence",), requires ("collect",)
  "risk_review":   produces ("risk_review",),  requires ("collect",)
  "strategy":      produces ("strategy",),      requires ("risk_review",)
  "red_team":      produces ("red_team",),      requires ("due_diligence","strategy")
  "evaluation":    produces ("evaluation",),    requires ("collect",)
  "reporting":     produces ("final_report",),  requires ("evaluation",)
}
MANDATORY = ("collect", "evaluation", "reporting")
```

四条规则，全部由代码而非模型保证：

1. **未知阶段拒绝**——`"report"` 这类拼写错误当场被拦；
2. **依赖必须闭合**——要求 `red_team` 就必须有 `due_diligence` 与 `strategy`；
3. **强制阶段不可删**——没有 collect/evaluation/reporting 的计划直接拒绝；
4. **执行序列 = 计划序列**——状态机改为“只允许在 `STAGE_ORDER` 内向前推进”，跳过合法、回退非法。

模型给出非法计划时：**一次**修复尝试（把具体校验错误回传给模型），仍不合格则回落默认计划，并把 `source`、`problems`、`degraded` 写入 `plan_meta` 与事件流。**替换必须留痕**。

### 连带改动（不修则 P0-1 是假的）

“可跳过阶段”要求下游接受缺产物，否则计划一窄就崩：

- `evaluate_workflow` 改为**对着计划声明的产物**验收，未执行的阶段记为 `not_applicable` 而非 `passed`；
- 新增 `plan_matches_execution` 不变量，按**前缀**比较（评估发生在 reporting 之前）；
- `reporting.py` 各节按存在性渲染，缺失阶段输出“未执行”，并保留固定章节编号让两份报告可对照；
- `MockModel` 的阶段列表改指向 `DEFAULT_PLAN`——它原本是第 5 份副本，同样写着 `"report"`。

### 验证

```
窄计划 [collect, due_diligence, risk_review, evaluation, reporting]
  → state=COMPLETED
  → artifacts 无 strategy / red_team
  → evaluation.passed=true, not_applicable=[backtest_reproducible, no_lookahead, ...]
  → plan_matches_execution=true

非法计划 ["collect","report"] → 一次修复 → source=model_repaired
两次非法 → source=default_after_invalid_plan, degraded=true
```

---

## 2. P0-2：成本预算改为最坏上界

### 问题

`estimated_cost_cny` 恒为 0.02 元/次，与真实 token 无关。长上下文单次实测可达 0.5 元，于是预算会放行约 25 次才报警。一个看不见载荷的成本上限只是装饰。

### 改法

```python
worst_case_cost_cny(model, prompt_tokens, max_output_tokens)  # cached=0，输出按上限计
```

准入前用 `estimate_tokens(instruction + schema + json(payload))` 估 prompt，加上模型 `max_tokens` 算上界；只有**已知定价**的模型才算得出上界，未知定价时回落到显式配置的单次估计（并保持绑定）。

顺带补上一直缺失的观测：`record_model` 记录 `cached_tokens`，`Repository.model_usage()` 从事件流聚合出 `cache_hit_rate`，报告 §7 直接展示。

### 验证

| 用例 | 结果 |
|---|---|
| 20k 字符载荷 × flash 价 | 上界 >0.3 CNY，而旧常数只有 0.02 |
| 预算 0.05 CNY | 准入即拒绝，未发生真实调用 |
| 未知定价 provider | 回落到配置值并仍然拦截 |
| token 预算 | 计入**本次**请求的估算量，而非只看已用 |

另外修掉一个同源脆弱点：存储的 budget 缺字段时，`_check_budget` 曾直接 `KeyError`，导致历史运行无法恢复。现按 `Budget()` 默认值回落。

---

## 3. D-04：零风险必须是一个声明

健康夹具的 `risks=[]` 可以读成“安全”，也可以读成“没测”。现在区分三态：

| `assessment_status` | 含义 |
|---|---|
| `risks_found` | 有风险项 |
| `no_rule_breach` | 未命中任何阈值，且模型未补充 —— **证据不足的结论**，不等于安全 |
| `not_assessed` | 模型不可用，仅规则底线生效 |

新增不变量 `risk_assessment_declared`：状态必须与实际 `risks` 一致，且 `assessment_scope` 非空。不能一边带着 critical 风险一边声称 `no_rule_breach`。

**这条检查当场抓到一个既有缺陷**：黄金用例 `INVARIANT-NO-CRITICAL-IS-NOT-A-FAILURE` 把 `risks` 清空却没同步状态字段，构造出自相矛盾的产物。修的是用例数据，不是放宽检查。

---

## 4. chat：从贪心填充到分区预算 + 有界回读

原实现按排名顺序填字符，超预算就 `break`，被切掉的内容连痕迹都没留。现在：

- 四个分区分预算：question 160 / memory 320 / evidence 1600 / history 420（tokens）；
- 记忆单独成区并带 `user_context` 信任标签——**结构与证据隔离**，不再依赖 system prompt 的一句口头约定；
- 溢出保留指针 `read_context(id, offset)`；
- 模型可在回答里返回 `need_more: ["S7"]`，服务端读回该对象并**重问一次**（仅一次）。没有这一步，指针对模型就是死路；
- 未知 id 不触发第二次调用——不会因为模型编造 id 而白烧一次推理。

验证：4 项新测试覆盖预算上界、记忆隔离、成功回读、伪造 id 不触发。

---

## 5. 尽调上下文：外部文本预算化

`untrusted_sources` 原本每条最多 4000 字符，三份外部文档就能压过所有关键数字。现改为 `ContextBuilder` 装配（900 tokens 预算），任何被裁剪的来源**保留 evidence id**，模型仍可引用、读者仍能看到被隐去的内容。

同时修正一处策略错误：原先“预览上限”被当成硬上限，即使分区预算充足也会裁掉 200 tokens 的文档。现在装得下就完整内联，`FULL_INLINE_TOKENS=360` 只作为公平性天花板（防止单条吃掉整段）。

验证：3×5000 字符合成语料下，上下文 ≤1200 tokens，`DOC-0/1/2` 三个 id 全部可引用，且带 `read_context` 续读指针；200 字符小语料则不发生任何截断。

---

## 6. 前端：从三处硬编码到一处下发

`app.js` 里 provider、夹具列表、步数/成本默认值各有一份副本。现全部改为读 `/api/bootstrap`：

```
providers: [mock, bridge, deepseek, openai-compatible]   # deepseek 无凭证时置灰并注明
fixtures:  [aurora, helios]
run_defaults: {max_steps:20, max_cost_cny:8.0, ...}
```

后端拒绝的 provider 不会出现在下拉里，后端支持的也不会因为前端忘加而不可达。

---

## 7. 质量断言与 A/B 评估

### F-05：验证模型真的产出了东西

之前只验结构（COMPLETED、字段齐全），一个“模型什么都没贡献但流程跑完”的运行也能通过。现在断言：

- 模型主张 ≥3 条；
- 主张类型 ≥2 种；
- 模型风险项引用全部有效；
- 红队有反面论据；
- 引用有效率 = 1.0。

实测：5 条主张、类型 `[fact, inference, opinion]`、引用有效率 1.0。

### 上下文 A/B

```
语料：4 篇原始 + 20 篇合成扩展（标注为规模模拟）
上下文 token：38,201 → 19,774（压缩 48%）
内联条数：12 → 6（其余保留 id）
预期文档保留率：10/10
静默丢失 id：0
```

**必须说明这个 A/B 测的是什么**：它测“预算是否把答对问题所需的那篇文档挤出去”，不测答案质量——后者需要真实模型，本环境无法自动化。压缩率从 0% 变成 48% 的过程本身也是个教训：第一版语料只有 4 篇，预算从未被压到，A/B 是空转的。测试没压力，等于没测试。

顺带修了统计口径错误：Q10/Q12 是 `expect: no_answer` 的负向用例，把“未保留文档”计入失败是错的，现已单列。

---

## 8. 回归结果

| 套件 | 结果 |
|---|---|
| `unittest discover` | **160 passed**（新增 35 项：stages 17 / budget 10 / agent_context 4 / chat 4） |
| `scripts/e2e_cli.py` | 8/8 |
| `scripts/e2e_api.py` | 10/10 |
| `scripts/e2e_bridge.py` | 4/4 |
| `scripts/context_ab.py` | 通过（0 回退 / 0 静默丢失） |

---

## 9. 本轮仍存在的局限

1. **A/B 未测答案质量**。只测结构保留，不测“预算后答案是否一样好”。要测需要可用模型，本轮不具备。
2. **窄计划的评估语义是新的**。`not_applicable` 让窄计划可以通过，但“通过”只意味着**它承诺的检查**通过了；一个只做风险审查的计划，报告里没有策略结论，读者必须自己意识到这点（报告已显式标注未执行阶段）。
3. **`FULL_INLINE_TOKENS=360` 是拍的**。它决定单条文档能否完整内联，取值缺乏实测支撑；真实语料下应通过 A/B 调参。
4. **桥接模式仍需人在环路**。F 层只有回放与降级可自动化，实况路径依赖人工/Agent 应答。
5. **`assessment_status` 是新增契约**。历史运行的产物没有该字段，评估会判为失败——这是刻意的：宁可让旧产物显式不合格，也不要让“无声明”被读成“无风险”。
