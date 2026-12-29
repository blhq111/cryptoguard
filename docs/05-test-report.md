# CryptoGuard 测试报告

## 0. 当前状态（v0.7，2026-12-29，本节为最新事实）

> 下方 §1–§5 是 **v0.2（2026-10-25）的历史存档**，其中 "109 项" 等数字仅代表当时基线，不代表当前状态。保留原文是为了可追溯，不做静默改写。

| 命令 | 实际结果 |
|---|---|
| `PYTHONPATH=src python3 -m unittest discover -s tests -q` | `Ran 277 tests`，`OK` |
| `PYTHONPATH=src python3 scripts/check.py` | 17/17 通过（含实时数据回放、事件链篡改校验与五级 trace），`reports/check.json` |
| `PYTHONPATH=src python3 -m cryptoguard trace <run_id>` | 五级 span 树，`cost_coverage=1.0`，`integrity.status=OK` |
| `PYTHONPATH=src python3 -m cryptoguard verify <run_id>` | `status=OK`，事件/产物/报告三层校验通过；篡改后退出码 1、`status=TAMPERED` |
| `PYTHONPATH=src python3 -m cryptoguard demo --enable-live-data --live-replay` | `COMPLETED`，8 条 `LIVE-*` 证据，评估通过 |
| `PYTHONPATH=src python3 -m cryptoguard demo --enable-live-data` | `COMPLETED`，`modes=['live','mock']`，真实 OKX/CoinGecko/Blockchair/RSS 数据 |
| `PYTHONPATH=src python3 scripts/acceptance.py` | 8/8，`passed=true`，`fully_verified=true` |
| `PYTHONPATH=src python3 scripts/acceptance.py --offline` | 6 PASS / 2 SKIP / 0 FAIL，`passed=true`，`fully_verified=false` |
| `PYTHONPATH=src python3 scripts/acceptance.py --offline --require-live` | 4 FAIL（SKIP 被提升），退出码 1 |
| `PYTHONPATH=src python3 -m cryptoguard evaluate` | 5/5 用例，18 项不变量全 `true` |
| `PYTHONPATH=src python3 scripts/ab_agents.py` | 三臂 COMPLETED，`NO_MEASURABLE_QUALITY_GAIN_UNDER_MOCK` |
| `python3 -m pytest -q` | **不可用**（`No module named pytest`）；主入口是 unittest，pytest 为可选 dev 依赖 |

v0.7 相对 v0.7-dev 新增 `test_trace.py`（12 项）：五级父子 span、成本覆盖率、付费模型汇总、工具/模型 span 对齐、重试、窄计划、幂等持久化、无隐藏推理文本、CLI 输出；并修复 legacy 续链误报。累计 277 项，详见 `docs/19-trace-hierarchy.md`。

v0.7-dev 相对 v0.6 新增 `test_integrity.py`（14 项）：创世锚与链式连续、payload/元数据篡改、事件删除/插入、产物内容与列摘要篡改、报告文件篡改/缺失、v4→v5 迁移 legacy 标记、CLI 退出码。累计 265 项，详见 `docs/18-event-integrity.md`。

v0.6 相对 v0.5 新增 `test_live_data.py`（21 项）：统一信封、回放不冒充实时、新鲜度、URL 白名单与 SSRF 防护、跨源冲突、注入检测、部分/全部源失败、默认不注册、直接查询命令、端到端回放与源故障降级。累计 251 项。

v0.5 相对 v0.2 新增 36 项测试，分组如下：

| 测试文件 | 项数 | 覆盖 |
|---|---|---|
| `test_acceptance_contract.py` | 9 | 三态验收语义、SKIP 提升、离线门禁零第三方依赖 |
| `test_agent_loop.py` | 15 | 白名单越权、危险参数、symbol 强制、轮数上限、降级补齐、产物契约一致 |
| `test_operator_plan.py` | 6 | 人工声明窄计划、依赖/强制阶段校验、历史 config 兼容 |
| `test_ab_agents.py` | 6 | 对照实验口径、负结果不被美化、真实单臂指标形状 |

**重要口径**：`--offline` 下的 2 个 SKIP 不是失败，也不是通过；它们如实记录"真实模型问答层未验证"。`fully_verified=false` 是这一事实的机器可读表达。

---

## 1. 历史基线：最终执行命令与结果（v0.2，2026-10-25，存档）

- 最终验证日期：2026-10-25（v0.2）
- 环境：macOS（darwin）、Python 3.13.12、标准库 unittest、SQLite（WAL）
- 网络与凭证：测试不需要网络、模型 API key 或行情凭证；DeepSeek 适配器通过本地回环桩服务验证
- 结论：**109 项测试全部通过，0 失败、0 跳过；黄金评估 5/5 通过。**

### 执行命令与结果（当时）

```bash
export PYTHONPATH="$PWD/src"
python3 -m unittest discover -s tests -v      # Ran 109 tests, OK
python3 -m cryptoguard --db /tmp/cg.db evaluate  # suite cryptoguard-offline-golden-v2, passed=true
python3 -m compileall -q src tests            # 退出码 0
```

| 命令 | 结果 |
|---|---|
| `unittest discover -s tests -v` | `Ran 109 tests`，`OK`，退出码 0，耗时 13.9s |
| `cryptoguard evaluate` | 退出码 0，`passed=true`，5/5 用例通过 |
| `compileall -q src tests` | 退出码 0（仅证明可编译，不替代行为测试） |

测试使用 `tempfile` 独立目录并在 `addCleanup` 中删除，因此**不再向仓库 `data/` 写入测试数据库**（由 `test_no_database_left_in_repo_data_dir` 守护）。

## 2. 测试覆盖明细（109 项）

### 2.1 评估不变量（8 项，`test_evaluation_invariants.py`）

| 测试 | 验证点 |
|---|---|
| `test_healthy_asset_passes_without_critical_risk` | **核心回归**：无 critical 风险不得被判失败 |
| `test_critical_asset_passes_when_consistently_blocked` | 有 critical 且一致阻断时通过 |
| `test_decision_must_match_its_own_risk_profile` | 不变量是"决策与风险一致"，不是固定结论 |
| `test_uncited_claim_fails` | 无证据主张必须失败 |
| `test_unknown_risk_ids_are_not_a_failure` | 出现未枚举的新风险不算系统故障 |
| `test_declared_scenario_is_reported_separately` | 黄金用例期望不匹配不影响系统通过 |
| `test_quarantine_must_match_detected_samples` | 隔离清单必须等于实际检出样本 |
| `test_delivery_checks_run_after_report_exists` | 交付检查在报告生成后执行 |

### 2.2 工作流与预算（13 项，`test_workflow.py`）

| 测试 | 验证点 |
|---|---|
| `test_human_approval_gate_and_e2e` | 审批前无业务工具；完整流程、阻断、报告落盘 |
| `test_healthy_asset_completes_and_is_eligible` | 健康资产走到 `COMPLETED` 且决策为可模拟 |
| `test_audit_attribution_uses_real_role_names` | 工具调用归属真实角色，不再是 `onchain_data` |
| `test_tool_budget_is_persisted_across_resume` | **反复恢复也不能突破工具预算** |
| `test_cost_budget_is_enforced_and_actual_cost_recorded` | 成本上限生效，已发生成本保留 |
| `test_plan_degrades_when_model_is_unavailable` | **模型中断时计划降级，Run 仍完成且规则结论仍阻断** |
| `test_model_call_budget_is_enforced` | 模型调用上限 |
| `test_step_budget_stops_run` | 步数上限 |
| `test_zero_wall_clock_budget_fails_closed` | 零墙钟预算安全失败 |
| `test_transient_tool_failure_is_retried` | 首次暂时失败、二次成功 |
| `test_crash_resume_uses_next_checkpoint_without_duplicate_collection` | 检查点后崩溃恢复不重复取数 |
| `test_invalid_approval_transition_rejected` | 非审批状态不能重复批准 |
| `test_no_database_left_in_repo_data_dir` | 测试不污染仓库 |

### 2.3 工具与安全（12 项，`test_security_tools.py`）

| 测试 | 验证点 |
|---|---|
| `test_real_trade_denied_before_execution` | 未注册真实订单 + `real=true` 在参数校验前拒绝并留审计 |
| `test_simulation_false_denied` | 禁止把模拟工具改为非模拟 |
| `test_guard_rejects_unknown_dangerous_names` | transfer/withdraw/sign 等名称一律拒绝 |
| `test_every_symbol_scoped_tool_rejects_foreign_symbol` | **5 个符号级工具对错误 symbol 统一返回 `NO_DATA`，不可重试** |
| `test_symbol_scoped_tools_return_data_for_own_symbol` | 正确 symbol 正常返回 |
| `test_live_web_tools_register_only_when_enabled_and_keyed` | **网络工具不会意外注册** |
| `test_web_search_offline_contract` | 离线检索与在线同契约，标记 `untrusted` |
| `test_unknown_params_rejected` | 未知参数拒绝 |
| `test_schema_bounds` | 数值边界由 Schema 确定性校验 |
| `test_tool_timeout_is_structured` | 超时返回结构化可重试错误 |
| `test_secret_redaction_and_injection_detection` | 中英文注入识别、秘密脱敏 |
| `test_untrusted_text_is_labelled_and_bounded` | 外部文本被包裹并截断 |

### 2.4 DeepSeek 适配器（12 项，`test_deepseek_adapter.py`，本地回环桩服务）

| 测试 | 验证点 |
|---|---|
| `test_request_shape_disables_thinking_and_demands_json` | `response_format=json_object`、`thinking=disabled`、system prompt 声明不可信 |
| `test_token_accounting_and_cost` | usage 解析与人民币成本计算（含缓存命中） |
| `test_cost_formula_uses_peak_prices` | 高峰价口径：flash 输入 2 元/M、输出 8 元/M |
| `test_model_aliases_resolve` | `ds-4.1-flash` 等别名归一为 `deepseek-flash` |
| `test_invalid_json_is_repaired_once_and_tokens_are_summed` | 一次修复重试，token 累计 |
| `test_non_object_json_is_rejected` | 非 object JSON 拒绝 |
| `test_unauthorized_maps_to_validation_error` | 401 → 配置类错误，不重试 |
| `test_server_error_maps_to_source_unavailable` | 5xx → 可用性错误，可重试 |
| `test_retry_then_success` | 退避重试后成功 |
| `test_provider_requires_key` | 无 key 时明确报错而非静默降级 |

### 2.5 本地控制台 API（8 项，`test_webapp.py`，真实回环 HTTP 服务）

| 测试 | 验证点 |
|---|---|
| `test_console_assets_are_served` | `/`、`/styles.css`、`/app.js` 正常返回 |
| `test_path_traversal_is_blocked` | `../`、`%2e%2e`、编码穿越全部 404 |
| `test_health` / `test_bootstrap_shape` | 健康检查与启动数据契约（9 个工具、禁止真实交易） |
| `test_create_approve_and_complete` | UI 侧完整链路：创建 → 待审批 → 审批 → 后台执行 → 完成 → 决策/报告 |
| `test_write_guards` | 非 JSON 415、跨域 Origin 403、空目标 400 |
| `test_unknown_run_returns_404` | 未知运行 404 |

### 2.6 知识库 / 问答 / RSI（49 项，v0.3 新增）

| 文件 | 数量 | 覆盖点 |
|---|---|---|
| `test_kb.py` | 17 | 中文 bigram 分词、停用词、切块边界与重叠、内容哈希、重复入库、索引重建、**覆盖率门槛使拒答成为可能**、**相对阈值单独存在时永远无法拒答**（回归守卫）、资产加权翻转排序、删除后立即退出索引 |
| `test_chat.py` | 13 | 检索摘要模式带引用、无依据拒答、合法引用保留、非法引用丢弃并标记 `ungrounded`、模型自承证据不足、记忆只作背景（payload 校验）、显式记忆写入、记忆召回、抽取记忆需模型、抽取项为 `inferred`、反馈持久化、会话历史与删除、空问题拒绝 |
| `test_rsi.py` | 13 | 状态结构、指标有界、安全内核拒越界、单代采纳真实改进、噪声级变动被门槛拒绝、算子权重更新并归一、实验记录含算子、回滚恢复、未采纳不可回滚、代数上限、指纹随黄金集变化、**目标变更后血缘从第 1 代重启**、空黄金集拒绝 |
| `test_webapp.py`（新增 6） | 6 | 资料库入库/检索/删除、seed 接口、会话往返与反馈、空问题 400、记忆接口、RSI 状态/推进/回滚 |

### 2.7 控制台外壳契约（7 项，`test_web_shell.py`，v0.3.1 新增）

| 测试 | 验证点 |
|---|---|
| `test_shell_has_controls` | 静态外壳确实存在导航与主操作按钮 |
| `test_every_static_control_declares_a_handler` | **每个静态控件必须声明 `data-act` 或 `data-view`**（否则点击被静默忽略） |
| `test_every_data_view_is_routable` | 每个 `data-view` 都在路由白名单内 |
| `test_every_data_act_has_a_handler` | 每个 `data-act` 都有对应处理分支 |
| `test_click_delegation_matches_both_attributes` | 点击委托必须同时匹配 `data-act` 与 `data-view`（防止回归） |
| `test_nav_items_are_real_buttons` | 导航使用 `<button type=button>`，保留键盘可达性 |
| `test_selftest_harness_is_available` | 浏览器内自测脚本按需加载，人工验证入口不会丢失 |

这组测试针对真实缺陷：侧边栏 8 个导航项与「新建研究」按钮此前**没有任何点击处理**（委托只认 `data-act`，而导航用的是 `data-view`；主按钮则两者都缺）。截图无法发现这类问题——控件在失效与正常时长得完全一样。已做变异验证：回退修复后该组 4 项失败，恢复后全绿。

合计：`53 + 49 + 7 = 109`。

## 3. 端到端与故障演示（实测）

| 场景 | 命令 | 结果 |
|---|---|---|
| AUR 有 critical 风险 | `cryptoguard demo` | `COMPLETED`，10 步 / 5 次模型调用，决策 `BLOCKED_PENDING_HUMAN_RISK_REVIEW` |
| HLT 无 critical 风险 | `run --fixture examples/helios_fixture.json --auto-approve` | `COMPLETED`，决策 `ELIGIBLE_FOR_LIMITED_SIMULATION` |
| 工具暂时失败 | `run --fail-tool-once market_data` | 审计可见 `retryable_error → tool_retry → success` |
| 检查点后崩溃 | `run --crash-after collection` + `resume` | 从下一阶段恢复，`market_data` 版本仍为 1 |
| 预算绕过 | `max_tool_calls=5` 连续 resume 4 次 | 累计调用恒为 5，每次均 `BudgetExceeded` |
| 模型中断 | `--model-provider deepseek` + 不可达 Base URL | `COMPLETED`；计划与 4 个角色全部标 `degraded`，规则仍产出 5 项风险并阻断，报告含降级横幅 |

## 4. 测试迭代记录（保留失败，便于追溯）

1. v0.1 的 `test_estimated_cost_budget_is_enforced` 曾因测试替身成本为 0 而失败；v0.2 改为 `estimated_cost_cny` 显式配置。
2. 引入 `actual_cost()` 后，Mock 无 token 计量导致成本恒为 0，成本预算不再生效——该失败被 `test_cost_budget_...` 捕获，修复方式是"有 usage 用计量成本，无 usage 回落到配置估值"。
3. 控制台首轮渲染整页发暗：`.modal-root[hidden]` 的 `display:grid` 覆盖了 `hidden` 语义，遮罩层常驻。已修复并保留 `[hidden]` 规则。
4. 图表首版用 `preserveAspectRatio="none"` 导致文字横向拉伸、Y 轴标签重叠；改为等比缩放并按像素距离抑制重叠标签。

## 5. 未覆盖与剩余风险

1. 未用真实模型、真实行情、真实链上节点或真实新闻执行过；DeepSeek 路径仅验证了请求形状、计量与错误映射。
2. 未做并发多 worker、跨进程恢复、PostgreSQL 与迁移演练；SQLite 写入在控制台并发下依赖 WAL 与重试，未做压测。
3. 未做外部渗透测试、供应链审计或防篡改账本；事件链目前是普通表，不是哈希链。
4. 工具超时测试使用本地慢工具，未验证真实网络栈下的取消语义。
5. 控制台无认证，默认只绑 `127.0.0.1`；绑到其他地址会打印警告，但不提供访问控制。
6. 测试夹具为虚构小样本，不能证明开放世界风险发现率、真实数据错误率或投资收益。

因此本报告支持"离线工程闭环 + 本地控制台可用"，不支持"生产系统已验收"或"真实投研正确性已证明"。
