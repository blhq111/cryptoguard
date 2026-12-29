# CryptoGuard 调研闭环与五级 Trace 层级（I3-2，v0.7）

> 日期：2026-12-29 ｜ 基线：`d0f1ee1`（v0.7-dev，事件哈希链与 `verify`）
> 依据：`docs/07-iteration-plan.md` §0 I3-2、`docs/15-goals-and-gap-analysis.md` §4.2、`docs/03-design.md` §6（"关联 ID 当前以 run_id 作为 trace ID…后续可将事件映射到 OpenTelemetry spans"）。
> 本文所有数字来自本机实跑；不可达端点与未验证项如实登记。

---

## 1. 实际调研结果（决定本轮做什么）

| 调研项 | 命令 / 观察 | 结论 |
|---|---|---|
| 完整交付验收 | `PYTHONPATH=src python3 scripts/acceptance.py` | **8/8 PASS，`passed=True`，`fully_verified=True`**（L1 265 项 / L2 8/8 / L3 10/10 / L4 4/4 / L5 浏览器 17 项 + 完整对话 / L6 两层真实模型问答） |
| 实时公开数据源（首次探测） | `PYTHONPATH=src python3 -m cryptoguard live --limit 3` | **三类源全部不可达**（news、blockchair、okx 均 `URLError` / `NoDataError`），与 GitHub 同时受当时网络阻断，属环境约束而非代码缺陷 |
| 实时公开数据源（网络恢复后复测） | 同上 + `demo --enable-live-data` + `verify` + `trace` | **三类源全部恢复**（RSS 4/4、Blockchair、OKX/CoinGecko）；真实 live Run `run_004273d3e88f`：`verify=OK`（33 事件 / 15 产物 / 2 报告），`trace` 35 span（10 stage / 7 agent / 5 model / 12 tool），`cost_coverage=True` |
| GitHub 连通性 | `ssh -T -p 443 ... git@ssh.github.com`、`curl` 代理 63603 / 1082 / 直连、`dangerouslyDisableSandbox` | 首次探测均返回 `Connection closed by 198.18.0.x` / `CONNECT tunnel failed 503` / `SSL_ERROR_SYSCALL`；网络恢复后 `git push origin main` 成功（`99ffdf1..c33a3da`） |
| 上一个迭代的自查缺陷 | 在 v4 迁移库上 `repo.event()` 续写一条事件后 `verify_run` | **发现真实缺陷**：旧事件无 `event_hash`，新事件误以创世锚为 `prev_hash`，导致误报 `CHAIN_BREAK` + `EVENT_DIGEST_MISMATCH`、`status=TAMPERED`（应为 `LEGACY_UNCHAINED`） |
| 仓库元数据 | `pyproject.toml` | 版本仍为 `0.2.0`，与已发布 `v0.6` 标签不一致（`docs/15` R-3 同类文档失真问题） |
| 剩余可执行缺口 | `docs/07` §0 I3-2/3 | I3-3 已完成；I3-2「trace 层级 / span 父子树 + `cryptoguard trace`」仍未做，且完全离线可验证 |

**因此本轮方案**：先修 `verify` 的 legacy 续链误报与版本元数据，再实施有明确验收判据的 I3-2；不启动依赖实时网络或第三方许可的标的级数据替换，也不臆造自动模板路由（文档已明确缺少标注数据）。

---

## 2. 修复：legacy 续链误报

- `storage.py::Repository.event()`：上一条事件存在但 `event_hash` 为空时，写入 `prev_hash=""`（显式表示「前序不可验证」），不再冒充创世锚。
- `integrity.py::verify_event_chain()`：允许 legacy 后继事件的 `prev_hash=""` 与 `expected_prev=""` 匹配，并按 `prev_hash=""` 重算其摘要；原有 `LEGACY_EVENT_HASH_MISSING` 仍保留，整体状态维持 `LEGACY_UNCHAINED`，**绝不升级为 `OK`**。
- 回归测试：`tests/test_integrity.py::test_v4_migration_backfills_artifacts_and_flags_legacy_events` 追加「迁移后续写事件」断言。

---

## 3. 设计方案：五级 Trace 层级（I3-2）

### 3.1 层级与数据来源

```text
run (run_id, state)
 └── stage (由 state_transition 事件切分，name = 目标状态)
      └── agent (stage 内按 actor 聚合)
           ├── model (model_call 事件：provider/model、latency、cost、tokens、degraded)
           └── tool  (tool_calls 表：call_id、tool_name、status、duration_ms)
```

- 全部 span 由**不可变审计记录**（`events`、`tool_calls`、`runs`）确定性推导，不新增埋点，因此树与审计日志不会互相矛盾。
- `trace_spans` 表（schema v6）持久化 `span_id / run_id / parent_id / kind / name / actor / start_at / end_at / duration_ms / cost_cny / prompt_tokens / completion_tokens / meta_json`；`cryptoguard trace <run_id>` 幂等重建该 Run 的 span。
- 成本与 token 自底向上按**树深度**汇总（不是按 span_id 长度，否则 `agent:1` 会先于 `model:1` 汇总而丢失成本——本轮实测中发现并修复的排序缺陷）；根 span 汇总值与 `runs.cost_cny`、`model_call` 事件数交叉核对，输出 `cost_coverage`、`cost_coverage_ok`、`model_call_coverage`、`unattributed_cost_cny`。
- 输出同时包含机器可读 `tree` 与人类可读 `lines`（含 `duration=`、`cost=`、`tokens=`）；附 `integrity.status` 关联 I3-3 哈希链状态。
- 不记录隐藏推理文本（docs/03 §6 约束）。

### 3.2 实现清单

| 文件 | 改动 |
|---|---|
| `src/cryptoguard/trace.py` | **新增**：`build_spans`、`persist_spans`、`trace_run`、树/文本渲染 |
| `src/cryptoguard/storage.py` | `SCHEMA_VERSION=6`、迁移阶梯 + `trace_spans` 表、`trace_spans()` 读取、legacy 续链修复 |
| `src/cryptoguard/integrity.py` | legacy 后继事件链校验 |
| `src/cryptoguard/cli.py` | 新增 `trace <run_id>` 子命令 |
| `scripts/check.py` | 新增 `trace` 门禁（17 项） |
| `tests/test_trace.py` | **新增 12 项**测试 |
| `pyproject.toml` | 版本 `0.2.0 → 0.7.0`，描述同步 |

---

## 4. 测试用例与结果（本机实跑）

| 命令 | 结果 |
|---|---|
| `PYTHONPATH=src python3 -m unittest discover -s tests -q` | **277 tests OK**（265 + 12） |
| `PYTHONPATH=src python3 scripts/check.py` | **17/17 PASS**（16 + `trace`） |
| `PYTHONPATH=src python3 scripts/acceptance.py --offline` | 6 PASS / 2 SKIP / 0 FAIL |
| `PYTHONPATH=src python3 scripts/acceptance.py` | 8/8 PASS，`fully_verified=True` |
| `PYTHONPATH=src python3 -m cryptoguard trace <run_id>` | 退出码 0，`span_counts` 含 5 类 span，`cost_coverage=1.0`，`integrity.status=OK` |

`tests/test_trace.py` 12 项：五级层级与无环父子树、零成本覆盖率、付费模型成本汇总（3.0 CNY 5 次调用）、工具 span 与 `tool_calls` 一致、模型 span 与 `model_call` 事件一致、重试状态可见、窄计划 stage 更少、幂等持久化且不破坏哈希链、无事件 Run、未知 Run、无隐藏推理文本、CLI 树输出与退出码。

**验收标准**：A1 277 项单测 OK；A2 17/17 门禁；A3 `trace` 输出五级父子结构且 `cost_coverage_ok=true`；A4 `trace` 幂等且 `verify` 仍 `OK`；A5 迁移后续写旧 Run `verify` 为 `LEGACY_UNCHAINED` 且无 `CHAIN_BREAK`；A6 完整验收 8/8。

---

## 5. 局限与待确认问题

1. **网络波动**：首次探测时实时数据源与 GitHub 均被阻断；网络恢复后已复测三类 live 源并成功推送，但此类外部端点可用性仍随地区与时段变化，离线回放链路是 CI 的稳定基线。
2. **trace 重建语义**：`trace_spans` 由 `cryptoguard trace` 按需重建，而非在每次事件写入时实时增量维护；若审计事件被篡改，`trace` 的 `integrity.status` 会提示，但不会自动拒绝展示。
3. **OpenTelemetry 导出**：`docs/03` §6 提及后续可映射 OTel spans；本轮仅落地本地 JSON 树与 SQLite 持久化，未引入 OTel 依赖（保持运行时零第三方依赖）。
4. **版本标签**：`pyproject.toml` 已对齐 `0.7.0`，是否打 `v0.7` 标签仍需确认；本轮未打标签。
