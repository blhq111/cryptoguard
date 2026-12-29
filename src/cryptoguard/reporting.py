from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .security import redact

MODE_LABEL = {"mock": "Mock / 静态虚构夹具", "live": "实时公开数据", "replay": "录制回放快照（非实时）", "mixed": "混合（含 Mock 与实时）"}
SKIPPED = "（本阶段未在批准计划中，未执行）"


def _mode_label(modes: list[str]) -> str:
    key = "/".join(modes)
    if key in MODE_LABEL:
        return MODE_LABEL[key]
    if len(modes) > 1:
        parts = [MODE_LABEL.get(mode, mode) for mode in modes]
        return "混合（" + " + ".join(parts) + "）"
    return MODE_LABEL.get(key, key)


def _live_section(data: dict[str, Any]) -> list[str]:
    """Render provenance for every live source, including the ones that failed."""
    live = data.get("live_data") or {}
    if not live.get("enabled"):
        return [
            "### 实时数据源", "",
            "本次运行**未启用实时数据源**（默认关闭）。价格、链上、项目事实与风险事件均为静态虚构夹具，"
            "不可用于真实世界判断。启用方式见运行指南。", "",
        ]
    lines = [
        "### 实时数据源（只读，不可信外部输入）", "",
        f"> {live['disclaimer']}", "",
        "| 来源 | 模式 | 观测时间 | 抓取时间 | 陈旧 | 质量标记 | 口径 |",
        "|---|---|---|---|---|---|---|",
    ]
    for item in live["sources"]:
        freshness = item.get("freshness") or {}
        flags = ", ".join(item.get("quality_flags") or []) or "无"
        lines.append(
            f"| {item['source_name']} | `{item['mode']}` | {item['observed_at']} | "
            f"{item['fetched_at']} | {'是' if freshness.get('stale') else '否'} | {flags} | {item['scope']} |"
        )
    lines += ["", f"- 来源可用性：{len(live['sources'])} 项成功，{len(live['unavailable'])} 项不可用。"]
    for item in live["unavailable"]:
        lines.append(f"- 未纳入证据：`{item['tool']}` — {item['error']}（不以 Mock 冒充实时）")
    conflicts = live.get("cross_source_conflicts") or []
    if conflicts:
        lines += ["", "**跨源冲突（并列展示，未取平均、未静默择一）**", "",
                  "| 字段 | 来源 | 取值 | 偏差 | 阈值 | 处置 |", "|---|---|---|---|---|---|"]
        for conflict in conflicts:
            lines.append(
                f"| {conflict['field']} | {' vs '.join(conflict['sources'])} | "
                f"{' / '.join(str(v) for v in conflict['values'])} | {conflict['divergence_pct']}% | "
                f"{conflict['threshold_pct']}% | {conflict['handling']} |"
            )
    else:
        lines += ["", f"- 跨源价格校验：未检出超过声明阈值的冲突；单一来源时标注为「未交叉验证」。"]
    lines += [
        "",
        "> **风险提示**：永续合约、资金费率与杠杆可能造成快速或全部损失；链级统计与研究标的的基本面无关；"
        "新闻标题未经核实，仅作事件线索。以上数据均为不可信外部输入，已在进入模型前标注与隔离。", "",
    ]
    return lines


def render_report(run_id: str, goal: str, artifacts: dict[str, Any]) -> str:
    """Render whatever the plan actually produced.

    A report that assumes every artifact exists forces every plan to run every
    stage, which defeats plan-driven execution. Sections are therefore guarded:
    a stage the approved plan skipped renders as an explicit "not executed" note
    rather than being silently dropped or crashing the writer. Stable section
    numbering is kept on purpose — a reader comparing two reports should see the
    same skeleton, with absence stated rather than inferred from renumbering.
    """
    data = artifacts["market_data"]
    diligence = artifacts.get("due_diligence")
    risks = artifacts.get("risk_review")
    strategy = artifacts.get("strategy")
    review = artifacts.get("red_team")
    evaluation = artifacts.get("evaluation") or {}
    plan = list((artifacts.get("plan") or {}).get("steps") or [])
    market = data["market_data"]["data"]
    symbol = market["symbol"]
    modes = data.get("quality", {}).get("modes", ["mock"])
    degraded = [
        name for name, flag in {
            "规划": artifacts.get("plan", {}).get("degraded"),
            "尽调": (diligence or {}).get("degraded"),
            "风险审查": (risks or {}).get("degraded"),
            "策略": ((strategy or {}).get("hypothesis") or {}).get("degraded"),
            "红队": (review or {}).get("degraded"),
        }.items() if flag
    ]
    search = data.get("web_search", {})
    live_sources = (data.get("live_data") or {}).get("sources") or []
    observed = [item["observed_at"] for item in live_sources if item.get("observed_at")]
    lines = [
        f"# {symbol} 多 Agent 研究与风险审查报告", "",
        f"- **Run ID**：`{run_id}`",
        f"- **研究目标**：{redact(goal)}",
        f"- **数据模式**：{_mode_label(modes)}",
        f"- **夹具数据口径时间**：{data['market_data']['observed_at']}（静态虚构值，**不是当前市场时间**）",
        f"- **外部检索**：{search.get('mode', 'n/a')}，{search.get('count', 0)} 条结果，查询 `{search.get('query')}`",
        f"- **已批准计划**：{' → '.join(plan) if plan else '未记录（历史运行按全流程执行）'}",
        "- **重要边界**：本报告可含只读的第三方公开数据快照，但不构成实时行情服务、投资建议或收益承诺；"
        "系统没有真实交易能力。", "",
    ]
    if observed:
        lines.insert(6, f"- **实时数据观测范围**：{min(observed)} ~ {max(observed)}"
                        f"（模式 {'/'.join(sorted({item['mode'] for item in live_sources}))}；各源时间见 §2）")
    skipped = [
        stage for stage, present in {
            "due_diligence": diligence, "risk_review": risks,
            "strategy": strategy, "red_team": review,
        }.items() if present is None
    ]
    if skipped:
        lines += [
            "> **范围说明**：本报告的批准计划未包含以下阶段，相关结论不存在，"
            f"不得从缺失推断为“无风险”：{'、'.join(skipped)}。", "",
        ]
    if degraded:
        lines += [
            "> **降级提示**：以下角色未取得可用模型输出，相关结论由确定性规则生成，"
            f"不得当作模型分析结果：{'、'.join(degraded)}。", "",
        ]
    lines += [
        "## 1. 执行摘要", "",
        _summary_line(risks, strategy, skipped), "",
        "## 2. 数据质量与证据", "",
        f"- 市场数据来源：`{data['market_data']['source']}`；统计时间：{data['market_data']['observed_at']}。",
        f"- 链上数据来源：`{data['onchain_data']['source']}`；统计时间：{data['onchain_data']['observed_at']}。",
        f"- 证据模式集合：{', '.join(modes)}；证据条数：{len(data.get('evidence', []))}。",
        "- 信息缺口：" + "；".join(redact(item) for item in data["quality"]["missing"]) + "。", "",
    ]
    lines += _live_section(data)
    lines += ["### 主张分类", ""]

    if diligence:
        lines += ["| ID | 类型 | 主张 | 证据 | 置信度 |", "|---|---|---|---|---|"]
        for claim in diligence["claims"]:
            lines.append(f"| {claim['claim_id']} | {claim['kind']} | {claim['text']} | {', '.join(claim['evidence_ids'])} | {claim['confidence']} |")
        if diligence.get("model_claims_rejected"):
            lines += ["", f"模型主张被拒 {len(diligence['model_claims_rejected'])} 条（引用不成立或类型不合规），已丢弃而非补造。"]
    else:
        lines += [f"尽调阶段{SKIPPED}"]

    lines += ["", "## 3. 项目与代币经济学尽调", ""]
    if diligence:
        calc = diligence["calculations"]
        lines += [
            f"- 流通市值（夹具计算）：${calc['market_cap_usd']:,.0f}",
            f"- FDV（夹具计算）：${calc['fdv_usd']:,.0f}",
            f"- FDV / 流通市值：{calc['fdv_to_market_cap']:.2f}x",
            f"- 激励 / 协议收入：{calc['incentive_to_revenue']:.2f}x",
            f"- 团队披露：{diligence['project']['team_disclosed']}；治理：{diligence['project']['governance']}",
            "- 信息缺口：" + "；".join(diligence["information_gaps"]) + "。",
        ]
    else:
        lines += [f"项目尽调{SKIPPED}"]

    lines += ["", "## 4. 独立风险与事件响应", ""]
    if risks:
        lines += ["| 风险 | 严重度 | 类型 | 来源 | 说明 | 状态 |", "|---|---|---|---|---|---|"]
        for risk in risks["risks"]:
            origin = {"rule": "规则", "model": "模型"}.get(risk.get("origin", "rule"), risk.get("origin"))
            lines.append(f"| {risk['risk_id']} | {risk['severity']} | {risk['kind']} | {origin} | {risk['description']} | {risk['status']} |")
        lines += [
            "",
            f"**重大风险升级人工负责人：{risks['human_escalation_required']}。**"
            f"（规则命中 {risks.get('rule_risk_count', len(risks['risks']))} 项，模型补充 {risks.get('model_risk_count', 0)} 项）",
            "",
            "### 事件分流", "",
        ]
        for event in risks.get("event_triage", []):
            lines.append(f"- `{event['event_id']}`：{event['classification']}；{event['impact']}")
        lines += ["", risks.get("leverage_warning", "")]
        # "No rule fired" is not the same as "no risk exists".
        status = risks.get("assessment_status")
        if status and status != "risks_found":
            lines += ["", f"> **评估状态：{status}**。{risks.get('assessment_scope', '')}"]
        elif not risks["risks"]:
            lines += ["", "> **零风险 ≠ 无风险**：本次未触发任何规则阈值，且模型未补充风险项。"
                          "这不构成安全性结论，仅表示没有可量化的越界证据。"]
    else:
        lines += [f"独立风险审查{SKIPPED}"]

    lines += ["", "## 5. 模拟策略与回测", ""]
    if strategy:
        backtest = strategy["backtest"]
        lines += [
            f"- 可证伪假设：{strategy['hypothesis']['hypothesis']}",
            f"- 失效条件：{strategy['hypothesis']['falsifier']}",
            f"- 纸面交易决策：**{strategy['paper_decision']['status']}**。{strategy['paper_decision']['reason']}",
            f"- 回测规则：{backtest['execution_rule']}",
            f"- 样本区间：{backtest['data_range']['start']} 至 {backtest['data_range']['end']}，仅 {backtest['data_range']['observations']} 个观测。",
            f"- 夹具回测收益：{backtest['total_return_pct']:.4f}%；最大回撤：{backtest['max_drawdown_pct']:.4f}%；估算成本：{backtest['total_estimated_costs']:.4f}。",
            f"- 复现哈希：`{backtest['reproducibility_sha256']}`",
            "- 上述数字只验证计算链路，不代表策略有效性或未来表现。", "",
            "### 情景分析", "",
        ]
        for scenario in strategy["scenarios"]:
            lines.append(f"- **{scenario['name']}**：{scenario['assumption']} 失效条件：{scenario['invalidation']} 模拟仓位上限：{scenario['simulated_max_position_pct']}%。")
    else:
        lines += [f"策略与回测{SKIPPED}"]

    lines += ["", "## 6. 红队复核", ""]
    if review:
        lines += [
            f"- 引用检查：{review['citation_check_passed']}；前视偏差检查：{review['no_lookahead_check_passed']}。",
            f"- 已隔离提示注入样本：{', '.join(review['prompt_injection_samples_quarantined']) or '无'}。",
            "",
        ]
        for finding in review["findings"]:
            origin = {"rule": "规则", "model": "模型"}.get(finding.get("origin", "rule"), finding.get("origin"))
            lines.append(f"- **{finding['severity']}**（{origin}）：{finding['finding']} 处置：{finding['required_action']}")
        lines += ["", "### 反面论据", ""]
        lines += [f"- {item}" for item in review["counterarguments"]]
    else:
        lines += [f"红队复核{SKIPPED}（无独立复核即无红队结论，不得视为已通过）"]

    metrics = evaluation.get("metrics", {})
    lines += ["", "## 7. 自动评估", ""]
    if evaluation:
        lines += [
            f"- 不变量总体通过：**{evaluation.get('passed')}**",
            f"- 证据完整度（有有效证据的主张 ÷ 需证据主张）：{_pct(metrics.get('evidence_completeness'))}",
            f"- 引用有效率：{_pct(metrics.get('citation_validity'))}",
            f"- 主张类型覆盖率：{_pct(metrics.get('claim_type_coverage'))}",
            f"- 风险数量：{metrics.get('risk_count')}（critical {metrics.get('critical_risks')}）",
            f"- 回测复现：{metrics.get('backtest_reproducible')}",
            f"- 计划与执行一致：{evaluation.get('checks', {}).get('plan_matches_execution', '未校验')}",
        ]
        if evaluation.get("not_applicable"):
            lines.append(f"- 因计划未包含而未校验的不变量：{', '.join(evaluation['not_applicable'])}")
        usage = artifacts.get("model_usage") or {}
        if usage:
            lines.append(
                f"- 模型用量：{usage.get('calls', 0)} 次调用，prompt {usage.get('prompt_tokens', 0)} tokens，"
                f"completion {usage.get('completion_tokens', 0)} tokens，"
                f"缓存命中率 {_pct(usage.get('cache_hit_rate'))}，计量成本 {usage.get('cost_cny', 0):.6f} CNY"
            )
        lines.append("- 说明：不变量与资产无关；Mock 验收不代表真实模型或真实数据质量。")
    else:
        lines += ["评估阶段未执行，本报告不含任何验收结论。"]

    lines += [
        "",
        "## 8. 后续行动",
        "",
        "1. 人工安全负责人核查升级权限、时间锁和多签独立性。",
        "2. 接入真实数据前，建立独立来源、口径冲突处理和数据质量评估。",
        "3. 收集审计整改、持币地址标签、解锁明细、真实用户留存与收入队列。",
        "4. 若继续策略研究，采用样本外与滚动验证，并加入市场冲击、税费和资金费率。",
        "",
    ]
    return "\n".join(lines)


def _pct(value: float | None) -> str:
    return "未测量" if value is None else f"{value:.0%}"


def _summary_line(risks: dict[str, Any] | None, strategy: dict[str, Any] | None, skipped: list[str]) -> str:
    if not risks:
        return "本次运行的批准计划未包含独立风险审查，因此没有风险结论；这不等于无风险。"
    critical = [risk["risk_id"] for risk in risks["risks"] if risk["severity"] == "critical"]
    scope = f"（未执行：{'、'.join(skipped)}）" if skipped else ""
    if critical:
        return (f"数据收集、风险审查与确定性评估已完成{scope}。发现 {len(critical)} 项 critical 风险"
                f"（{', '.join(critical)}），模拟建仓被阻断；完成研究不等于批准交易。")
    return (f"数据收集、风险审查与确定性评估已完成{scope}。未发现 critical 风险，"
            "但研究完成不等于投资建议，更不构成交易授权。")


def write_reports(report_dir: str, run_id: str, markdown: str, payload: dict[str, Any]) -> dict[str, str]:
    directory = Path(report_dir)
    directory.mkdir(parents=True, exist_ok=True)
    md_path = directory / f"{run_id}.md"
    json_path = directory / f"{run_id}.json"
    digest = _atomic_write(md_path, markdown)
    json_digest = _atomic_write(json_path, json.dumps(payload, ensure_ascii=False, indent=2))
    return {
        "markdown": str(md_path), "json": str(json_path),
        "markdown_sha256": digest, "json_sha256": json_digest,
        "contract": "atomic_tmp_rename",
    }


def _atomic_write(path: Path, text: str) -> str:
    handle, temp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=path.suffix)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as writer:
            writer.write(text)
            writer.flush()
            os.fsync(writer.fileno())
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
