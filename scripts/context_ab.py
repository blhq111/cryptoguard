#!/usr/bin/env python3
"""A/B: does budgeting context lose the document that answers the question?

This is a structural A/B, and it is deliberately narrow. It does **not** measure
answer quality — that needs a model, and a model is not available in this
environment for automated runs. What it does measure is the failure mode that
budgeting can actually cause: the right document being pushed out of the window
with no way to get it back.

For every question in ``examples/rag_eval.json`` the expected document is known.
We assemble the same retrieval result twice — once with an effectively unlimited
budget, once with the production budget — and check whether the expected document
survives as text or at least as an addressable id.

Failing conditions:
* the budgeted build loses the expected document that the full build kept;
* an id vanishes from the rendered context entirely (silent loss).

Usage:
    PYTHONPATH=src python3 scripts/context_ab.py
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cryptoguard.context import (  # noqa: E402
    ContextBuilder,
    ContextObject,
    ContextRegistry,
    estimate_tokens,
)
from cryptoguard.kb import KnowledgeBase  # noqa: E402
from cryptoguard.storage import Repository  # noqa: E402

FULL_BUDGET = 200_000
PROD_BUDGET = 1600
SNIPPET_CHARS = 1200


def build(hits: list[dict], budget: int):
    registry = ContextRegistry()
    for hit in hits:
        registry.put(
            ContextObject(
                obj_id=hit["chunk_id"],
                kind="snippet",
                summary=f"{hit['title']} · {hit['source']}",
                content=hit["text"][:SNIPPET_CHARS],
                links=(f"doc:{hit['doc_id']}",),
                trust="untrusted",
            )
        )
    builder = ContextBuilder(registry, {"evidence": (budget, 10)})
    for hit in hits:
        builder.add("evidence", hit["chunk_id"])
    rendered = builder.render()
    return rendered, registry


def survived(hit: dict, rendered) -> tuple[bool, bool]:
    """(inlined_as_text, addressable_as_id)."""
    inlined = hit["text"][:30] in rendered.text
    addressable = hit["chunk_id"] in rendered.text
    return inlined, addressable


def expand_corpus(seeds: list[dict], scale: int) -> list[dict]:
    """Grow the library to a realistic size.

    The four seed documents never fill a 1,600-token section, so a comparison on
    them alone would be a comparison of two identical things. The expansion is
    labelled synthetic: it exists to create pressure, not to add knowledge.
    """
    expanded = list(seeds)
    for index in range(scale):
        for doc in seeds:
            expanded.append({
                "doc_id": f"{doc['doc_id']}-v{index}",
                "title": f"{doc['title']}（扩展版 {index}）",
                "source": f"{doc['source']}#v{index}",
                "tags": list(doc.get("tags", [])),
                "text": doc["text"] * 2,
            })
    return expanded


def main() -> int:
    questions = json.loads((ROOT / "examples" / "rag_eval.json").read_text(encoding="utf-8"))
    seeds = json.loads((ROOT / "examples" / "kb_seed.json").read_text(encoding="utf-8"))
    scale = int(os.environ.get("CRYPTOGUARD_AB_SCALE", "5"))
    corpus = expand_corpus(seeds, scale)

    tmp = Path(tempfile.mkdtemp(prefix="cg-ab-"))
    try:
        repo = Repository(str(tmp / "ab.db"))
        kb = KnowledgeBase(repo)
        for doc in corpus:
            kb.ingest_text(doc["title"], doc["text"], source=doc["source"],
                           kind=doc.get("kind", "text"), tags=doc.get("tags", []),
                           doc_id=doc.get("doc_id"))
        # Wide retrieval on purpose: a real research library returns far more
        # candidate snippets than a 1,600-token section can hold. With the narrow
        # defaults this corpus returns 1-3 hits and the budget never binds, which
        # would make the comparison vacuous rather than passing.
        params = {"top_k": 12, "min_rel": 0.01, "min_coverage": 0.02,
                  "diversity": 0.0, "ticker_boost": 3.0}

        rows = []
        losses = []
        silent = []
        for item in questions:
            hits = kb.search_with_params(item["query"], params, snippet_chars=SNIPPET_CHARS)
            if not hits:
                rows.append({"id": item["id"], "query": item["query"], "hits": 0, "note": "no retrieval"})
                continue
            full, _ = build(hits, FULL_BUDGET)
            prod, _ = build(hits, PROD_BUDGET)

            expected = item.get("expect_doc")
            # Negative cases ("expect: no_answer") have no expected document by
            # design: the correct behaviour is refusal, so "document not kept" is
            # not a regression and must be excluded from the survival rate.
            if expected is None:
                rows.append({"id": item["id"], "query": item["query"], "hits": len(hits),
                             "negative_case": True,
                             "tokens_full": estimate_tokens(full.text),
                             "tokens_prod": estimate_tokens(prod.text),
                             "inlined_full": full.stats["inlined"], "inlined_prod": prod.stats["inlined"],
                             "spilled_prod": prod.stats["spilled"], "kept": "n/a"})
                continue
            full_state = prod_state = None
            for hit in hits:
                if hit["doc_id"] != expected:
                    continue
                full_state = survived(hit, full)
                prod_state = survived(hit, prod)
            # Every retrieved chunk must stay addressable in the budgeted build.
            missing_ids = [hit["chunk_id"] for hit in hits if hit["chunk_id"] not in prod.text]
            if missing_ids:
                silent.extend(missing_ids)

            kept_full = bool(full_state and (full_state[0] or full_state[1]))
            kept_prod = bool(prod_state and (prod_state[0] or prod_state[1]))
            if kept_full and not kept_prod:
                losses.append(item["id"])

            rows.append({
                "id": item["id"],
                "query": item["query"],
                "hits": len(hits),
                "tokens_full": estimate_tokens(full.text),
                "tokens_prod": estimate_tokens(prod.text),
                "inlined_full": full.stats["inlined"],
                "inlined_prod": prod.stats["inlined"],
                "spilled_prod": prod.stats["spilled"],
                "expected_doc": expected,
                "expected_full": full_state,
                "expected_prod": prod_state,
                "kept": f"{kept_full}->{kept_prod}",
            })

        total_full = sum(r.get("tokens_full", 0) for r in rows)
        total_prod = sum(r.get("tokens_prod", 0) for r in rows)
        positive = [r for r in rows if not r.get("negative_case")]
        negatives = [r for r in rows if r.get("negative_case")]
        kept = sum(1 for r in positive if r.get("kept", "").endswith("True"))
        print(f"{'ID':<5} {'hits':>4} {'full':>7} {'prod':>6} {'内联(全/预算)':>14} {'预期文档保留':>14}")
        for row in rows:
            if "tokens_full" not in row:
                print(f"{row['id']:<5} {row['hits']:>4}   {row.get('note', '')}")
                continue
            print(f"{row['id']:<5} {row['hits']:>4} {row['tokens_full']:>7} {row['tokens_prod']:>6} "
                  f"{row['inlined_full']:>6}/{row['inlined_prod']:<7} {row['kept']:>14}")

        print()
        print(f"语料规模：{len(seeds)} 篇原始 + {len(corpus) - len(seeds)} 篇合成扩展（scale={scale}）")
        print(f"上下文 token：全量 {total_full} → 预算 {total_prod} "
              f"（压缩 {100 - 100 * total_prod / max(total_full, 1):.0f}%）")
        print(f"预期文档保留率：{kept}/{len(positive)}（另有 {len(negatives)} 条负向用例 expect=no_answer，不参与统计）")
        print(f"静默丢失 id：{len(silent)} 个" + (f" {silent[:5]}" if silent else ""))

        out = ROOT / "reports" / "context-ab.json"
        out.write_text(json.dumps({"rows": rows, "summary": {
            "tokens_full": total_full, "tokens_prod": total_prod,
            "expected_doc_kept": kept, "positive_cases": len(positive),
            "negative_cases": len(negatives), "silent_loss": silent, "regressions": losses,
        }}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n-> {out.relative_to(ROOT)}")
        repo.close()

        failed = bool(losses) or bool(silent)
        if failed:
            print(f"A/B 失败：保留率回退 {losses}，静默丢失 {silent[:5]}")
        return 1 if failed else 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
