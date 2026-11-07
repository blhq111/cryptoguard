# 全链路闭环报告：测试 → 模型代理 → 浏览器 → 迭代

> 日期：2026-10-31 · 环境：macOS / Python 3.13.12 / 本地回环 · 无真实密钥、无真实交易
> 配套：`docs/11-e2e-test-plan.md`（用例与逐条记录）· `reports/e2e-*.json`（机器可读结果）

---

## 1. 本轮做了什么

把「测试」从一次性动作变成一条可重复执行的链路，并让它真的跑通：

```
┌─────────────┐   ┌──────────────┐   ┌───────────────┐   ┌──────────────┐
│  A 单元 125  │   │ B/C/G CLI 8  │   │  D API 10     │   │  E 浏览器点击 │
│  unittest    │→ │ e2e_cli.py   │→ │ e2e_api.py    │→ │ agent-browser│
└─────────────┘   └──────────────┘   └───────────────┘   └──────┬───────┘
                                                                │
                     ┌──────────────────────────────────────────┘
                     ▼
        ┌────────────────────────────────────────┐
        │ F 模型代理：文件桥 → WorkBuddy 模型     │
        │ 实况 5 次调用 + 回放 3 项用例           │
        └───────────────────┬────────────────────┘
                            ▼
        ┌────────────────────────────────────────┐
        │ 发现 2 个真实缺陷 → 修复 → 回归 → 复测  │
        └────────────────────────────────────────┘
```

**合计 146 项自动化检查通过**，2 个真实缺陷已修复，1 个登记未修。

---

## 2. 关键设计决策

### 2.1 为什么用"文件桥"而不是 HTTP 代理

最初设想是起一个本地 OpenAI 兼容代理，把请求转到 WorkBuddy。实测结论：**不存在可代理的 HTTP 端点**。

- `WORKBUDDY_VLM_CHAT_URL` 是固定路径的视觉接口，`POST` 直接返回 `unauthorized`，鉴权方式未公开；
- 唯一可靠的模型通道是 Agent 工具的 `model` 参数，它在应用会话内部，本地进程无法调用；
- 写死 `DEEPSEEK_API_KEY` 会破坏项目"离线可运行、不持有凭证"的前提。

于是把模型调用当作**排队请求**而非网络往返：

```
agent ──写──> /tmp/cg-bridge/<seq>_<role>.req.json
      <─读──  /tmp/cg-bridge/<seq>_<role>.res.json   ← 由 WorkBuddy 模型生成
```

收益不止"能跑"：每次交换都是一个文件，**天然可审计、可录制、可回放**。

### 2.2 两种模式，一个契约

| 模式 | 行为 | 用途 |
|---|---|---|
| live | 等待操作者应答，有超时 | 真实推理链路验证 |
| replay | 从录制记录作答，未命中即降级 | CI 确定性回归 |

回放不发明内容：未命中时返回 `degraded=True`，模型主张数为 0，只保留确定性规则底线。这正是 `F-03` 断言的东西。

### 2.3 UI 点击必须双向验证

每条 E 层用例都追加一次后端状态核对。理由很简单：**前端显示"已完成"不等于后端真的完成**。实测中 E-06 靠 `GET /api/runs/{id}` 确认 `state=COMPLETED`，E-04 靠 `approvals=0` 确认审批没有被伪造。

---

## 3. 实况结果

### 3.1 模型代理（F-01，真实调用，不可自动化）

```
#01 orchestrator   → 计划 7 阶段
#02 due_diligence  → 5 条主张，引用全部合法（0 条被拒）
#03 risk_security  → 4 条模型风险（规则 5 条之外），全部带有效 evidence_id
#04 strategy       → 可证伪假设 + 失效条件
#05 red_team       → 7 条反面论据 + 6 条发现
```

结果：`COMPLETED`，`model_calls=5`，`steps=10`。模型产出的质量可核验：

- 模型独立补出了 `multisig_signer_overlap`（5-of-9 多签中 4 名与团队相关，距控制门槛仅差 1 票）——这条规则层没有；
- 红队提出的反面论据包括"高 FDV 不能单独证明高估""集中度可能含托管地址"，属于真正的对立面而非复述。

产物固化为 `examples/bridge_transcript.json`，供 CI 回放。

### 3.2 浏览器端到端（E 层）

| 步骤 | 证据 |
|---|---|
| 打开控制台 | 8 导航项 + 安全徽标「无真实下单 · 无转账 · 无授权」 |
| 逐个点击 8 视图 | 主标题依次变化，全部挂载成功 |
| 新建研究 | 侧栏出现 `待人工审批` 条目 |
| 点「审批并继续」 | 弹出「审批操作者身份（**不可由 Agent 代填**）」→ dismiss 后后端 `approvals=0` |
| 对话提问 | 返回带 `[S1][S2]` 引用的摘录式回答；问不存在实体则 `refusal` |
| UI 建 bridge 运行 | 选引擎 → 创建 → 审批 → 回放执行 → `COMPLETED`（10 steps / 5 model_calls / 14 artifacts） |
| 页面自测 | `?selftest=1` → 9/9 steps ok |

**E-04 是设计性拦截，不是缺陷**：系统不允许 Agent 代填人工身份。这一点值得强调——如果为了让测试"全绿"而去 `dialog accept` 填一个假身份，那才是真正的失败。

---

## 4. 缺陷与修复

| ID | 严重度 | 问题 | 修复 | 复测 |
|---|---|---|---|---|
| D-01 | S3 | provider 白名单三处硬编码且不一致（CLI 3 / Web 2 / 前端 2），后端支持的通道用户点不到 | `model.PROVIDERS` 单一来源；`/api/bootstrap` 下发；前端按后端渲染并对无凭证项置灰注明 | 下拉出现 4 项，`deepseek` 显示"未配置凭证"且不可选 |
| D-02 | S2 | 桥超时后产物标 `degraded=True`，但审计事件表**零条** `model_degraded` | `AgentBase.complete` 成功路径也检查 `reply.degraded` 并写事件 | 事件从 0 → 4 条 |
| D-03 | S3 | 崩溃时错误输出无 `run_id`，无法直接恢复 | 错误信封附 `run_id` + 可直接执行的 `recover` 命令 | 复制该命令即恢复至 `COMPLETED` |
| D-04 | S3 | 健康夹具返回**空风险列表**，无法区分"未越界"与"未评估" | 已修：三态 `assessment_status` + 强制说明 + 新不变量 | 见 `docs/13` §3 |

D-02 值得单独说：**审计流与产物各说一套**，对一个以"可审计"为卖点的系统，这比功能缺失更严重。它是在测"降级路径"时才暴露的——如果只测 happy path，永远不会发现。

---

## 5. 可复现命令

```bash
cd /Users/baiyuguang/workspace/agentproject/cryptoguard
export PYTHONPATH="$PWD/src"

python3 -m unittest discover -s tests -q   # A 层 125 项
python3 scripts/e2e_cli.py                 # B/C/G 层 8 项
python3 scripts/e2e_api.py                 # D 层 10 项
python3 scripts/e2e_bridge.py              # F 层 3 项（离线回放，CI 可用）

# 浏览器层
python3 -m cryptoguard serve --port 8787 &
agent-browser open "http://127.0.0.1:8787/?selftest=1"

# 实况模型代理（需要人工/Agent 在环路，见 docs/11 §4.3）
CRYPTOGUARD_BRIDGE_TIMEOUT=900 python3 -m cryptoguard run \
  --model-provider bridge --model workbuddy --auto-approve --timeout-seconds 2400
```

---

## 6. 结论与下一步

**闭环成立**：五层测试真实执行、模型代理真实跑通、浏览器真实点击、缺陷真实修复并回归。

但有四条不能宣称：

1. **Mock/回放通过 ≠ 模型质量通过**。F-01 证明链路可用与结构合法，不证明结论正确。
2. **UI 点击成功 ≠ 业务正确**。只核对了状态一致性，未核对话义正确性。
3. **D-04 未修**：零风险与未评估仍不可区分。
4. **样本单一**：只在 AuroraDAO / Helios 两个虚构夹具上验证，真实数据下的失败模式未覆盖。

下一步按收益排序：

| 优先级 | 事项 | 状态 |
|---|---|---|
| 1 | 修 D-04：输出 `no_rule_breach` 而非空列表 | ✅ 已完成 |
| 2 | 把 `context.py` 接入 `chat.py` 并做 A/B 评估 | ✅ 已完成（含一次有界回读） |
| 3 | 前端与 app.js 其余硬编码项也改为后端下发 | ✅ 已完成 |
| 4 | 给 F 层加"模型输出质量"断言 | ✅ 已完成（F-05） |

全部修复的细节与证据见 `docs/13-remediation-report.md`；其中两个 P0（计划不生效、成本预算假精度）也一并修掉。
