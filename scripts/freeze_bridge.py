#!/usr/bin/env python3
"""Freeze a bridge session into a replayable transcript.

A live bridge session leaves ``<seq>_<role>.req.json`` / ``.res.json`` pairs in the
bridge directory. This script consolidates them into one fixture so the exact same
run can be reproduced offline, byte-for-byte, by setting
``CRYPTOGUARD_BRIDGE_REPLAY``.

Why freeze instead of just keeping the pairs: a fixture must be one reviewable
file with provenance, not a directory whose contents depend on run order.

Usage:
    python3 scripts/freeze_bridge.py --dir /tmp/cg-bridge --out examples/bridge_transcript.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


# A recording may predate the stage table, or come from a planner that echoed an
# older schema. Renaming silently would be tampering; renaming with a recorded
# reason is a migration. Anything unrecognised is left alone so the replay fails
# loudly instead of pretending the plan was valid.
LEGACY_STAGE_ALIASES = {"report": "reporting"}


def _normalise_plan(data: dict) -> tuple[dict, list[dict]]:
    steps = data.get("steps")
    if not isinstance(steps, list):
        return data, []
    migrated, notes = [], []
    for step in steps:
        alias = LEGACY_STAGE_ALIASES.get(step)
        if alias:
            notes.append({"from": step, "to": alias, "reason": "legacy stage name"})
            migrated.append(alias)
        else:
            migrated.append(step)
    if not notes:
        return data, []
    return {**data, "steps": migrated}, notes


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", default="/tmp/cg-bridge")
    parser.add_argument("--out", default="examples/bridge_transcript.json")
    parser.add_argument("--model", default="deepseek-v4.1-flash")
    args = parser.parse_args()

    directory = Path(args.dir)
    requests = sorted(directory.glob("*.req.json"))
    if not requests:
        raise SystemExit(f"no .req.json in {directory}")

    exchanges = []
    for req_path in requests:
        stem = req_path.name[: -len(".req.json")]
        res_path = directory / f"{stem}.res.json"
        if not res_path.exists():
            raise SystemExit(f"unanswered request: {req_path.name}; a partial session cannot be frozen")
        request = json.loads(req_path.read_text(encoding="utf-8"))
        response = json.loads(res_path.read_text(encoding="utf-8"))
        if not response.get("ok") or not isinstance(response.get("data"), dict):
            raise SystemExit(f"bad response for {stem}: {response}")
        data = response["data"]
        migrations = []
        if request["role"] == "orchestrator":
            data, migrations = _normalise_plan(data)

        exchanges.append(
            {
                "seq": request["seq"],
                "role": request["role"],
                "instruction": request["instruction"],
                "schema_hint": request.get("schema_hint"),
                "data": data,
                "fixture_migrations": migrations,
            }
        )

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            {
                "model": args.model,
                "note": "Recorded from a live WorkBuddy bridge session; replays deterministically. "
                        "Any fixture_migrations are stage-name renames applied at freeze time.",
                "exchanges": exchanges,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"frozen {len(exchanges)} exchange(s) -> {out}")
    for item in exchanges:
        suffix = f" migrations={item['fixture_migrations']}" if item.get("fixture_migrations") else ""
        print(f"  #{item['seq']:02d} {item['role']:<14} keys={sorted(item['data'])}{suffix}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
