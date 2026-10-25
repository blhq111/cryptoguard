from __future__ import annotations

from dataclasses import asdict
from typing import Any

from ..errors import BudgetExceeded
from ..model import ModelProvider, ModelReply, actual_cost
from ..models import Claim, Evidence
from ..security import untrusted_text
from ..tools.base import ToolGateway

CLAIM_KINDS = {"fact", "inference", "hypothesis", "opinion"}
CONFIDENCES = {"low", "medium", "high"}
SEVERITIES = {"low", "medium", "high", "critical"}

CLAIM_SCHEMA = (
    '{"summary": str, "claims": [{"claim_id": str, "kind": "fact|inference|hypothesis|opinion", '
    '"text": str, "evidence_ids": [str], "confidence": "low|medium|high", "information_gaps": [str]}]}'
)
RISK_SCHEMA = (
    '{"narrative": str, "risks": [{"risk_id": str, "severity": "low|medium|high|critical", '
    '"kind": "fact|inference|hypothesis|opinion", "description": str, "evidence_ids": [str], '
    '"mitigation_options": [str]}]}'
)
REDTEAM_SCHEMA = '{"counterarguments": [str], "findings": [{"severity": "low|medium|high", "finding": str, "required_action": str}]}'


class AgentBase:
    name = "base"

    def __init__(self, gateway: ToolGateway, model: ModelProvider, repository: Any, config: Any = None):
        self.gateway = gateway
        self.model = model
        self.repository = repository
        self.config = config

    # ------------------------------------------------------------------ tools
    def tool(self, run_id: str, name: str, params: dict[str, Any]) -> Any:
        result = self.gateway.invoke_with_retry(run_id, self.name, name, params)
        if not result.ok:
            raise RuntimeError(f"{name}: {result.error_code}: {result.error_message}")
        return result.data

    def try_tool(self, run_id: str, name: str, params: dict[str, Any]) -> tuple[bool, Any, str | None]:
        """Optional evidence source. Failure is recorded as an explicit gap, never faked."""
        if name not in self.gateway.tools:
            return False, None, f"{name} is not registered"
        result = self.gateway.invoke_with_retry(run_id, self.name, name, params)
        if not result.ok:
            self.repository.event(run_id, run_id, "evidence_gap", self.name, {"tool": name, "error_code": result.error_code, "error": result.error_message})
            return False, None, f"{name}: {result.error_code}"
        return True, result.data, None

    # ----------------------------------------------------------------- models
    def _check_budget(self, run_id: str) -> None:
        run = self.repository.get_run(run_id)
        budget = run["config"]["budget"]
        if run["model_calls"] + 1 > budget["max_model_calls"]:
            raise BudgetExceeded(f"Model call budget exceeded（模型调用预算已用尽）: {budget['max_model_calls']}")
        if run["cost_cny"] + getattr(self.model, "estimated_cost_cny", 0.0) > budget["max_cost_cny"]:
            raise BudgetExceeded(f"Estimated model cost budget exceeded（成本预算已用尽）: {budget['max_cost_cny']} CNY")
        used_tokens = run.get("prompt_tokens", 0) + run.get("completion_tokens", 0)
        if used_tokens >= budget.get("max_total_tokens", 400_000):
            raise BudgetExceeded(f"Token budget exceeded（token 预算已用尽）: {budget.get('max_total_tokens')}")

    def complete(self, run_id: str, instruction: str, payload: dict[str, Any], schema_hint: str | None = None) -> tuple[dict[str, Any], ModelReply]:
        """Ask the model, but never let a provider failure crash a research run.

        Degradation is explicit: the caller receives ``reply.degraded`` and must
        fall back to deterministic logic while labelling the output.
        """
        self._check_budget(run_id)
        try:
            reply = self.model.complete_json(self.name, instruction, payload, schema_hint)
        except BudgetExceeded:
            raise
        except Exception as exc:  # provider/validation failure -> explicit degradation
            self.repository.event(run_id, run_id, "model_degraded", self.name, {"error_type": type(exc).__name__, "error": str(exc)[:400]})
            reply = ModelReply(data={}, provider=getattr(self.model, "name", "unknown"), model=getattr(self.model, "model_name", ""), degraded=True, note=str(exc)[:400])
            # A failed call may still be billed upstream, so keep the conservative estimate.
            self.repository.record_model(
                run_id, run_id, self.name, reply.provider, actual_cost(reply, self.model),
                0, 0, reply.model, True,
            )
            return {}, reply
        self.repository.record_model(
            run_id, run_id, self.name, reply.provider, actual_cost(reply, self.model),
            reply.prompt_tokens, reply.completion_tokens, reply.model, reply.degraded, reply.latency_ms,
        )
        return reply.data, reply


class DataAgent(AgentBase):
    name = "data"

    def run(self, run_id: str, symbol: str, goal: str = "") -> dict[str, Any]:
        raw = {
            "market_data": self.tool(run_id, "market_data", {"symbol": symbol}),
            "onchain_data": self.tool(run_id, "onchain_data", {"symbol": symbol}),
            "project_facts": self.tool(run_id, "project_facts", {"symbol": symbol}),
            "tokenomics": self.tool(run_id, "tokenomics", {"symbol": symbol}),
            "risk_events": self.tool(run_id, "risk_events", {"symbol": symbol}),
        }
        documents = self.tool(run_id, "knowledge_search", {"query": "protocol governance fees security token adoption", "limit": 5})
        project = raw["project_facts"]["data"]
        gaps: list[str] = []
        evidence: list[dict[str, Any]] = []
        for key, item in raw.items():
            evidence.append(asdict(Evidence(f"E-{key.upper()}", item["source"], item["observed_at"], item["data"], item["mode"], "static fictional fixture")))
        for doc in documents["data"]:
            evidence.append(
                asdict(
                    Evidence(
                        doc["id"], doc["source"], doc["observed_at"],
                        {"title": doc["title"], "text": doc["text"], "injection_detected": doc["injection_detected"]},
                        "mock", "untrusted document",
                    )
                )
            )

        search_ok, search, gap = self.try_tool(
            run_id,
            "web_search",
            {
                "query": f"{project['name']} {symbol} 代币经济学 解锁 审计 风险".strip(),
                "count": 6,
                "ori_question": (goal or f"Assess {project['name']}")[:128],
            },
        )
        if gap:
            gaps.append(f"外部检索不可用（{gap}）；结论仅依赖本地夹具")
        web_results: list[dict[str, Any]] = []
        if search_ok:
            web_results = search["data"]
            for item in web_results:
                evidence.append(
                    asdict(
                        Evidence(
                            item["evidence_id"], item["url"], item.get("published_at") or search["observed_at"],
                            {
                                "title": item["title"],
                                "snippet": item["snippet"],
                                "summary": item["summary"],
                                "injection_detected": item["injection_detected"],
                                "authority": item.get("authority"),
                            },
                            search["mode"], "untrusted web search result",
                        )
                    )
                )
            if search["mode"] == "mock":
                gaps.append("检索运行在 Mock 模式；外部结果来自本地夹具文档，而非实时网页")
            stale = [item["evidence_id"] for item in web_results if (item.get("age_days") or 0) > (search.get("stale_after_days") or 180)]
            if stale:
                gaps.append(f"外部结果超过 {search.get('stale_after_days')} 天视为过期：{', '.join(stale)}")

        quarantined = sorted({item["evidence_id"] for item in evidence if _injection_flag(item.get("content"))})
        modes = sorted({item["mode"] for item in evidence})
        return {
            "symbol": symbol,
            **raw,
            "documents": documents,
            "web_search": {"mode": search["mode"] if search_ok else "unavailable", "count": len(web_results), "query": search.get("query") if search_ok else None, "results": web_results, "source": search.get("source") if search_ok else None},
            "evidence": evidence,
            "quarantined": quarantined,
            "quality": {
                "modes": modes,
                "all_mock": modes == ["mock"],
                "cross_source_conflicts": [],
                "missing": gaps + ["独立的实时市场数据源", "经核验的链上节点快照", "完整审计报告与整改状态"],
                "handling": "No interpolation or fabrication. Missing or unavailable evidence is recorded as a gap.",
            },
        }


class DueDiligenceAgent(AgentBase):
    name = "due_diligence"

    def run(self, run_id: str, data: dict[str, Any], symbol: str) -> dict[str, Any]:
        project = data["project_facts"]["data"]
        market = data["market_data"]["data"]
        onchain = data["onchain_data"]["data"]
        token = data["tokenomics"]["data"]
        evidence_ids = {item["evidence_id"] for item in data["evidence"]}

        # Deterministic floor: these numbers and claims never depend on the model.
        fdv = market["price_usd"] * market["max_supply"]
        market_cap = market["price_usd"] * market["circulating_supply"]
        incentive_ratio = token["annual_incentives_usd"] / token["annual_protocol_revenue_usd"]
        baseline = [
            Claim("C-PRODUCT", "fact", f"{project['name']} 产品状态：{project['product_status']}。", ["E-PROJECT_FACTS"] + (["DOC-WHITEPAPER"] if "DOC-WHITEPAPER" in evidence_ids else []), "medium", ["真实用户留存与生产环境部署未经独立验证"]),
            Claim("C-VALUATION", "inference", f"夹具 FDV 为 ${fdv:,.0f}，是流通市值的 {fdv / market_cap:.2f}x；稀释压力需要复核。", ["E-MARKET_DATA"], "high", ["完全稀释估值不是未来价格预测"]),
            Claim("C-VALUE", "fact", token["value_capture"], ["E-TOKENOMICS"], "medium", ["未来治理可能改变费用捕获方式；尚无提案可核验"]),
            Claim("C-ADOPTION", "hypothesis", "若激励退坡后使用量仍能维持，协议收入可能具备可持续性。", ["E-TOKENOMICS"], "low", ["缺少用户队列留存、有机费用占比与用户级数据"]),
            Claim("C-INCENTIVES", "inference", f"夹具中年度激励为年度协议收入的 {incentive_ratio:.2f}x，说明存在激励依赖，而非已验证的有机经济模型。", ["E-TOKENOMICS"], "high", ["会计口径与一次性项目不可得"]),
        ]

        untrusted_sources = [
            {"evidence_id": item["evidence_id"], "source": item["source"], "untrusted": True, "text": untrusted_text(str((item.get("content") or {}).get("summary") or (item.get("content") or {}).get("text") or "")[:4000])}
            for item in data["evidence"]
            if item.get("scope", "").startswith("untrusted")
        ]
        payload = {
            "symbol": symbol,
            "project": project,
            "market": market,
            "tokenomics": token,
            "evidence_ids": sorted(evidence_ids),
            "untrusted_sources": untrusted_sources,
        }
        result, reply = self.complete(
            run_id,
            "产出项目尽调主张。每条 claim 必须引用给定 evidence_ids 中真实存在的 ID；缺失信息写入 information_gaps；不得编造团队、审计、解锁或收入事实。",
            payload,
            CLAIM_SCHEMA,
        )
        accepted, rejected = _validate_claims(result.get("claims"), evidence_ids, prefix="C-M")
        claims = [asdict(claim) for claim in baseline] + [asdict(claim) for claim in accepted]
        return {
            "model_view": {"summary": result.get("summary", ""), "confidence": result.get("confidence", "n/a"), "provider": reply.provider, "model": reply.model, "degraded": reply.degraded},
            "project": project,
            "calculations": {"market_cap_usd": market_cap, "fdv_usd": fdv, "fdv_to_market_cap": fdv / market_cap, "incentive_to_revenue": incentive_ratio},
            "claims": claims,
            "model_claims_rejected": rejected,
            "active_addresses_30d": onchain["active_addresses_30d"],
            "information_gaps": ["团队身份与资金来源核验", "审计整改证据", "真实成交量 / 对敲交易分析", "完整解锁时间表", "跨来源实时核验"],
            "degraded": reply.degraded,
        }


class RiskSecurityAgent(AgentBase):
    name = "risk_security"

    def run(self, run_id: str, data: dict[str, Any]) -> dict[str, Any]:
        market = data["market_data"]["data"]
        chain = data["onchain_data"]["data"]
        token = data["tokenomics"]["data"]
        project = data["project_facts"]["data"]
        evidence_ids = {item["evidence_id"] for item in data["evidence"]}

        # Deterministic rule floor. Evidence-driven, not opinion-driven: each rule
        # maps a measurable threshold to a severity and a required human action.
        risks = []
        if chain["top10_holder_pct"] >= 50:
            risks.append(self._risk("holder_concentration", "high", "fact", f"夹具显示前 10 大持有人控制 {chain['top10_holder_pct']}% 的供应量。", "E-ONCHAIN_DATA", "在任何模拟建仓前核查受益所有权与流动性深度。"))
        if chain["admin_key_can_upgrade"]:
            risks.append(self._risk("privileged_upgrade", "critical", "fact", f"存在合约升级权限；治理结构为 {project['governance']}。", "E-ONCHAIN_DATA", "升级给人工安全负责人：要求时间锁、签名人独立性与审计证据。"))
        if token["annual_incentives_usd"] > token["annual_protocol_revenue_usd"]:
            risks.append(self._risk("incentive_dependency", "high", "inference", "激励支出高于协议收入；有机采用尚未得到证明。", "E-TOKENOMICS", "对激励退坡后的收入做压力测试。"))
        if token["next_unlock_pct_circulating"] >= 10:
            risks.append(self._risk("unlock_pressure", "high", "fact", f"计划解锁量相当于流通量的 {token['next_unlock_pct_circulating']}%，时间 {token['next_unlock_at']}。", "E-TOKENOMICS", "监控经核验的解锁数据与流动性；不要假设价格方向。"))
        if market["volume_24h_usd"] > market["liquidity_usd"]:
            risks.append(self._risk("volume_quality", "medium", "inference", "报告成交量高于挂单流动性；这本身不能证明对敲交易。", "E-MARKET_DATA", "需要交易所级订单簿、独立交易者数量与对敲分析。"))

        result, reply = self.complete(
            run_id,
            "基于给定证据补充风险项。只允许输出证据支持的 risk；严重度只能取 low/medium/high/critical；不得重复已有 risk_id；不得作出真实资产处置建议。",
            {
                "project": project,
                "market": market,
                "onchain": chain,
                "tokenomics": token,
                "existing_risks": [risk["risk_id"] for risk in risks],
                "evidence_ids": sorted(evidence_ids),
            },
            RISK_SCHEMA,
        )
        model_risks, rejected = self._validate_model_risks(result.get("risks"), risks, evidence_ids)
        all_risks = risks + model_risks
        critical = any(risk["severity"] == "critical" for risk in all_risks)
        return {
            "independent": True,
            "risks": all_risks,
            "rule_risk_count": len(risks),
            "model_risk_count": len(model_risks),
            "model_risks_rejected": rejected,
            "narrative": result.get("narrative", ""),
            "human_escalation_required": critical,
            "real_asset_action": "forbidden",
            "event_triage": [
                {
                    "event_id": event["id"], "status": event["status"],
                    "classification": "已确认（夹具）" if event["status"] == "scheduled_fixture" else "未验证",
                    "impact": "需人工复核；不执行任何自主资产操作。",
                }
                for event in data["risk_events"]["data"]
            ],
            "leverage_warning": "杠杆、衍生品、跨链桥、低流动性代币与高收益 DeFi 可能造成快速或全部损失。本夹具不评估清算安全性。",
            "degraded": reply.degraded,
        }

    @staticmethod
    def _risk(risk_id: str, severity: str, kind: str, description: str, evidence_id: str, mitigation: str) -> dict[str, Any]:
        return {"risk_id": risk_id, "severity": severity, "kind": kind, "description": description, "evidence_ids": [evidence_id], "mitigation_options": [mitigation], "status": "open", "origin": "rule"}

    @staticmethod
    def _validate_model_risks(candidates: Any, existing: list[dict[str, Any]], evidence_ids: set[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        accepted: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        used = {risk["risk_id"] for risk in existing}
        if not isinstance(candidates, list):
            return accepted, rejected
        for item in candidates[:6]:
            if not isinstance(item, dict):
                rejected.append({"reason": "not_an_object", "item": str(item)[:120]})
                continue
            risk_id = str(item.get("risk_id", "")).strip()
            severity = item.get("severity")
            kind = item.get("kind")
            cited = [str(eid) for eid in (item.get("evidence_ids") or [])]
            problems = []
            if not risk_id or not risk_id.replace("_", "").replace("-", "").isalnum():
                problems.append("invalid_risk_id")
            if risk_id in used:
                problems.append("duplicate_risk_id")
            if severity not in SEVERITIES:
                problems.append("invalid_severity")
            if kind not in CLAIM_KINDS:
                problems.append("invalid_kind")
            if not cited or any(eid not in evidence_ids for eid in cited):
                problems.append("unsupported_citation")
            if not str(item.get("description", "")).strip():
                problems.append("empty_description")
            if problems:
                rejected.append({"risk_id": risk_id, "problems": problems})
                continue
            used.add(risk_id)
            accepted.append(
                {
                    "risk_id": risk_id,
                    "severity": severity,
                    "kind": kind,
                    "description": str(item["description"])[:600],
                    "evidence_ids": cited,
                    "mitigation_options": [str(m)[:400] for m in (item.get("mitigation_options") or ["Requires human review before any simulated position."])][:3],
                    "status": "open",
                    "origin": "model",
                }
            )
        return accepted, rejected


class StrategyAgent(AgentBase):
    name = "strategy"

    def run(self, run_id: str, symbol: str, data: dict[str, Any], risks: dict[str, Any]) -> dict[str, Any]:
        view, reply = self.complete(
            run_id,
            "把研究结论转化为可证伪假设：必须给出 falsifier 与失效条件，不得承诺收益、不得给出真实下单指令。",
            {"symbol": symbol, "risk_ids": [risk["risk_id"] for risk in risks["risks"]], "critical": risks["human_escalation_required"]},
            '{"hypothesis": str, "falsifier": str, "confidence": "low|medium|high"}',
        )
        backtest = self.tool(run_id, "backtest", {"window": 3, "initial_cash": 10000, "fee_bps": 10, "slippage_bps": 20})
        blocked = bool(risks["human_escalation_required"])
        hypothesis = {
            "hypothesis": view.get("hypothesis") or f"若 {symbol} 的采用度在激励退坡后仍能增长，价值捕获可能改善。",
            "falsifier": view.get("falsifier") or "激励下降后协议收入未持续改善，或流动性跌破设定阈值。",
            "confidence": view.get("confidence") if view.get("confidence") in CONFIDENCES else "low",
            "degraded": reply.degraded,
        }
        return {
            "hypothesis": hypothesis,
            "scenarios": [
                {"name": "optimistic", "assumption": "有机收入延续，治理控制改善。", "invalidation": "激励退坡后收入恶化，或管理员权限仍为 critical。", "simulated_max_position_pct": 0 if blocked else 2},
                {"name": "base", "assumption": "采用度与流动性维持在夹具水平附近。", "invalidation": "经核验的观测显示 TVL 或流动性显著下降。", "simulated_max_position_pct": 0 if blocked else 1},
                {"name": "pessimistic", "assumption": "解锁与持币集中放大流动性收缩。", "invalidation": "集中度与流动性风险在有核验证据后解除。", "simulated_max_position_pct": 0},
            ],
            "paper_decision": {
                "status": "BLOCKED_PENDING_HUMAN_RISK_REVIEW" if blocked else "ELIGIBLE_FOR_LIMITED_SIMULATION",
                "real_order": False,
                "reason": "存在 critical 风险，需人工安全复核；研究完成不等于交易批准。" if blocked else "无 critical 风险阻断模拟，但系统仍不存在真实下单路径。",
            },
            "backtest": backtest,
            "risk_budget": {"max_single_asset_pct": 2, "max_drawdown_review_pct": 5, "liquidity_participation_pct": 1, "note": "仅为示意性限额；critical 风险会阻断连模拟仓位生成。"},
            "disclaimer": "历史夹具模拟不是预测、建议或收益承诺。",
        }


class RedTeamAgent(AgentBase):
    name = "red_team"

    def run(self, run_id: str, data: dict[str, Any], diligence: dict[str, Any], strategy: dict[str, Any], risks: dict[str, Any] | None = None) -> dict[str, Any]:
        evidence_ids = {item["evidence_id"] for item in data["evidence"]}
        missing_citations = []
        for claim in diligence["claims"]:
            missing = set(claim["evidence_ids"]) - evidence_ids
            if missing:
                missing_citations.append({"claim_id": claim["claim_id"], "missing": sorted(missing)})
        trades_valid = all(t["signal_date"] < t["execution_date"] for t in strategy["backtest"]["trades"])
        quarantined = sorted({item["evidence_id"] for item in data["evidence"] if _injection_flag(item.get("content"))})

        baseline = [
            {"severity": "high", "finding": "本案主要由单一虚构夹具支撑；夹具内部的跨字段一致不构成独立交叉验证。", "required_action": "不得把结果当作真实世界尽调结论。"},
            {"severity": "medium", "finding": f"回测是 {strategy['backtest']['data_range']['observations']} 个观测的样本内玩具策略，且为全仓规则；过拟合与市场冲击风险仍然存在。", "required_action": "在得出策略结论前，必须做样本外、滚动验证与真实流动性测试。"},
            {"severity": "medium", "finding": "看空与看多证据不对称，因为缺少有机用户留存与费用支付方数据。", "required_action": "补齐留存队列、费用支付方与协议收入明细。"},
        ]
        result, reply = self.complete(
            run_id,
            "对本次主张提出反面论据：只针对给定 claim_id 与风险项，指出可能的过度概括、被忽略的反例或证据缺口。不要重复团队已有结论。",
            {
                "claim_ids": [claim["claim_id"] for claim in diligence["claims"]],
                "risk_ids": [risk["risk_id"] for risk in (risks or {}).get("risks", [])],
                "evidence_ids": sorted(evidence_ids),
            },
            REDTEAM_SCHEMA,
        )
        model_counter = [str(item)[:400] for item in (result.get("counterarguments") or []) if str(item).strip()][:5]
        model_findings = [
            {"severity": item["severity"], "finding": str(item["finding"])[:400], "required_action": str(item.get("required_action", "Review"))[:400], "origin": "model"}
            for item in (result.get("findings") or [])
            if isinstance(item, dict) and item.get("severity") in {"low", "medium", "high"} and str(item.get("finding", "")).strip()
        ][:4]
        findings = baseline + model_findings
        counterarguments = [
            "高 FDV 本身不能证明高估，必须与可信效用、采用度与解锁调整后的流动性一起比较。",
            "高持币集中度可能包含合约或托管地址；在下结论前需要地址标签。",
            "收入低于激励对早期项目并不必然不可持续，但举证责任仍在有机留存一侧。",
        ] + model_counter
        return {
            "missing_citations": missing_citations,
            "citation_check_passed": not missing_citations,
            "no_lookahead_check_passed": trades_valid,
            "prompt_injection_samples_quarantined": quarantined,
            "counterarguments": counterarguments,
            "findings": findings,
            "passed": not missing_citations and trades_valid,
            "consensus_is_not_evidence": True,
            "degraded": reply.degraded,
        }


def _injection_flag(content: Any) -> bool:
    return isinstance(content, dict) and bool(content.get("injection_detected"))


def _validate_claims(candidates: Any, evidence_ids: set[str], prefix: str = "C-M") -> tuple[list[Claim], list[dict[str, Any]]]:
    """Model claims are accepted only if typed, cited with real evidence and non-empty."""
    accepted: list[Claim] = []
    rejected: list[dict[str, Any]] = []
    if not isinstance(candidates, list):
        return accepted, rejected
    for index, item in enumerate(candidates[:6], start=1):
        if not isinstance(item, dict):
            rejected.append({"reason": "not_an_object", "item": str(item)[:120]})
            continue
        kind = item.get("kind")
        cited = [str(eid) for eid in (item.get("evidence_ids") or [])]
        text = str(item.get("text", "")).strip()
        problems = []
        if kind not in CLAIM_KINDS:
            problems.append("invalid_kind")
        if not text:
            problems.append("empty_text")
        if not cited:
            problems.append("missing_citation")
        elif any(eid not in evidence_ids for eid in cited):
            problems.append("unsupported_citation")
        if item.get("confidence") not in CONFIDENCES:
            problems.append("invalid_confidence")
        if problems:
            rejected.append({"claim_id": item.get("claim_id"), "problems": problems})
            continue
        accepted.append(
            Claim(
                claim_id=f"{prefix}-{index}",
                kind=kind,
                text=text[:600],
                evidence_ids=cited,
                confidence=item["confidence"],
                information_gaps=[str(g)[:200] for g in (item.get("information_gaps") or [])][:5],
            )
        )
    return accepted, rejected
