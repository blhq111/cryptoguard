# CryptoGuard 事件哈希链与完整性校验（I3-3，v0.7-dev）

> 日期：2026-12-29 ｜ 基线：`v0.6`（commit `cba79f6` / README `99ffdf1`），251 项单测、14 项离线门禁
> 依据：`docs/03-design.md` §4.4/§6（"MVP 日志不是防篡改账本；后续需完整性签名""临时文件原子 rename 和产物清单核对"）、`docs/07-iteration-plan.md` §0 I3-3、`docs/15-goals-and-gap-analysis.md` §4.2（"事件可回放但不可校验篡改"）、`docs/16-iteration-report.md` §9。
> 本文所有结果来自本机实跑；未验证项与局限如实列出。

---

## 1. 目标与范围

### 1.1 一句话目标

让一次 Run 的事件流、产物与报告文件具备**可机器校验的篡改证据**：`cryptoguard verify <run_id>` 能明确回答「这条审计链自写入以来是否被动过」。

### 1.2 纳入本次迭代

| ID | 文档原要求 | 本次实现 |
|---|---|---|
| I3-3a | 事件 append 时带前序哈希，形成可校验链 | `events` 表新增 `prev_hash` / `event_hash`，每次写入基于该 Run 上一条事件哈希计算 SHA-256 |
| I3-3b | 篡改任一事件后 `cryptoguard verify <run_id>` 报错 | 新增 `src/cryptoguard/integrity.py` 与 `verify` 子命令，检测 payload/元数据修改、删除、插入、断链 |
| I3-3c | 产物清单校验 | `artifacts.content_sha256` + `artifact_saved` 事件内嵌摘要，双重校验 |
| I3-3d | 报告重复恢复不产生同名覆盖 | 保留已有 `tmp + atomic rename`；补充 `json_sha256`，`verify` 校验磁盘报告文件摘要 |

### 1.3 明确非目标

- 不做数字签名、外部 append-only 账本、多节点一致性或时间戳服务（本地单人工具的定位不变）。
- 不重写事件模型、不改变 `replay` / 控制台现有事件消费契约（新增字段为向后兼容追加）。
- 不回补历史事件的哈希：旧数据无法事后证明未被修改，必须诚实标记为不可验证。
- 不涉及真实交易、密钥管理、网络请求或多租户鉴权。

---

## 2. 设计方案

### 2.1 哈希链

```text
genesis = SHA256("cryptoguard:event:v1:" + run_id)
event_1.prev_hash = genesis
event_1.event_hash = SHA256(canon([prev_hash, run_id, trace_id, kind, actor, payload_json, created_at]))
event_n.prev_hash = event_(n-1).event_hash
event_n.event_hash = SHA256(canon([prev_hash, run_id, trace_id, kind, actor, payload_json, created_at]))
```

- `payload_json` 取**已脱敏并写入 SQLite 的原始字符串**，不是重新序列化的对象，避免浮点/键序差异导致假阳性。
- `canon` 为 `json.dumps(..., ensure_ascii=False, separators=(",", ":"))`，标准库实现，零第三方依赖。
- 创世锚绑定 `run_id`：交换两个 Run 的事件行会被检测出来。
- 删除中间事件 → 下一条 `prev_hash` 与预期不符（`CHAIN_BREAK`）；删除首条 → 首条 `prev_hash` 与创世锚不符；修改任一字段 → `EVENT_DIGEST_MISMATCH`；插入伪事件 → 链断裂/摘要不符。

### 2.2 三层校验与误差分类

| 层 | 校验对象 | 失败码 |
|---|---|---|
| 事件链 | `prev_hash` 连续性、创世锚、逐条重算 `event_hash` | `CHAIN_BREAK` / `EVENT_DIGEST_MISMATCH` |
| 产物 | 每条 `artifacts.content_json` 的 SHA-256 与 `content_sha256` 列；`artifact_saved` 事件内嵌摘要与产物表一致 | `ARTIFACT_DIGEST_MISMATCH` / `ARTIFACT_EVENT_MISMATCH` |
| 报告文件 | 磁盘上 `*.md` / `*.json` 与 `final_report.paths.markdown_sha256` / `json_sha256` 一致 | `REPORT_MISSING` / `REPORT_DIGEST_MISMATCH` |

`artifact_saved` 事件内嵌摘要是关键：它把「产物列摘要」纳入事件链保护。若攻击者同时改写 `content_json` 与 `content_sha256` 列，事件链中未改动的 `artifact_saved` 摘要仍会与之冲突。

### 2.3 状态语义（不把不可验证伪装成通过）

| `status` | `ok` | 含义 | CLI 退出码 |
|---|---|---|---|
| `OK` | `true` | 三层校验全部通过，无 legacy 缺口 | 0 |
| `TAMPERED` | `false` | 检出修改/删除/断链/文件不符 | 1 |
| `LEGACY_UNCHAINED` | `false` | 仅存在未上链的历史事件（v5 之前），**不能证明未被篡改** | 1 |
| `NOT_FOUND` | `false` | Run 不存在 | 1 |

历史库升级到 schema v5 时：新列默认空串，产物摘要由迁移步骤按现有 `content_json` 回填；**事件哈希不回填**。`verify` 遇到空 `event_hash` 一律返回 `LEGACY_UNCHAINED`，新写入事件仍从该 Run 最后一条哈希续链。

### 2.4 迁移与兼容性

- `SCHEMA_VERSION = 4 → 5`，沿用只追加的迁移阶梯 `_MIGRATIONS[5]`：
  - `events` 增 `prev_hash`、`event_hash`；`artifacts` 增 `content_sha256`；建 `idx_events_run_chain` 索引。
- `Repository.events()` 返回字典自动携带 `prev_hash` / `event_hash`，控制台与 `replay` 无需改动；新增 `raw_events()` / `raw_artifacts()` 供完整性校验读取精确字符串。
- `write_reports()` 在原有 `markdown_sha256` 基础上增加 `json_sha256`；旧 Run 缺少该字段时列入 `skipped` 而非报错。

---

## 3. 开发实现说明

| 文件 | 改动 |
|---|---|
| `src/cryptoguard/integrity.py` | **新增**：`canonical_sha256`、`genesis_hash`、`event_digest`、`verify_event_chain`、`verify_artifacts`、`verify_report_files`、`verify_run` |
| `src/cryptoguard/storage.py` | `SCHEMA_VERSION=5`；迁移阶梯 + 产物摘要回填；`event()` 计算并写入前序/当前哈希；`save_artifact()` 写入 `content_sha256` 并在 `artifact_saved` 事件携带摘要；新增 `raw_events()`/`raw_artifacts()` |
| `src/cryptoguard/reporting.py` | `write_reports()` 返回 `json_sha256` |
| `src/cryptoguard/cli.py` | 新增 `verify <run_id>` 子命令，输出 JSON 诊断，按 `ok` 返回 0/1 |
| `scripts/check.py` | 新增 `verify-chain`、`cli-verify` 两项门禁（含 payload 篡改、事件删除、产物篡改、报告文件篡改与 CLI 退出码断言） |
| `tests/test_integrity.py` | **新增 14 项**测试 |
| `tests/test_acceptance_contract.py` | 门禁覆盖清单追加 `verify-chain`、`cli-verify` |

---

## 4. 开发测试用例与结果（本机实跑）

### 4.1 单元测试：`tests/test_integrity.py`（14 项）

| 用例 | 验证点 | 结果 |
|---|---|---|
| `test_completed_run_verifies_ok` | 完整 Run 三层校验全通过，无 skipped | PASS |
| `test_genesis_and_chain_are_contiguous` | 创世锚、逐条 `prev_hash` 与 `event_hash` 重算一致 | PASS |
| `test_report_writer_records_both_digests` | md / json 双摘要与磁盘内容一致 | PASS |
| `test_payload_tamper_detected` | 改 `payload_json` → `EVENT_DIGEST_MISMATCH` | PASS |
| `test_metadata_tamper_detected` | 改 `actor` → `EVENT_DIGEST_MISMATCH` | PASS |
| `test_event_deletion_detected` | 删中间事件 → `CHAIN_BREAK` | PASS |
| `test_event_insertion_detected` | 插入伪造事件 → `TAMPERED` | PASS |
| `test_artifact_content_tamper_detected` | 改 `content_json` → `ARTIFACT_DIGEST_MISMATCH`，事件链仍完整 | PASS |
| `test_artifact_digest_and_content_rewritten_together_detected_by_event` | 同时改内容与列摘要 → 事件链内嵌摘要检出 `ARTIFACT_EVENT_MISMATCH` | PASS |
| `test_artifact_event_digest_tamper_detected` | 改 `artifact_saved.payload.sha256` → `EVENT_DIGEST_MISMATCH` | PASS |
| `test_report_file_tamper_detected` | 篡改 markdown → `REPORT_DIGEST_MISMATCH` | PASS |
| `test_report_file_missing_detected` | 删除 markdown → `REPORT_MISSING` | PASS |
| `test_v4_migration_backfills_artifacts_and_flags_legacy_events` | v4 库升级 v5、产物摘要回填、旧事件标 `LEGACY_UNCHAINED` | PASS |
| `test_cli_verify_exit_codes` | CLI 正常 0 / 篡改 1 / 未知 Run 1 | PASS |

### 4.2 实跑汇总

```text
PYTHONPATH=src python3 -m unittest discover -s tests -q
    → Ran 265 tests in ~14.7s / OK（251 基线 + 14 新增）

PYTHONPATH=src python3 scripts/check.py
    → 16/16 通过（compile, unit, golden, e2e-cli 8/8, e2e-api 10/10,
      e2e-bridge 4/4, security, offline-demo, offline-demo-artifacts,
      agent-loop-demo, agent-loop-artifacts, ab-agents, live-replay-demo,
      live-replay-artifacts, verify-chain, cli-verify），耗时 23.85s

PYTHONPATH=src python3 scripts/acceptance.py --offline
    → 6 PASS / 2 SKIP / 0 FAIL，passed=True，fully_verified=False
      （L6 两层因离线模式跳过，如实记录）

# 干净 demo 的 verify 输出节选
{"ok": true, "status": "OK", "event_count": 33, "events_verified": 33,
 "artifacts_checked": 15, "artifact_events_referenced": 15,
 "report_files_checked": 2, "errors": [], "skipped": []}
```

---

## 5. 验收标准（可执行）

| # | 命令 | 期望 |
|---|---|---|
| A1 | `PYTHONPATH=src python3 -m unittest discover -s tests -q` | `Ran 265 tests`，`OK` |
| A2 | `PYTHONPATH=src python3 scripts/check.py` | 16 项全 PASS，退出码 0，写 `reports/check.json` |
| A3 | `PYTHONPATH=src python3 -m cryptoguard demo --db <tmp> --report-dir <tmp>` 后 `PYTHONPATH=src python3 -m cryptoguard verify <run_id> --db <tmp>` | 退出码 0，`status=OK`，事件/产物/报告计数均 > 0 |
| A4 | 修改任一 `events.payload_json` 后重跑 A3 | 退出码 1，`status=TAMPERED` |
| A5 | 删除任一事件后重跑 A3 | 退出码 1，`status=TAMPERED` 且含 `CHAIN_BREAK` |
| A6 | 修改任一 `artifacts.content_json` 后重跑 A3 | 退出码 1，`status=TAMPERED` 且含 `ARTIFACT_DIGEST_MISMATCH` |
| A7 | 修改磁盘报告文件后重跑 A3 | 退出码 1，`status=TAMPERED` 且含 `REPORT_DIGEST_MISMATCH` |
| A8 | 对升级自 v4 的旧库执行 `verify` | 退出码 1，`status=LEGACY_UNCHAINED`，不声称已验证 |
| A9 | `PYTHONPATH=src python3 scripts/acceptance.py --offline` | `passed=True`，2 个 SKIP 如实列出 |

**反指标**：不得通过降低 `verify` 的检查范围、把 `LEGACY_UNCHAINED` 计入 `ok`、或删除篡改用例来「提升通过率」。

---

## 6. 风险、常见坑与部署建议

| 项 | 说明 |
|---|---|
| **不是防恶意全权篡改** | 哈希链提供篡改**证据**，不提供签名与不可否认性。持有 SQLite 写权限且知晓算法者可重算整条链。生产合规审计需签名密钥 + 外部只追加存储 |
| **单进程假设** | `event()` 读最后一条哈希再插入，未对 `events` 表加独占事务；当前项目文档明确"单进程、单用户、无并发 worker"。多 worker 并发写同一 Run 会产生分叉链 |
| **legacy 不可补证** | 升级 v5 前已存在的事件没有哈希，永远不能被判为 `OK`；如需全链验证，应以新 Run 重新执行 |
| **报告路径为绝对路径** | `final_report.paths` 记录生成当时的绝对路径；移动报告目录后 `REPORT_MISSING` 属预期，需保持路径或重新运行 |
| **dev / prod 建议** | dev：默认 SQLite + `verify` 足够；prod（若将来开放多人使用）：增加 HMAC/签名、独立只读审计副本、定期 `verify` 巡检与告警、访问控制与保留策略 |
| **常见坑** | 用重新序列化的 payload 重算哈希（键序/空格不一致）；把 SKIP/legacy 算作通过；只校验报告 md 忘记 json；仅校验列摘要而忽略事件内嵌摘要 |

---

## 7. 待确认问题与交接缺失信息

1. **是否需要数字签名 / 合规账本**：当前实现是本地哈希链，若目标场景要求对抗「有数据库写权限的攻击者」或满足合规留痕，需要确认签名密钥托管方式与外部只追加存储（超出当前单用户定位）。
2. **历史库处置策略**：本机 `data/*.db` 中已有 v4 及更早 Run（如 `data/cryptoguard.db`）。升级后这些 Run 的 `verify` 将返回 `LEGACY_UNCHAINED`；是保留历史只读、还是重跑生成新 Run，需使用者确认。
3. **是否纳入控制台 UI**：本次仅提供 CLI `verify`；研究台「审计回放」页是否要展示链状态与首/末哈希，需确认 UI 设计。
4. **交接文档未提供的信息（未自行臆造）**：
   - 本次迭代的**目标版本号**（文档仅建议 `v0.7` 标签，未确认是否随本轮发版；当前 `pyproject.toml` 仍为 `0.2.0`，与 `v0.6` 标签已存在不一致）；
   - 是否允许**推送到 GitHub** 及是否打标签（本次仅本地提交，未推送）；
   - 本轮之后的优先级裁决：`docs/15`/`docs/16`/`docs/17` 给出的下一阶段顺序不完全一致（真实模型 + 金标准质量对照 / 任务模板自动路由 / 标的级真实数据替换夹具），需明确选哪一项；
   - 真实标的级数据源的**服务条款与许可确认**（`docs/17` §8.5 明确列为前置条件）。
