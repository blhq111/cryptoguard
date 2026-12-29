# CryptoGuard

**Local-first, resumable, auditable multi-agent crypto research & risk-control system — with a read-only local research console.**

Fully offline by default on fictional AUR / HLT fixtures. It does research, backtests and simulations only — **no real trading, transfers, approvals, or contract calls**.

![CryptoGuard overview](docs/screenshots/overview.png)

## Highlights

- **Multi-agent pipeline**: research goal → data collection → due diligence → independent risk review → strategy simulation → red team → automated evaluation → report.
- **Evidence-grounded chat**: answers must carry resolvable citations, and the system refuses when evidence is missing.
- **Local knowledge base (BM25 RAG)** with coverage threshold and asset-code weighting; chat / memory / recursive self-improvement (RSI) are built in.
- **Deterministic rules are the floor, the LLM is the increment**: rule-based risks are always computed; model claims without a valid `evidence_id` are dropped and counted.
- **Auditable execution**: SQLite state, versioned artifacts, checkpoints, human approval, tool audit, event replay, crash recovery, six budget types (steps / wall-clock / tool calls / model calls / tokens / cost), plus a SHA-256 event hash chain and `cryptoguard verify <run_id>` to detect tampering across events, artifacts and report files.
- **Safety kernel**: prompt-injection isolation, secret redaction, hard refusal of real asset operations, `<untrusted_data>` wrapping for external text.
- **Optional zero-key live read-only market data** (`--enable-live-data`): news RSS, Blockchair chain stats, OKX perpetuals + CoinGecko cross-source price check — with source, timestamp, freshness and quality flags; conflicts are surfaced, not averaged. Every live run can be replayed offline (`--live-replay`).
- **Restricted tool-selection loop** (`--agent-loop`): the model may only *propose* tool calls inside a role allowlist; the tool gateway enforces schema, policy, budget and audit.
- **Local research console** (8 views): overview, chat, library, runs, memory, self-improvement, tools & permissions, audit replay.
- **macOS native app**: `scripts/build_macos_app.sh` packages a Swift + WKWebView shell that starts the local service.
- **277 tests** and a **zero-dependency offline gate** (`scripts/check.py`, 17 checks) — reproducible without credentials or a browser.

## Screens

| Risk review | Strategy simulation | Chat with citations |
|---|---|---|
| ![Risk](docs/screenshots/risk.png) | ![Strategy](docs/screenshots/strategy.png) | ![Chat](docs/screenshots/chat.png) |

## Quick start

Requires **Python 3.11+**. The runtime has **zero third-party dependencies**.

```bash
export PYTHONPATH="$PWD/src"
python3 -m cryptoguard demo        # offline research demo; report in reports/
python3 -m cryptoguard serve --open  # local console at http://127.0.0.1:8787
```

Offline gate & tests:

```bash
PYTHONPATH=src python3 scripts/check.py                 # 17-layer zero-dependency gate
python3 -m unittest discover -s tests -v               # 277 tests
PYTHONPATH=src python3 scripts/acceptance.py --offline # delivery acceptance
PYTHONPATH=src python3 -m cryptoguard verify <run_id>  # verify event chain, artifacts & reports
PYTHONPATH=src python3 -m cryptoguard trace <run_id>   # five-level span tree with cost coverage
```

Optional live read-only data (disabled by default):

```bash
PYTHONPATH=src python3 -m cryptoguard demo --enable-live-data
PYTHONPATH=src python3 -m cryptoguard live --limit 5
PYTHONPATH=src python3 -m cryptoguard demo --enable-live-data --live-replay
```

Optional DeepSeek engine (key never committed):

```bash
export DEEPSEEK_API_KEY="sk-..."
python3 -m cryptoguard run --goal "Assess governance, tokenomics and contract risk of fictional AuroraDAO" \
  --model-provider deepseek --model deepseek-flash --enable-live-data --max-cost-cny 2
```

## Architecture

```text
CLI / local console
        │
 Orchestrator (state machine · checkpoints · budgets · approval gate)
        ▼
 DataAgent → DueDiligenceAgent → RiskAgent → StrategyAgent → RedTeamAgent
        │                │
  ToolGateway        Model adapter (DeepSeek / offline Mock)
  (schema · role allowlist · policy · timeout · retry · cache · audit)
        │
 SQLite state + versioned artifacts + event log + reports (Markdown/JSON, SHA-256)
```

## Safety boundaries

- No real trading, transfers, approvals or contract calls — by design and enforced by the safety kernel.
- Fixture data (AUR / HLT) is fictional; live market data is read-only context and clearly separated from fixture data in reports.
- The console binds to `127.0.0.1` only.

## Documentation

- [中文说明](README.zh-CN.md)
- `docs/` — design, PRD, test reports, evaluation reports, live data sources, console design, event integrity (`docs/18-event-integrity.md`), trace hierarchy (`docs/19-trace-hierarchy.md`) and more.

## License

MIT
