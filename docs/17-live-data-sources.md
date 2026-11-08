# 实时只读数据源接入（v0.6，2026-11-08）

> 目标：把系统从"只有问答能用外部信息、研究工作流仍全是虚构夹具"推进到
> **研究工作流也能读取带来源、时间、口径和降级标注的真实公开数据**。
> 本文所有可达性与数值均来自本机实跑；被地区限制的源如实登记，不隐藏。

---

## 0. 结论先行

1. 已接入三类**免密钥**公开数据源：新闻 RSS（4 家）、链上统计（Blockchair 双链）、衍生品行情（OKX 永续 + CoinGecko 跨源校验），并新增录制回放模式使整条链路可离线复现。
2. **默认完全关闭**。注册表只在 `--enable-live-data` 显式传入时加入实时工具；没有任何环境变量能悄悄开启，也不存在"夹具自动变网络请求"的路径。
3. **必须说清的边界**：本次接入的是**市场上下文层**。研究标的 AUR / HLT 仍是虚构夹具，FDV、解锁、持币集中度、合约权限这些决定结论的数字**没有被真实数据替换**。报告头部已把"夹具数据口径时间"与"实时数据观测范围"分列，防止把 2026-01-15 的虚构值读成当前市场。
4. 实测负结果：Binance（现货 451 / 期货不可达）、Bybit（403 地区封锁）、blockchain.info、mempool.space、CryptoCompare News（401 需密钥）在本机不可用。系统不假装它们可用，也不把这些失败静默降级成 Mock。

---

## 1. 可达性实测（2026-11-08，本机代理环境）

| 类别 | 端点 | HTTP | 采用 |
|---|---|---|---|
| 新闻 | CoinDesk RSS | 200（需跟随 308） | ✅ |
| 新闻 | Cointelegraph RSS | 200 | ✅ |
| 新闻 | Decrypt RSS | 200 | ✅ |
| 新闻 | The Block RSS | 200 | ✅ |
| 新闻 | CryptoCompare News API | 401 需密钥 | ❌ 放弃 |
| 链上 | Blockchair `/bitcoin/stats` | 200 | ✅ |
| 链上 | Blockchair `/ethereum/stats` | 200 | ✅ |
| 链上 | blockchain.info `/q/getblockcount` | 000 不可达 | ❌ |
| 链上 | mempool.space `/api/v1/fees/recommended` | 000 不可达 | ❌ |
| 衍生品 | OKX `/api/v5/public/funding-rate` | 200 | ✅ |
| 衍生品 | OKX `/public/open-interest`、`/public/mark-price` | 200 | ✅ |
| 衍生品 | OKX `/market/ticker`（现货） | 200 | ✅ |
| 行情 | CoinGecko `/simple/price` | 200 | ✅ |
| 衍生品 | Binance Futures `fapi.binance.com` | 000 | ❌ |
| 衍生品 | Bybit `/v5/market/tickers` | 403 地区封锁 | ❌ |
| 现货 | Binance `api.binance.com` | 451 地区限制 | ❌ |
| 衍生品 | Deribit `get_index_price` | 000 | ❌ |

**合规说明**：以上为第三方公开端点，各有服务条款与限流规则。本项目仅用于本地只读研究、不转售数据、不保证可用性与准确性；使用前须由操作者确认对应条款。模块不读取、不存储、不记录任何 API 密钥。

---

## 2. 架构

```text
CLI --enable-live-data ──► Orchestrator._gateway
                              │
                              ├─ 7 个静态夹具工具（默认，不变）
                              ├─ web_search / web_fetch
                              │    付费搜索需 DEEPSEEK_API_KEY；否则离线 Mock
                              └─ live_news / live_onchain / live_derivatives
                                   仅当 live_sources 非空才注册
                                        │
                                        ▼
                              LiveFetcher（统一传输层）
                                · URL 硬编码白名单（无 SSRF 面）
                                · 令牌桶限流 3 QPS
                                · 8s 超时 + 1 次指数退避重试
                                · TTL 内存缓存（news 300s / chain 60s / deriv 30s）
                                · mode=live | replay
                                        │
                                        ▼
                              统一信封 → DataAgent._live_collection
                                        │
                          Evidence（untrusted live data） + quality.live_data
                                        │
                          reporting._live_section → 报告 §2
```

### 2.1 统一信封（所有适配器共用）

| 字段 | 含义 |
|---|---|
| `source` / `source_name` | 可追溯标识与人类可读来源 |
| `mode` | `live` / `replay` / `mock`，**回放绝不标成 live** |
| `observed_at` | 源端观测时间（OKX ticker `ts`、Blockchair `cache.since`、RSS `pubDate`） |
| `fetched_at` | 本地抓取时间；回放模式下等于录制时刻 |
| `freshness` | `ttl_seconds` / `age_seconds` / `stale` |
| `quality_flags` | `stale`、`cache_hit`、`partial_source_failure`、`injection_detected`、`cross_source_conflict`、`chain_level_not_asset_specific`、`derivatives_leverage_risk` 等 |
| `scope` / `units` | **数据口径**：这条数据能说明什么、不能说明什么、单位是什么 |
| `untrusted` / `disclaimer` | 不可信标记与第三方免责声明 |

设计要点：`observed_at` 不能用"下一次资金费率结算时间"（那是未来），也不能用"最新一条新闻发布时间"当作整份 feed 的抓取时间。这口径看似琐碎，但它决定 `stale` 判定是否诚实。

### 2.2 回放模式（`--live-replay`）

`scripts/record_live.py` 从真实端点录制 16 个响应到 `examples/live_replay.json`。回放时：
- `LiveFetcher.clock()` 返回**录制时刻**而非当前墙钟，因此旧快照会被正确标记 `stale`；
- 工具 `spec.mode=replay`、`network=False`，manifest 不会把录制运行显示成网络工具；
- `EVIDENCE_MODES` 增加 `replay` 作为独立模式（首次接入时评估门禁正确地拒绝了未声明模式，这是不变量发挥作用，不是绕过它）。

---

## 3. 三类数据源与口径

### 3.1 新闻（`live_news`）

4 家 RSS 聚合，按目标关键词做本地词频排序，取前 N 条。每条带 `feed` / `title` / `url` / `published_at` / `injection_detected`。

- **口径**：行业新闻标题与摘要，未经核实，**非研究标的专属**。中文研究目标与英文标题通常无词面匹配，此时显式标记 `query_no_match_general_industry_news`，返回按时间排序的通用行业新闻。
- **不得**作为项目基本面证据支撑尽调主张；只作事件线索。
- 部分源失败 → `partial_source_failure` + 逐源状态；全部失败 → `NoDataError`，不返回空成功。

### 3.2 链上（`live_onchain`）

Blockchair `/bitcoin/stats` 或 `/ethereum/stats`，提取区块高度、24h 交易数、mempool 规模/TPS、难度、建议手续费等。

- **口径**：**链级**统计，不是研究标的代币的持币集中度、合约权限或解锁数据。固定标记 `chain_level_not_asset_specific`。
- `observed_at` 取自 `context.cache.since`（源端快照生成时间），而非本地抓取时间。

### 3.3 衍生品（`live_derivatives`）

OKX 公共接口取资金费率、未平仓量（美元名义）、标记价、现货最新价；CoinGecko 取聚合美元价。

| 指标 | 口径 |
|---|---|
| `funding_rate` | 当前周期费率，**未年化**；工具不推算年化 |
| `open_interest_usd` | 源端给出的美元名义价值 |
| `basis_pct` | 标记价相对同所现货的基差 |
| `price_divergence_pct` | OKX 单所成交价 vs CoinGecko 多市场聚合价 |

**跨源冲突规则**：偏差绝对值超过声明阈值 `0.5%` 时，把两个取值、偏差、阈值与处置说明并列写入 `cross_source_conflicts`，**不取平均、不静默择一**，并同步写入 `quality.cross_source_conflicts`（此前该字段恒为空数组）。阈值是人为设定并写死在代码中，不是从数据里"调"出来的。

实测偏差约 `0.10% ~ 0.12%`，未触发冲突；测试中用 5% 偏差构造用例验证冲突分支确实生效。

---

## 4. 降级矩阵

| 情况 | 行为 |
|---|---|
| 未传 `--enable-live-data` | 实时工具根本不注册；报告 §2 明确写"未启用实时数据源" |
| 部分新闻源失败 | 其余源继续，`partial_source_failure` + 逐源状态 |
| 全部新闻源失败 | `NoDataError` → `evidence_gap` 事件 → `live_data.unavailable` |
| 链上/衍生品失败 | 同上，**不以 Mock 冒充实时** |
| 源端时间缺失 | `timestamp_unavailable` + 用抓取时间兜底并说明 |
| 数据超过 TTL | `stale`，报告"陈旧=是" |
| 回放快照 | `mode=replay`，报告标注"非实时"、信息缺口写明"不代表录制时刻之后的市场状态" |
| 无 DeepSeek 密钥 | 公开源照常可用；付费搜索保持离线 Mock，replay 模式下连付费搜索也不触发 |

---

## 5. 安全与对齐

1. **硬编码 URL 白名单**：调用方只能在枚举中选 `chain` / `inst_id`，工具 Schema 中没有 `url` / `base_url` 参数，消除 SSRF 面。测试对此有断言。
2. **外部文本一律不可信**：标题、摘要截断（200 / 400 字）、注入扫描、`<untrusted_data>` 包裹后才会进入模型上下文；命中注入的条目进入 `quarantined`。
3. **模型无权开启实时数据**：`ROLE_WHITELIST` 不含任何 `live_*` 工具，受限工具循环不能自主发起网络请求。
4. **真实交易仍不可达**：策略内核、`assert_no_real_asset_action` 与 `real_order=False` 不变；衍生品工具在 `risk_note` 中显著提示杠杆与强平风险。
5. **密钥零接触**：公开源不需要密钥；付费搜索密钥仍只从环境读取、不入库、不进日志。

---

## 6. 验证结果（本机实跑）

```
# 录制
PYTHONPATH=src python3 scripts/record_live.py        → 16/16 响应，examples/live_replay.json (172K)

# 离线回放端到端
PYTHONPATH=src python3 -m cryptoguard demo --enable-live-data --live-replay
    → COMPLETED, model_calls=5, evaluation.passed=true
    → modes=['mock','replay'], 17 条证据（其中 8 条 LIVE-*）
    → live_data.sources=3, unavailable=[], report 含「### 实时数据源」

# 真实网络端到端（无 DEEPSEEK_API_KEY）
PYTHONPATH=src python3 -m cryptoguard demo --enable-live-data
    → COMPLETED, modes=['live','mock'], all_mock=false
    → OKX 现货 75868.7 USD / 标记价 75827.2 / 未平仓 2,622,018,739 USD
      / 资金费率 1.8770e-05 / 跨源偏差 0.119692%（未触发 0.5% 阈值）
    → 报告头部：夹具时间 2026-01-15（虚构）与实时观测 2026-11-08 分列

# 回归
unittest discover -s tests -q  → Ran 251 tests, OK
scripts/check.py               → 14/14（含 live-replay-demo + 产物断言）
```

---

## 7. 运行指南

```bash
# 查看工具清单（始终离线，不触发网络）
PYTHONPATH=src python3 -m cryptoguard tools --enable-live-data

# 真实公开数据（无需任何密钥）
PYTHONPATH=src python3 -m cryptoguard demo --enable-live-data

# 只启用两类源
PYTHONPATH=src python3 -m cryptoguard demo --enable-live-data --live-sources news,derivatives

# 完全离线的录制回放（CI / 演示）
PYTHONPATH=src python3 -m cryptoguard demo --enable-live-data --live-replay

# 直接查询实时快照（不创建 Run、不写审计、不产生研究结论）
PYTHONPATH=src python3 -m cryptoguard live --limit 5
PYTHONPATH=src python3 -m cryptoguard live --live-replay --limit 5

# 刷新回放夹具
PYTHONPATH=src python3 scripts/record_live.py
```

`live` 是一等只读查询入口，输出三类源的统一信封、质量标记与衍生品指标；它与 `demo/run --enable-live-data` 的区别在输出中显式声明：后者才创建可审计的 Run。

控制台新建研究时勾选"实时数据"等效于启用全部三类公开源；API 可用 `live_sources` 字段收窄集合，未知名称会被 `build_live_tools` 拒绝。

---

## 8. 教学配套

### 8.1 关键设计决策与备选

| 决策 | 备选与放弃理由 |
|---|---|
| 结构化公开端点独立于 DeepSeek 搜索 | 搜索结果是散文且需密钥；结构化数据有单位/时间/失败模式，混在一起无法回答"观测到了什么、什么时间、什么口径" |
| 统一信封 + `mode` 三态 | 各源各写各的返回结构会导致报告无法统一追溯，也无法区分"实时"与"录制回放" |
| 显式开关 + 硬编码 URL 白名单 | "模型给 URL 就抓"看似灵活，实为 SSRF + 提示注入面 |
| 冲突并列不取平均 | 平均值会抹掉"两个源 disagree"这一最有价值的风险信号 |
| 回放快照带录制时刻 | 若用当前墙钟，几周前的录制会通过新鲜度检查，悄悄伪装成实时 |

### 8.2 常见工程陷阱

1. 用"下一次结算时间"当观测时间；用墙钟计算回放数据新鲜度。
2. 把源不可用静默回落成 Mock，却保留 `mode=live`——把故障变造成伪造观测。
3. 把链级统计写成"项目链上数据"，把 BTC 宏观资金费率写成"AUR 衍生品风险"。
4. 用中文目标词去匹配英文 RSS，无命中却假装返回了"相关新闻"。
5. 阈值从本次数据反推，使冲突检测永远不触发。
6. 报告只写一个"数据截止时间"，把虚构夹具时间与真实观测时间混为一谈。

### 8.3 应掌握的能力

数据源契约设计；时间语义与新鲜度；单位与口径声明；跨源冲突的显式表达；SSRF 与不可信输入隔离；限流/超时/重试/缓存/降级；录制回放与可复现验证；把"数据接入"与"结论可信"区分开。

### 8.4 动手练习

1. 把 `PRICE_DIVERGENCE_THRESHOLD_PCT` 改成 `0.05`，重跑真实模式，观察冲突表是否出现；再把 CoinGecko 价格改回，比较结论。思考为什么阈值必须由业务口径先定，而不是由结果倒推。
2. 在回放夹具里删掉一个新闻源，运行 `--live-replay`，检查 `live_data.unavailable` 与报告"来源可用性"是否一致；再删掉全部新闻源，确认不会返回"空成功"。
3. 给 `live_onchain` 增加 `ethereum` 调用并并入证据，观察 `scope` 是否仍正确标注"链级非标的"。

### 8.5 当前局限与下一阶段

- **最大局限**：实时数据只覆盖市场上下文层；标的基本面、代币经济学、持币集中度、合约权限、解锁计划仍来自虚构夹具。要研究真实资产，需引入资产标识解析、项目级数据源与许可确认，并让夹具层可被真实数据替换而不破坏评估不变量。
- 新闻无实体链接与情感/事件分类；链上无地址级数据；衍生品只有 BTC/ETH 两个宏观基准，无标的专属合约。
- 缓存为进程内 TTL，无跨 Run 持久缓存；无配额结算与源级熔断。
- 源可用性随地区与时段变化（本机 Binance/Bybit 即不可用）；未做多区域探测。
- 未做第三方条款的法律审查、未做数据快照归档与许可追踪。
- 下一阶段顺序建议：`标的级真实数据替换夹具 → 数据质量管线（缺失/异常/陈旧/多源冲突统一处理）→ 持久缓存与源级配额 → 事件驱动预警调度 → 真实模型 + 金标准的质量对照`。
