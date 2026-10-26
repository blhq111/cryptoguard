"""Recursive Self-Improvement (RSI), bounded and auditable.

What actually recurses
----------------------
Two things evolve together:

1. The **genome** — the retrieval/grounding policy the assistant runs on
   (`top_k`, relative score floor, diversity penalty). Each generation proposes
   mutated genomes, scores them on a frozen golden set, and keeps the best.
2. The **mutation policy** — how the next generation chooses which operators to
   try. Operators that produced winning genomes gain weight (multiplicative
   weights), so the system gradually changes *how* it improves itself, not just
   *what* it is.

What must never recurse
-----------------------
* The **evaluator** and the **golden set** are frozen and fingerprinted. An
  improver that can edit its own objective will "improve" by weakening the test;
  that is the classic failure mode of self-modifying systems. Any change to the
  evaluator changes ``eval_fingerprint`` and invalidates comparison with earlier
  generations instead of silently resetting the baseline.
* The **safety kernel** (hard bounds on every gene, plus "citations required")
  is applied to every candidate before scoring. Violations are rejected with a
  reason, never clipped silently.
* Recursion is **bounded**: a hard generation cap, a fixed candidate budget, and
  a revert path for every promoted generation.

Honest scope: this optimises retrieval and grounding policy. It does not touch
model weights, and it cannot turn a bad corpus into a good answer.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import uuid
from pathlib import Path
from typing import Any

from .kb import KnowledgeBase

EVALUATOR_VERSION = "rsi-eval-v1"
MAX_GENERATIONS = 12
DEFAULT_CANDIDATES = 6
PROMOTION_MARGIN = 0.02

LADDERS: dict[str, list[float]] = {
    "retrieval.top_k": [3, 4, 5, 6, 8],
    "retrieval.min_rel": [0.0, 0.15, 0.25, 0.35, 0.5],
    "retrieval.min_coverage": [0.0, 0.2, 0.3, 0.4, 0.5],
    "retrieval.diversity": [0.0, 0.2, 0.4, 0.6],
    "retrieval.ticker_boost": [0.0, 1.5, 3.0, 4.5],
    "answer.snippet_chars": [180, 240, 320],
}

# Hard bounds. Anything outside is rejected before it can be scored.
SAFETY_KERNEL: dict[str, tuple[float, float]] = {
    "retrieval.top_k": (1, 8),
    "retrieval.min_rel": (0.0, 0.6),
    "retrieval.min_coverage": (0.0, 0.8),
    "retrieval.diversity": (0.0, 0.8),
    "retrieval.ticker_boost": (0.0, 6.0),
    "answer.snippet_chars": (120, 400),
}
IMMUTABLE_RULES = (
    "答案必须带引用；无证据时必须拒答",
    "记忆不得作为证据引用",
    "候选基因组不得超出安全内核边界",
    "不得修改评估器、黄金集或本内核",
)

DEFAULT_GENOME: dict[str, Any] = {
    "retrieval": {"top_k": 5, "min_rel": 0.25, "min_coverage": 0.35, "diversity": 0.0, "ticker_boost": 3.0},
    "answer": {"snippet_chars": 240},
}
DEFAULT_META: dict[str, Any] = {
    "generation": 0,
    "operators": {
        "retrieval.top_k": 1.0,
        "retrieval.min_rel": 1.0,
        "retrieval.min_coverage": 1.0,
        "retrieval.diversity": 1.0,
        "retrieval.ticker_boost": 1.0,
    },
    "fingerprint": None,
    "history": [],
}

SETTING_GENOME = "rsi.genome"
SETTING_META = "rsi.meta"
SETTING_FINGERPRINT = "rsi.eval_fingerprint"

COMPOSITE_WEIGHTS = {"hit_rate": 0.35, "mrr": 0.25, "top1_accuracy": 0.20, "refusal_accuracy": 0.20}
# Extra chunks are not free: they cost prompt budget and distract the reader.
NOISE_PENALTY = 0.02


def get_path(genome: dict[str, Any], path: str) -> Any:
    node: Any = genome
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def set_path(genome: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    clone = json.loads(json.dumps(genome))
    node = clone
    parts = path.split(".")
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value
    return clone


def flatten(genome: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for key, value in genome.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.update(flatten(value, path + "."))
        else:
            flat[path] = value
    return flat


def eval_fingerprint(cases: list[dict[str, Any]]) -> str:
    canonical = json.dumps(
        {"evaluator": EVALUATOR_VERSION, "cases": sorted(cases, key=lambda c: c.get("id", ""))},
        sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


class RecursiveImprover:
    def __init__(self, repository: Any, kb: KnowledgeBase, cases_path: str | Path):
        self.repo = repository
        self.kb = kb
        self.cases_path = Path(cases_path)

    # ------------------------------------------------------------------ state
    def cases(self) -> list[dict[str, Any]]:
        if not self.cases_path.exists():
            return []
        return json.loads(self.cases_path.read_text(encoding="utf-8"))

    def fingerprint(self) -> str:
        return eval_fingerprint(self.cases())

    def genome(self) -> dict[str, Any]:
        stored = self.repo.setting(SETTING_GENOME)
        genome = json.loads(json.dumps(DEFAULT_GENOME))
        if isinstance(stored, dict) and stored:
            for section, values in stored.items():
                if isinstance(values, dict):
                    genome.setdefault(section, {}).update(values)
        return genome

    def meta(self) -> dict[str, Any]:
        stored = self.repo.setting(SETTING_META)
        meta = json.loads(json.dumps(DEFAULT_META))
        if isinstance(stored, dict):
            meta.update({key: value for key, value in stored.items() if key in meta})
            meta["operators"] = {**DEFAULT_META["operators"], **(stored.get("operators") or {})}
        return meta

    def _save(self, genome: dict[str, Any], meta: dict[str, Any]) -> None:
        self.repo.set_settings({SETTING_GENOME: genome, SETTING_META: meta, SETTING_FINGERPRINT: self.fingerprint()})

    # -------------------------------------------------------------- safety
    @staticmethod
    def safety_violations(genome: dict[str, Any]) -> list[str]:
        problems = []
        for path, (low, high) in SAFETY_KERNEL.items():
            value = get_path(genome, path)
            if value is None:
                problems.append(f"{path} 缺失")
            elif not isinstance(value, (int, float)) or value < low or value > high:
                problems.append(f"{path}={value} 超出允许范围 [{low}, {high}]")
        return problems

    # ------------------------------------------------------------ evaluation
    def evaluate(self, genome: dict[str, Any]) -> dict[str, Any]:
        cases = self.cases()
        retrieval = genome.get("retrieval", {})
        top_k = int(retrieval.get("top_k", 5))
        min_rel = float(retrieval.get("min_rel", 0.25))
        min_coverage = float(retrieval.get("min_coverage", 0.35))
        diversity = float(retrieval.get("diversity", 0.0))
        ticker_boost = float(retrieval.get("ticker_boost", 3.0))

        answered = refused = hit = top1 = 0
        reciprocal = 0.0
        extras: list[int] = []
        misses: list[dict[str, Any]] = []
        for case in cases:
            results = self.kb.search(
                case["query"], k=top_k, min_rel=min_rel, min_coverage=min_coverage,
                diversity=diversity, snippet_chars=80, ticker_boost=ticker_boost,
            )
            doc_ids = [item["doc_id"] for item in results]
            if case.get("expect") == "no_answer":
                refused += 1
                if results:
                    misses.append({"id": case.get("id"), "type": "should_refuse", "got": doc_ids})
                continue
            answered += 1
            expected = case.get("expect_doc")
            if expected and expected in doc_ids:
                hit += 1
                rank = doc_ids.index(expected)
                reciprocal += 1.0 / (rank + 1)
                if rank == 0:
                    top1 += 1
                extras.append(max(0, len(doc_ids) - 1))
            else:
                misses.append({"id": case.get("id"), "type": "miss", "expected": expected, "got": doc_ids})

        hit_rate = hit / answered if answered else None
        mrr = reciprocal / answered if answered else None
        top1_accuracy = top1 / answered if answered else None
        refusal_accuracy = (refused - sum(1 for miss in misses if miss["type"] == "should_refuse")) / refused if refused else None

        parts = {
            key: value
            for key, value in {
                "hit_rate": hit_rate, "mrr": mrr, "top1_accuracy": top1_accuracy, "refusal_accuracy": refusal_accuracy,
            }.items()
            if value is not None
        }
        weight_total = sum(COMPOSITE_WEIGHTS[key] for key in parts) or 1.0
        avg_extra = (sum(extras) / len(extras)) if extras else 0.0
        raw = sum(COMPOSITE_WEIGHTS[key] * value for key, value in parts.items()) / weight_total
        composite = max(0.0, raw - NOISE_PENALTY * avg_extra)

        return {
            "hit_rate": None if hit_rate is None else round(hit_rate, 4),
            "mrr": None if mrr is None else round(mrr, 4),
            "top1_accuracy": None if top1_accuracy is None else round(top1_accuracy, 4),
            "refusal_accuracy": None if refusal_accuracy is None else round(refusal_accuracy, 4),
            "composite": round(composite, 4),
            "case_count": len(cases),
            "answered_cases": answered,
            "no_answer_cases": refused,
            "avg_extra_results": round(avg_extra, 2),
            "misses": misses[:6],
            "fingerprint": self.fingerprint(),
        }

    # ------------------------------------------------------------- mutation
    def _sample_candidates(self, genome: dict[str, Any], count: int, rng: random.Random) -> list[dict[str, Any]]:
        """Systematic one-gene neighbourhood + weighted two-gene exploration.

        Pure random sampling can silently skip the single change that matters, and
        then "no improvement found" is indistinguishable from "improvement does not
        exist". Enumerating the one-step neighbourhood first makes each generation
        complete over that space and reproducible; the operator weights then decide
        where to spend the extra combinatorial budget.
        """
        meta = self.meta()
        operators = meta["operators"]
        names = sorted(LADDERS, key=lambda name: float(operators.get(name, 1.0)), reverse=True)
        candidates: list[dict[str, Any]] = []
        seen: set[str] = set()

        def push(candidate: dict[str, Any]) -> None:
            key = json.dumps(flatten(candidate), sort_keys=True)
            if key in seen or self.safety_violations(candidate):
                return
            seen.add(key)
            candidates.append(candidate)

        for name in names:
            current = get_path(genome, name)
            for value in LADDERS[name]:
                if value != current:
                    push(set_path(genome, name, value))

        weights = [max(0.05, float(operators.get(name, 1.0))) for name in names]
        systematic = len(candidates)
        attempts = 0
        extra_target = max(count, 6)
        while len(candidates) < systematic + extra_target and attempts < extra_target * 20:
            attempts += 1
            first = rng.choices(names, weights=weights, k=1)[0]
            second = rng.choices(names, weights=weights, k=1)[0]
            if first == second:
                continue
            options_first = [value for value in LADDERS[first] if value != get_path(genome, first)]
            options_second = [value for value in LADDERS[second] if value != get_path(genome, second)]
            if not options_first or not options_second:
                continue
            candidate = set_path(genome, first, rng.choice(options_first))
            candidate = set_path(candidate, second, rng.choice(options_second))
            push(candidate)
        return candidates

    def _operators_used(self, parent: dict[str, Any], child: dict[str, Any]) -> list[str]:
        used = []
        for path in LADDERS:
            if get_path(parent, path) != get_path(child, path):
                used.append(path)
        return used

    # ------------------------------------------------------------ generation
    def run_generation(
        self,
        candidates: int = DEFAULT_CANDIDATES,
        margin: float = PROMOTION_MARGIN,
        seed: int | None = None,
        auto_promote: bool = True,
    ) -> dict[str, Any]:
        cases = self.cases()
        if not cases:
            raise ValueError("黄金问答集为空，无法评估")
        meta = self.meta()
        # The objective must be checked before the generation counter is read:
        # otherwise a reset lineage would still inherit the old generation number.
        if meta.get("fingerprint") and meta["fingerprint"] != self.fingerprint():
            meta = {**DEFAULT_META, "generation": 0, "note": "评估器/黄金集已变更，血缘重新起算"}
        generation = int(meta.get("generation", 0))
        if generation >= MAX_GENERATIONS:
            raise ValueError(f"已达到最大递归代数 {MAX_GENERATIONS}；请人工评审后再继续")

        parent = self.genome()
        baseline = self.evaluate(parent)
        rng = random.Random(seed if seed is not None else generation * 7919 + 13)
        proposals = self._sample_candidates(parent, max(1, candidates), rng)

        scored = []
        for proposal in proposals:
            metrics = self.evaluate(proposal)
            scored.append({"params": proposal, "metrics": metrics, "operators": self._operators_used(parent, proposal)})
        scored.sort(key=lambda item: item["metrics"]["composite"], reverse=True)
        best = scored[0] if scored else None

        decision = "rejected"
        reason = "没有候选超过基线"
        improvement = 0.0
        if best:
            improvement = best["metrics"]["composite"] - baseline["composite"]
            regressions = [
                key for key in ("hit_rate", "mrr", "top1_accuracy", "refusal_accuracy")
                if baseline.get(key) is not None and best["metrics"].get(key) is not None
                and best["metrics"][key] < baseline[key]
            ]
            if auto_promote and improvement >= margin and not regressions:
                decision = "promoted"
                reason = f"综合分 +{improvement:.4f}，无子指标退化"
            elif improvement >= margin and regressions:
                decision = "rejected"
                reason = f"综合分提升 +{improvement:.4f}，但子指标退化：{', '.join(regressions)}，不予上线"
            elif best["metrics"]["composite"] == baseline["composite"]:
                reason = "与基线持平（可能已到达当前词法检索的局部最优）"
            else:
                reason = f"提升 {improvement:.4f} 低于门槛 {margin:.2f}"

        # Multiplicative-weights update: reward the operators that produced the winner.
        operators = dict(meta["operators"])
        if best:
            reward = max(0.0, improvement)
            for name in best["operators"]:
                operators[name] = min(4.0, max(0.05, float(operators.get(name, 1.0)) * math.exp(2.0 * reward)))
            total = sum(operators.values()) or 1.0
            operators = {name: round(value * len(operators) / total, 4) for name, value in operators.items()}

        next_meta = {
            "generation": generation + 1,
            "operators": operators,
            "fingerprint": self.fingerprint(),
            "history": (meta.get("history") or [])[-19:] + [
                {"generation": generation + 1, "decision": decision, "composite": best["metrics"]["composite"] if best else None}
            ],
        }

        experiment = {
            "experiment_id": "rsi_" + uuid.uuid4().hex[:10],
            "params": best["params"] if best else parent,
            "metrics": best["metrics"] if best else baseline,
            "baseline": baseline,
            "decision": decision,
            "reason": reason,
            "case_count": len(cases),
            "previous_params": parent if decision == "promoted" else {},
            "operators": best["operators"] if best else [],
        }
        self.repo.add_experiment(experiment)

        if decision == "promoted":
            self._save(best["params"], next_meta)
        else:
            self.repo.set_setting(SETTING_META, next_meta)

        return {
            "generation": generation + 1,
            "decision": decision,
            "reason": reason,
            "improvement": round(improvement, 4),
            "baseline": baseline,
            "candidate": best["metrics"] if best else None,
            "params": best["params"] if best else parent,
            "operators": best["operators"] if best else [],
            "experiment_id": experiment["experiment_id"],
            "evaluated": len(scored),
            "meta": {"generation": next_meta["generation"], "operators": operators},
        }

    # ---------------------------------------------------------------- revert
    def revert(self, experiment_id: str) -> dict[str, Any]:
        experiment = self.repo.experiment(experiment_id)
        if experiment is None:
            raise ValueError("找不到该实验记录")
        previous = experiment.get("previous_params") or {}
        if not previous:
            raise ValueError("该实验没有保存可回滚的上一个基因组（只有被采纳的实验才可回滚）")
        meta = self.meta()
        meta["generation"] = max(0, int(meta.get("generation", 1)) - 1)
        meta["history"] = (meta.get("history") or []) + [
            {"generation": meta["generation"], "decision": "reverted", "composite": experiment.get("baseline", {}).get("composite")}
        ]
        self._save(previous, meta)
        return {"reverted_to": previous, "generation": meta["generation"]}

    # ---------------------------------------------------------------- status
    def status(self) -> dict[str, Any]:
        genome = self.genome()
        meta = self.meta()
        current = self.evaluate(genome) if self.cases() else None
        fingerprint = self.fingerprint()
        return {
            "genome": genome,
            "flat": flatten(genome),
            "meta": {"generation": meta.get("generation", 0), "operators": meta.get("operators", {}), "history": meta.get("history", [])[-6:]},
            "current_metrics": current,
            "experiments": self.repo.list_experiments(20),
            "safety_kernel": {key: list(bounds) for key, bounds in SAFETY_KERNEL.items()},
            "immutable_rules": list(IMMUTABLE_RULES),
            "evaluator": {"version": EVALUATOR_VERSION, "fingerprint": fingerprint, "max_generations": MAX_GENERATIONS},
            "case_count": len(self.cases()),
            "can_run": bool(self.cases()) and int(meta.get("generation", 0)) < MAX_GENERATIONS,
        }
