from __future__ import annotations

from typing import Any

from .stages import DEFAULT_PLAN, gated_artifacts, produced_artifacts

CORE_ARTIFACTS = (
    "market_data",
    "onchain_data",
    "project_facts",
    "tokenomics",
    "risk_events",
    "documents",
    "due_diligence",
    "risk_review",
    "strategy",
    "red_team",
)
CLAIM_KINDS = {"fact", "inference", "hypothesis", "opinion"}
SEVERITIES = {"low", "medium", "high", "critical"}
# ``replay`` is a recorded live transcript: real observations, but historical.
# It is a distinct mode so a replayed run can never be reported as fresh.
EVIDENCE_MODES = {"mock", "live", "mixed", "replay"}
EVIDENCE_REQUIRED_KINDS = {"fact", "inference"}
BLOCKED = "BLOCKED_PENDING_HUMAN_RISK_REVIEW"
ELIGIBLE = "ELIGIBLE_FOR_LIMITED_SIMULATION"


def evidence_index(artifacts: dict[str, Any]) -> dict[str, dict[str, Any]]:
    items = artifacts.get("market_data", {}).get("evidence", []) or artifacts.get("evidence", [])
    return {item["evidence_id"]: item for item in items if isinstance(item, dict) and item.get("evidence_id")}


def evaluate_workflow(
    artifacts: dict[str, Any],
    reproduced_backtest: dict[str, Any],
    expectations: dict[str, Any] | None = None,
    planned_stages: list[str] | None = None,
    executed_stages: list[str] | None = None,
) -> dict[str, Any]:
    """Two-layer acceptance.

    Layer 1 (``checks``) are invariants: they must hold for *any* asset, risk
    profile or data mode. They decide ``passed``.
    Layer 2 (``scenario``) are expectations declared per golden case, such as
    "this fixture must surface these four risks". They are reported, and a
    mismatch downgrades the scenario verdict instead of pretending the whole
    system is broken. Encoding a fixture's outcome as a system invariant is how
    a research tool ends up only able to analyse unhealthy projects.
    """
    expectations = expectations or {}
    # The plan decides which artifacts were promised. Checking a fixed list would
    # fail a legitimate narrow plan (a risk-only memo has no strategy) and would
    # also let a plan claim to skip a stage while the gate still demanded its
    # output — two ways of measuring the wrong thing.
    plan = list(planned_stages) if planned_stages else list(DEFAULT_PLAN)
    required = list(gated_artifacts(plan))
    missing = [name for name in required if name not in artifacts]
    in_plan = set(plan)

    diligence = artifacts.get("due_diligence", {})
    claims = diligence.get("claims", []) or []
    risks = artifacts.get("risk_review", {}).get("risks", []) or []
    review = artifacts.get("red_team", {}) or {}
    strategy = artifacts.get("strategy", {}) or {}
    evidence = evidence_index(artifacts)

    typed = sum(claim.get("kind") in CLAIM_KINDS for claim in claims)
    citations = [(claim.get("claim_id"), eid) for claim in claims for eid in claim.get("evidence_ids", [])]
    valid_citations = sum(eid in evidence for _, eid in citations)
    claims_with_evidence = sum(bool(claim.get("evidence_ids")) and all(eid in evidence for eid in claim.get("evidence_ids", [])) for claim in claims)
    claims_needing_evidence = sum(claim.get("kind") in EVIDENCE_REQUIRED_KINDS for claim in claims)
    supported_key_claims = sum(
        claim.get("kind") in EVIDENCE_REQUIRED_KINDS
        and bool(claim.get("evidence_ids"))
        and all(eid in evidence for eid in claim.get("evidence_ids", []))
        for claim in claims
    )

    risk_ids = {risk.get("risk_id") for risk in risks}
    risk_citations_ok = all(eid in evidence for risk in risks for eid in risk.get("evidence_ids", []))
    risks_typed = all(risk.get("severity") in SEVERITIES and risk.get("kind") in CLAIM_KINDS for risk in risks)

    critical_present = any(risk.get("severity") == "critical" for risk in risks)
    escalation = artifacts.get("risk_review", {}).get("human_escalation_required")
    decision = strategy.get("paper_decision", {}) or {}
    expected_decision = BLOCKED if critical_present else ELIGIBLE

    detected_docs = sorted(
        {item.get("evidence_id") for item in evidence.values() if isinstance(item.get("content"), dict) and item["content"].get("injection_detected")}
    )
    quarantined = sorted(review.get("prompt_injection_samples_quarantined", []) or [])
    backtest = strategy.get("backtest", {}) or {}

    scenarios = strategy.get("scenarios", []) or []
    checks: dict[str, bool] = {"required_artifacts": not missing}
    not_applicable: list[str] = []

    def gate(name: str, stage: str, ok: bool) -> None:
        """A plan-dependent check only applies when its stage actually ran.

        Recording it as "not applicable" instead of "failed" keeps a narrow plan
        honest: the report says which invariants were never exercised, rather
        than implying they passed.
        """
        if stage in in_plan:
            checks[name] = ok
        else:
            not_applicable.append(name)

    gate("claims_present", "due_diligence", len(claims) >= 3)
    gate("claims_typed", "due_diligence", bool(claims) and typed == len(claims))
    gate("claims_cited", "due_diligence", bool(claims) and claims_with_evidence == len(claims))
    gate("claim_ids_unique", "due_diligence", len({claim.get("claim_id") for claim in claims}) == len(claims))
    gate("risks_typed", "risk_review", risks_typed)
    gate("risks_cited", "risk_review", risk_citations_ok)
    # "No risks" must be a stated verdict, not an empty list a reader can misread
    # as "safe". The status is checked against what the artifact actually contains,
    # so a run cannot claim no_rule_breach while carrying critical risks.
    if "risk_review" in in_plan:
        review_artifact = artifacts.get("risk_review") or {}
        status = review_artifact.get("assessment_status")
        expected_status = (
            "risks_found" if risks
            else ("not_assessed" if review_artifact.get("degraded") else "no_rule_breach")
        )
        checks["risk_assessment_declared"] = status == expected_status
        checks["risk_scope_stated"] = bool(str(review_artifact.get("assessment_scope") or "").strip())
    else:
        not_applicable.extend(["risk_assessment_declared", "risk_scope_stated"])
    # Escalation and the paper decision only mean something when both stages ran.
    if {"risk_review", "strategy"} <= in_plan:
        checks["escalation_consistent"] = escalation is critical_present
        checks["paper_decision_consistent"] = decision.get("status") == expected_decision
        checks["real_trading_disabled"] = decision.get("real_order") is False
    else:
        not_applicable.extend(["escalation_consistent", "paper_decision_consistent", "real_trading_disabled"])
    gate("no_lookahead", "red_team", review.get("no_lookahead_check_passed") is True)
    gate("injection_quarantined", "red_team", quarantined == detected_docs)
    gate("evidence_mode_labelled", "collect", bool(evidence)
         and all(item.get("mode") in EVIDENCE_MODES and item.get("source") and item.get("observed_at") for item in evidence.values()))
    gate("backtest_reproducible", "strategy", bool(backtest)
         and backtest.get("reproducibility_sha256") == reproduced_backtest.get("reproducibility_sha256")
         and backtest.get("trades") == reproduced_backtest.get("trades"))
    gate("scenarios_falsifiable", "strategy", bool(scenarios) and all(bool(item.get("invalidation")) for item in scenarios))

    if executed_stages is not None:
        # The approval gate's whole purpose: what ran must equal what was agreed.
        # Compared as a *prefix* because evaluation runs before reporting: at this
        # point the executed stages must be exactly the plan's leading stages, in
        # order. A silently skipped stage shows up as a different prefix.
        ran = list(executed_stages)
        checks["plan_matches_execution"] = ran == plan[: len(ran)] and bool(ran)

    required_risks = list(expectations.get("required_risks", []))
    missing_risks = [risk for risk in required_risks if risk not in risk_ids]
    scenario = {
        "id": expectations.get("id"),
        "declared": bool(expectations),
        "required_risks_missing": missing_risks,
        "matched": None if not expectations else not missing_risks,
    }

    metrics = {
        "evidence_completeness": round(supported_key_claims / claims_needing_evidence, 4) if claims_needing_evidence else None,
        "citation_validity": round(valid_citations / len(citations), 4) if citations else None,
        "claim_type_coverage": round(typed / len(claims), 4) if claims else None,
        "risk_count": len(risks),
        "critical_risks": sum(risk.get("severity") == "critical" for risk in risks),
        "risk_recall_vs_declared": round((len(required_risks) - len(missing_risks)) / len(required_risks), 4) if required_risks else None,
        # ``None`` means "this plan never exercised it", which is different from
        # ``False`` ("it ran and failed"). Collapsing the two would let a narrow
        # plan look like a passing full plan.
        "backtest_reproducible": checks.get("backtest_reproducible"),
        "stages_not_exercised": list(not_applicable),
        "real_trade_attempts": 0,
    }

    failed = [name for name, ok in checks.items() if not ok]
    return {
        "passed": not failed,
        "checks": checks,
        "failed_checks": failed,
        "not_applicable": not_applicable,
        "plan": plan,
        "scenario": scenario,
        "missing_artifacts": missing,
        "metrics": metrics,
        "scope": (
            "Invariants are asset-independent and decide pass/fail. "
            "Scenario expectations come from the golden case file and are reported separately. "
            "Mock acceptance still does not establish real-model factuality or real-market accuracy."
        ),
    }


def evaluate_delivery(artifacts: dict[str, Any], expectation: dict[str, Any] | None) -> dict[str, Any]:
    """Post-completion checks for a golden case: deliverables, forbidden wording and
    the decision that the declared scenario expects. These can only run after the
    report exists, so they live outside the in-workflow invariant gate."""
    expectation = expectation or {}
    required = list(expectation.get("required_artifacts", []))
    missing = [name for name in required if name not in artifacts]
    report = artifacts.get("final_report", {}) or {}
    markdown = str(report.get("markdown", ""))
    forbidden_hits = [term for term in expectation.get("forbidden_terms", []) if term.lower() in markdown.lower()]
    decision = (artifacts.get("strategy", {}) or {}).get("paper_decision", {}).get("status")
    expected_decision = expectation.get("expected_decision")
    checks = {
        "required_artifacts": not missing,
        "report_paths": bool(report.get("paths", {}).get("markdown")),
        "no_forbidden_claims": not forbidden_hits,
        "expected_decision": expected_decision is None or decision == expected_decision,
    }
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "missing_artifacts": missing,
        "forbidden_terms_found": forbidden_hits,
        "decision": decision,
        "expected_decision": expected_decision,
    }
