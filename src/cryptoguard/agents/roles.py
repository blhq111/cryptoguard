from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any

from ..errors import BudgetExceeded
from ..context import ContextBuilder, ContextObject, ContextRegistry, estimate_tokens
from ..model import ModelProvider, ModelReply, actual_cost, worst_case_cost_cny
from ..models import Budget, Claim, Evidence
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
    @staticmethod
    def _prompt_text(instruction: str, payload: dict[str, Any], schema_hint: str | None) -> str:
        """The same material the provider will serialise, for a pre-flight estimate.

        Deliberately conservative: it includes the schema and instruction, which a
        provider may add on top of the payload.
        """
        return "\n".join([
            instruction or "",
            schema_hint or "",
            json.dumps(payload, ensure_ascii=False, default=str),
        ])

    def _worst_case_cost(self, prompt_text: str) -> float:
        """Upper bound for the *next* call, or the flat estimate if unpriced.

        A budget that admits a call on an average price is not a budget: it is a
        hope. This computes the bill as if nothing were cache-hit and the model
        used its full output allowance.
        """
        prompt_tokens = estimate_tokens(prompt_text)
        max_output = int(getattr(self.model, "max_tokens", 2048) or 2048)
        upper = worst_case_cost_cny(getattr(self.model, "model_name", ""), prompt_tokens, max_output)
        if upper is None:
            upper = float(getattr(self.model, "estimated_cost_cny", 0.0) or 0.0)
        return upper

    def _check_budget(self, run_id: str, prompt_text: str = "", defaults: Budget | None = None) -> None:
        run = self.repository.get_run(run_id)
        defaults = defaults or Budget()
        # A stored config may predate a budget field, or be a partial override in a
        # test. Missing keys must fall back to the documented default rather than
        # raising KeyError, or a legacy run becomes unresumable for the wrong reason.
        stored = dict(run["config"].get("budget") or {})
        budget = {
            "max_model_calls": stored.get("max_model_calls", defaults.max_model_calls),
            "max_cost_cny": stored.get("max_cost_cny", defaults.max_cost_cny),
            "max_total_tokens": stored.get("max_total_tokens", defaults.max_total_tokens),
        }
        if run["model_calls"] + 1 > budget["max_model_calls"]:
            raise BudgetExceeded(f"Model call budget exceeded（模型调用预算已用尽）: {budget['max_model_calls']}")
        upper = self._worst_case_cost(prompt_text)
        if run["cost_cny"] + upper > budget["max_cost_cny"]:
            raise BudgetExceeded(
                f"Estimated model cost budget exceeded（成本预算已用尽）: 本次最坏成本 {upper:.4f} CNY + 已用 "
                f"{run['cost_cny']:.4f} > 上限 {budget['max_cost_cny']} CNY"
            )
        used_tokens = run.get("prompt_tokens", 0) + run.get("completion_tokens", 0)
        estimated = estimate_tokens(prompt_text)
        if used_tokens + estimated >= budget["max_total_tokens"]:
            raise BudgetExceeded(
                f"Token budget exceeded（token 预算已用尽）: 已用 {used_tokens} + 本次约 {estimated} "
                f">= 上限 {budget.get('max_total_tokens')}"
            )

    def complete(
        self,
        run_id: str,
        instruction: str,
        payload: dict[str, Any],
        schema_hint: str | None = None,
        *,
        role: str | None = None,
    ) -> tuple[dict[str, Any], ModelReply]:
        """Ask the model, but never let a provider failure crash a research run.

        Degradation is explicit: the caller receives ``reply.degraded`` and must
        fall back to deterministic logic while labelling the output.

        ``role`` lets one agent make a *different kind* of call (for example a
        tool-selection turn) while keeping the same budget guard, cost metering
        and audit trail. Without it, a bounded agent loop would need its own
        accounting code, and the two would inevitably drift apart.
        """
        actor = role or self.name
        prompt_text = self._prompt_text(instruction, payload, schema_hint)
        self._check_budget(run_id, prompt_text)
        try:
            reply = self.model.complete_json(actor, instruction, payload, schema_hint)
        except BudgetExceeded:
            raise
        except Exception as exc:  # provider/validation failure -> explicit degradation
            self.repository.event(run_id, run_id, "model_degraded", actor, {"error_type": type(exc).__name__, "error": str(exc)[:400]})
            reply = ModelReply(data={}, provider=getattr(self.model, "name", "unknown"), model=getattr(self.model, "model_name", ""), degraded=True, note=str(exc)[:400])
            # A failed call may still be billed upstream, so keep the conservative estimate.
            self.repository.record_model(
                run_id, run_id, actor, reply.provider, actual_cost(reply, self.model),
                0, 0, reply.model, True,
            )
            return {}, reply
        self.repository.record_model(
            run_id, run_id, actor, reply.provider, actual_cost(reply, self.model),
            reply.prompt_tokens, reply.completion_tokens, reply.model, reply.degraded, reply.latency_ms,
            cached_tokens=reply.cached_tokens,
        )
        # A provider that returns a degraded reply instead of raising (the bridge
        # does this on timeout) would otherwise leave the audit trail silent: the
        # artifact would say degraded=True while the event stream claimed a normal
        # model call. An auditable system must not have two versions of the truth.
        if reply.degraded:
            self.repository.event(
                run_id, run_id, "model_degraded", actor,
                {"error_type": "degraded_reply", "error": (reply.note or "provider returned a degraded reply")[:400]},
            )
        return reply.data, reply


CORE_TOOLS = ("market_data", "onchain_data", "project_facts", "tokenomics", "risk_events")
KB_QUERY = "protocol governance fees security token adoption"

# Live adapters are called with fixed, non-model-controlled parameters. BTC is
# a *macro market benchmark* here, never a substitute for the researched asset's
# own fundamentals — the scope note on every envelope says so explicitly.
LIVE_CALLS: tuple[tuple[str, dict[str, Any]], ...] = (
    ("live_news", {"limit": 6}),
    ("live_onchain", {"chain": "bitcoin"}),
    ("live_derivatives", {"inst_id": "BTC-USDT-SWAP"}),
)


class DataAgent(AgentBase):
    name = "data"

    def _fixed_collection(self, run_id: str, symbol: str) -> tuple[dict[str, Any], dict[str, Any]]:
        raw = {name: self.tool(run_id, name, {"symbol": symbol}) for name in CORE_TOOLS}
        documents = self.tool(run_id, "knowledge_search", {"query": KB_QUERY, "limit": 5})
        return raw, documents

    def _web_search(self, run_id: str, symbol: str, goal: str, project_name: str):
        return self.try_tool(
            run_id,
            "web_search",
            {
                "query": f"{project_name} {symbol} 代币经济学 解锁 审计 风险".strip(),
                "count": 6,
                "ori_question": (goal or f"Assess {project_name}")[:128],
            },
        )

    def _live_collection(self, run_id: str, goal: str) -> dict[str, Any]:
        """Collect public live sources when (and only when) they are registered.

        A down source is recorded as an explicit gap. It is never replaced by a
        fixture wearing a live label: that would turn an outage into a fabricated
        observation, which is the one failure mode a research system cannot ship.
        """
        envelopes: list[dict[str, Any]] = []
        unavailable: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        for name, base_params in LIVE_CALLS:
            if name not in self.gateway.tools:
                continue
            params = dict(base_params)
            if name == "live_news":
                params["query"] = goal[:128]
            ok, env, gap = self.try_tool(run_id, name, params)
            if not ok or not isinstance(env, dict):
                unavailable.append({"tool": name, "error": gap or "no usable envelope"})
                continue
            envelopes.append(env)
            conflicts.extend((env.get("metrics") or {}).get("cross_source_conflicts") or [])
        return {"envelopes": envelopes, "unavailable": unavailable, "conflicts": conflicts}

    def run(self, run_id: str, symbol: str, goal: str = "") -> dict[str, Any]:
        """Deterministic baseline: a fixed tool sequence, no model choice."""
        raw, documents = self._fixed_collection(run_id, symbol)
        search_ok, search, gap = self._web_search(run_id, symbol, goal, raw["project_facts"]["data"]["name"])
        live = self._live_collection(run_id, goal)
        return self._assemble(symbol, raw, documents, search_ok, search, gap, live)

    def run_with_loop(self, run_id: str, symbol: str, goal: str = "", loop: Any = None) -> dict[str, Any]:
        """Model chooses *which* tools to call, within a bounded, audited loop.

        The artifact contract is identical to :meth:`run`: any tool the model
        skipped is filled in by the deterministic path. Autonomy here changes
        **order and initiative**, never the completeness of the evidence pack —
        otherwise the evaluation gate would be comparing two different products.
        """
        from ..agentloop import BoundedAgentLoop

        if loop is None:
            loop = BoundedAgentLoop(
                agent=self,
                gateway=self.gateway,
                repository=self.repository,
                role=self.name,
                enforce_symbol=symbol,
            )
        outcome = loop.run(run_id, goal)
        observations = outcome.observations

        raw: dict[str, Any] = {}
        for name in CORE_TOOLS:
            item = observations.get(name)
            raw[name] = item if item is not None else self.tool(run_id, name, {"symbol": symbol})
        documents = observations.get("knowledge_search") or self.tool(
            run_id, "knowledge_search", {"query": KB_QUERY, "limit": 5}
        )

        search_ok, search, gap = self._web_search(run_id, symbol, goal, raw["project_facts"]["data"]["name"])
        live = self._live_collection(run_id, goal)
        result = self._assemble(symbol, raw, documents, search_ok, search, gap, live)
        result["tool_selection"] = outcome.to_dict()
        return result

    @staticmethod
    def _assemble(
        symbol: str,
        raw: dict[str, Any],
        documents: dict[str, Any],
        search_ok: bool,
        search: Any,
        gap: str | None,
        live: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        live = live or {"envelopes": [], "unavailable": [], "conflicts": []}
        envelopes: list[dict[str, Any]] = live["envelopes"]
        unavailable: list[dict[str, Any]] = live["unavailable"]
        conflicts: list[dict[str, Any]] = live["conflicts"]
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

        for env in envelopes:
            for item in env.get("data") or []:
                evidence.append(
                    asdict(
                        Evidence(
                            item["evidence_id"],
                            item.get("source") or env["source"],
                            item.get("observed_at") or env["observed_at"],
                            {
                                "title": item.get("title", ""),
                                "text": item.get("text", ""),
                                "injection_detected": bool(item.get("injection_detected")),
                                "source_name": env["source_name"],
                                "scope_note": env["scope"],
                            },
                            env["mode"],
                            "untrusted live data",
                        )
                    )
                )
        for item in unavailable:
            gaps.append(f"实时源 {item['tool']} 不可用（{item['error']}）；该项未纳入证据，不以 Mock 冒充实时")
        if any(env["mode"] == "replay" for env in envelopes):
            gaps.append("实时数据来自录制回放快照（mode=replay），不代表录制时刻之后的市场状态")
        if conflicts:
            gaps.append(f"检测到 {len(conflicts)} 项跨源价格冲突；已并列展示两个取值，未取平均或静默择一")

        quarantined = sorted({item["evidence_id"] for item in evidence if _injection_flag(item.get("content"))})
        modes = sorted({item["mode"] for item in evidence})
        structural_gaps = ["完整审计报告与整改状态", "研究标的专属的实时链上持币集中度与合约权限数据"]
        if not envelopes:
            structural_gaps += ["独立的实时市场数据源", "经核验的链上节点快照"]
        live_summary = {
            "enabled": bool(envelopes or unavailable),
            "modes": sorted({env["mode"] for env in envelopes}),
            "sources": [
                {
                    "source": env["source"],
                    "source_name": env["source_name"],
                    "mode": env["mode"],
                    "observed_at": env["observed_at"],
                    "fetched_at": env["fetched_at"],
                    "freshness": env["freshness"],
                    "quality_flags": env["quality_flags"],
                    "scope": env["scope"],
                    "units": env["units"],
                    "item_count": len(env.get("data") or []),
                    "sub_sources": env.get("sources") or [],
                }
                for env in envelopes
            ],
            "unavailable": unavailable,
            "cross_source_conflicts": conflicts,
            "disclaimer": envelopes[0]["disclaimer"] if envelopes else "未启用实时数据源；本次研究仅依赖本地夹具。",
        }
        return {
            "symbol": symbol,
            **raw,
            "documents": documents,
            "web_search": {"mode": search["mode"] if search_ok else "unavailable", "count": len(web_results), "query": search.get("query") if search_ok else None, "results": web_results, "source": search.get("source") if search_ok else None},
            "evidence": evidence,
            "quarantined": quarantined,
            "live_data": live_summary,
            "quality": {
                "modes": modes,
                "all_mock": modes == ["mock"],
                "cross_source_conflicts": conflicts,
                "missing": gaps + structural_gaps,
                "handling": "No interpolation or fabrication. Missing or unavailable live sources are recorded as gaps, never replaced by mock data labelled live.",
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

        # External documents used to be pasted in at up to 4,000 characters each,
        # so a handful of sources could dominate the window and bury the numbers
        # that actually decide the verdict. They are now budgeted, and anything cut
        # keeps its evidence id so the claim can still cite it and a reader can see
        # what was withheld.
        registry = ContextRegistry()
        for item in data["evidence"]:
            if not str(item.get("scope", "")).startswith("untrusted"):
                continue
            body = str((item.get("content") or {}).get("summary") or (item.get("content") or {}).get("text") or "")
            registry.put(
                ContextObject(
                    obj_id=item["evidence_id"],
                    kind="document",
                    summary=f"{item['source']} · 外部不可信文本",
                    content=untrusted_text(body, max_chars=4000),
                    trust="untrusted",
                    meta={"source": item["source"], "observed_at": item.get("observed_at")},
                )
            )
        builder = ContextBuilder(registry, {"external": (900, 10)})
        for obj_id in registry.ids():
            builder.add("external", obj_id)
        rendered = builder.render()
        untrusted_sources = [
            {"evidence_id": obj_id, "source": (registry.get(obj_id).meta or {}).get("source", ""), "untrusted": True}
            for obj_id in registry.ids()
        ]
        payload = {
            "symbol": symbol,
            "project": project,
            "market": market,
            "tokenomics": token,
            "evidence_ids": sorted(evidence_ids),
            "untrusted_sources": rendered.text,
            "untrusted_source_ids": [item["evidence_id"] for item in untrusted_sources],
            "untrusted_context_stats": rendered.stats,
            "read_hint": rendered.read_hint,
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
        # An empty risk list is ambiguous, and dangerously so: it reads as "safe"
        # when it may only mean "no threshold was crossed". Stating which one it is
        # turns a missing signal into an explicit one.
        assessment_status = (
            "risks_found" if all_risks
            else ("not_assessed" if reply.degraded else "no_rule_breach")
        )
        return {
            "independent": True,
            "risks": all_risks,
            "assessment_status": assessment_status,
            "assessment_scope": (
                "本次未命中任何规则阈值，且模型未补充风险项。这是证据不足的结论，"
                "不等同于项目安全；真实数据下必须重新评估。"
                if assessment_status == "no_rule_breach"
                else ("模型不可用，仅规则底线生效；覆盖范围不完整。" if assessment_status == "not_assessed"
                      else f"共 {len(all_risks)} 项风险（规则 {len(risks)}，模型 {len(model_risks)}）。")
            ),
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
