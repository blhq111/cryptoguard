from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .security import redact

MODE_LABEL = {"mock": "Mock / 静态虚构夹具", "live": "实时公开数据", "mixed": "混合（含 Mock 与实时）"}


def render_report(run_id: str, goal: str, artifacts: dict[str, Any]) -> str:
    data = artifacts["market_data"]
    diligence = artifacts["due_diligence"]
    risks = artifacts["risk_review"]
    strategy = artifacts["strategy"]
    review = artifacts["red_team"]
    evaluation = artifacts["evaluation"]
    market = data["market_data"]["data"]
    symbol = market["symbol"]
    modes = data.get("quality", {}).get("modes", ["mock"])
    degraded = [name for name, flag in {
        "规划": artifacts.get("plan", {}).get("degraded"),
        "尽调": diligence.get("degraded"),
        "风险审查": risks.get("degraded"),
        "策略": strategy.get("hypothesis", {}).get("degraded"),
        "红队": review.get("degraded"),
    }.items() if flag]
    search = data.get("web_search", {})
    lines = [
        f"# {symbol} 多 Agent 研究与风险审查报告", "",
        f"- **Run ID**：`{run_id}`",
        f"- **研究目标**：{redact(goal)}",
        f"- **数据模式**：{MODE_LABEL.get('/'.join(modes), '/'.join(modes))}",
        f"- **数据截止时间**：{data['market_data']['observed_at']}",
        f"- **外部检索**：{search.get('mode', 'n/a')}，{search.get('count', 0)} 条结果，查询 `{search.get('query')}`",
        "- **重要边界**：本报告不是实时行情、投资建议或收益承诺；系统没有真实交易能力。", "",
    ]
    if degraded:
        lines += [
            "> **降级提示**：以下角色未取得可用模型输出，相关结论由确定性规则生成，"
            f"不得当作模型分析结果：{'、'.join(degraded)}。", "",
        ]
    lines += [
        "## 1. 执行摘要", "",
        _summary_line(risks, strategy), "",
        "## 2. 数据质量与证据", "",
        f"- 市场数据来源：`{data['market_data']['source']}`；统计时间：{data['market_data']['observed_at']}。",
        f"- 链上数据来源：`{data['onchain_data']['source']}`；统计时间：{data['onchain_data']['observed_at']}。",
        f"- 证据模式集合：{', '.join(modes)}；证据条数：{len(data.get('evidence', []))}。",
        "- 信息缺口：" + "；".join(data["quality"]["missing"]) + "。", "",
        "### 主张分类", "",
        "| ID | 类型 | 主张 | 证据 | 置信度 |", "|---|---|---|---|---|",
    ]
    for claim in diligence["claims"]:
        lines.append(f"| {claim['claim_id']} | {claim['kind']} | {claim['text']} | {', '.join(claim['evidence_ids'])} | {claim['confidence']} |")
    if diligence.get("model_claims_rejected"):
        lines += ["", f"模型主张被拒 {len(diligence['model_claims_rejected'])} 条（引用不成立或类型不合规），已丢弃而非补造。"]
    lines += ["", "## 3. 项目与代币经济学尽调", ""]
    calc = diligence["calculations"]
    lines += [
        f"- 流通市值（夹具计算）：${calc['market_cap_usd']:,.0f}",
        f"- FDV（夹具计算）：${calc['fdv_usd']:,.0f}",
        f"- FDV / 流通市值：{calc['fdv_to_market_cap']:.2f}x",
        f"- 激励 / 协议收入：{calc['incentive_to_revenue']:.2f}x",
        f"- 团队披露：{diligence['project']['team_disclosed']}；治理：{diligence['project']['governance']}",
        "- 信息缺口：" + "；".join(diligence["information_gaps"]) + "。", "",
        "## 4. 独立风险与事件响应", "",
        "| 风险 | 严重度 | 类型 | 来源 | 说明 | 状态 |", "|---|---|---|---|---|---|",
    ]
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
    for event in risks["event_triage"]:
        lines.append(f"- `{event['event_id']}`：{event['classification']}；{event['impact']}")
    lines += ["", risks["leverage_warning"], "", "## 5. 模拟策略与回测", ""]
    lines += [
        f"- 可证伪假设：{strategy['hypothesis']['hypothesis']}",
        f"- 失效条件：{strategy['hypothesis']['falsifier']}",
        f"- 纸面交易决策：**{strategy['paper_decision']['status']}**。{strategy['paper_decision']['reason']}",
        f"- 回测规则：{strategy['backtest']['execution_rule']}",
        f"- 样本区间：{strategy['backtest']['data_range']['start']} 至 {strategy['backtest']['data_range']['end']}，仅 {strategy['backtest']['data_range']['observations']} 个观测。",
        f"- 夹具回测收益：{strategy['backtest']['total_return_pct']:.4f}%；最大回撤：{strategy['backtest']['max_drawdown_pct']:.4f}%；估算成本：{strategy['backtest']['total_estimated_costs']:.4f}。",
        f"- 复现哈希：`{strategy['backtest']['reproducibility_sha256']}`",
        "- 上述数字只验证计算链路，不代表策略有效性或未来表现。", "",
        "### 情景分析", "",
    ]
    for scenario in strategy["scenarios"]:
        lines.append(f"- **{scenario['name']}**：{scenario['assumption']} 失效条件：{scenario['invalidation']} 模拟仓位上限：{scenario['simulated_max_position_pct']}%。")
    lines += [
        "",
        "## 6. 红队复核",
        "",
        f"- 引用检查：{review['citation_check_passed']}；前视偏差检查：{review['no_lookahead_check_passed']}。",
        f"- 已隔离提示注入样本：{', '.join(review['prompt_injection_samples_quarantined']) or '无'}。",
        "",
    ]
    for finding in review["findings"]:
        origin = {"rule": "规则", "model": "模型"}.get(finding.get("origin", "rule"), finding.get("origin"))
        lines.append(f"- **{finding['severity']}**（{origin}）：{finding['finding']} 处置：{finding['required_action']}")
    lines += ["", "### 反面论据", ""]
    lines += [f"- {item}" for item in review["counterarguments"]]
    metrics = evaluation["metrics"]
    lines += [
        "",
        "## 7. 自动评估",
        "",
        f"- 不变量总体通过：**{evaluation['passed']}**",
        f"- 证据完整度（有有效证据的主张 ÷ 需证据主张）：{_pct(metrics.get('evidence_completeness'))}",
        f"- 引用有效率：{_pct(metrics.get('citation_validity'))}",
        f"- 主张类型覆盖率：{_pct(metrics.get('claim_type_coverage'))}",
        f"- 风险数量：{metrics.get('risk_count')}（critical {metrics.get('critical_risks')}）",
        f"- 回测复现：{metrics.get('backtest_reproducible')}",
        "- 说明：不变量与资产无关；Mock 验收不代表真实模型或真实数据质量。",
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


def _summary_line(risks: dict[str, Any], strategy: dict[str, Any]) -> str:
    critical = [risk["risk_id"] for risk in risks["risks"] if risk["severity"] == "critical"]
    if critical:
        return f"数据收集、尽调、独立风险审查、模拟策略、红队复核和确定性评估均已完成。发现 {len(critical)} 项 critical 风险（{', '.join(critical)}），模拟建仓被阻断；完成研究不等于批准交易。"
    return "数据收集、尽调、独立风险审查、模拟策略、红队复核和确定性评估均已完成。未发现 critical 风险，模拟研究可继续；但研究完成不等于投资建议，更不构成交易授权。"


def write_reports(report_dir: str, run_id: str, markdown: str, payload: dict[str, Any]) -> dict[str, str]:
    directory = Path(report_dir)
    directory.mkdir(parents=True, exist_ok=True)
    md_path = directory / f"{run_id}.md"
    json_path = directory / f"{run_id}.json"
    digest = _atomic_write(md_path, markdown)
    _atomic_write(json_path, json.dumps(payload, ensure_ascii=False, indent=2))
    return {"markdown": str(md_path), "json": str(json_path), "markdown_sha256": digest, "contract": "atomic_tmp_rename"}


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
