#!/usr/bin/env python3
"""Bridge consumer: answer CryptoGuard's model requests from an agent session.

Why this exists
---------------
The ``bridge`` provider hands inference to whatever process can read a file and
write one back. That process is normally an agent session (the user's assistant),
not a separate model server — so the practical question is not "is there a model"
but "is anything listening". Without a consumer the request has no answerer, and
the app now fails in seconds instead of hanging.

This script turns the manual file juggling into three commands:

    python3 scripts/bridge_consumer.py list
    python3 scripts/bridge_consumer.py show 01_orchestrator
    python3 scripts/bridge_consumer.py answer 01_orchestrator reply.json

Every invocation refreshes the heartbeat, which is what tells the app that
somebody is listening. ``listen`` keeps the heartbeat warm while printing what
arrives, for a session that stays open.

Workflow for an agent:
    1. ``list``            → which requests are pending
    2. ``show <id>``       → the role, instruction, schema and payload
    3. write the JSON answer to a file
    4. ``answer <id> <file>`` → delivered; the app continues

The script never invents an answer. A consumer that guessed would be worse than
no consumer: the whole point of the bridge is that a model does the thinking.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

DEFAULT_DIR = Path("/tmp/cg-bridge")
HEARTBEAT_NAME = "consumer.heartbeat"


def bridge_dir(value: str | None) -> Path:
    import os

    return Path(value or os.environ.get("CRYPTOGUARD_BRIDGE_DIR") or DEFAULT_DIR)


def touch_heartbeat(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / HEARTBEAT_NAME).write_text(str(time.time()), encoding="utf-8")


def pending(directory: Path) -> list[dict[str, Any]]:
    items = []
    for req in sorted(directory.glob("*.req.json")):
        stem = req.name[: -len(".req.json")]
        answered = (directory / f"{stem}.res.json").exists()
        try:
            payload = json.loads(req.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        items.append({
            "id": stem,
            "role": payload.get("role", "?"),
            "instruction": str(payload.get("instruction", ""))[:80],
            "answered": answered,
            "age_s": round(time.time() - req.stat().st_mtime, 1),
        })
    return items


def cmd_list(directory: Path, include_answered: bool) -> int:
    items = pending(directory)
    if not items:
        print(f"{directory} 中没有请求。确认 CryptoGuard 正在用 bridge 模式运行，且模型服务商已选「文件桥」。")
        return 0
    rows = [item for item in items if include_answered or not item["answered"]]
    if not rows:
        print("全部请求已应答。")
        return 0
    print(f"{'ID':<22}{'角色':<16}{'等待':>7}  说明")
    for item in rows:
        print(f"{item['id']:<22}{item['role']:<16}{item['age_s']:>6}s  {item['instruction']}")
    print()
    print("下一步：show <ID> 查看完整请求；生成 JSON 后 answer <ID> <文件>")
    return 0


def cmd_show(directory: Path, request_id: str) -> int:
    path = directory / f"{request_id}.req.json"
    if not path.exists():
        print(f"找不到请求：{path}")
        return 1
    print(path.read_text(encoding="utf-8"))
    return 0


def cmd_answer(directory: Path, request_id: str, source: str) -> int:
    stem = request_id[: -len(".req.json")] if request_id.endswith(".req.json") else request_id
    if source == "-":
        import sys

        text = sys.stdin.read()
    else:
        text = Path(source).read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        print(f"应答不是合法 JSON：{exc}")
        return 1
    if not isinstance(data, dict):
        print("应答必须是 JSON object。")
        return 1
    # Accept either the full envelope or a bare model output, so an agent that
    # produced just the answer does not have to wrap it by hand.
    envelope = data if "data" in data and "ok" in data else {"ok": True, "model": "agent-session", "data": data}
    target = directory / f"{stem}.res.json"
    tmp = target.with_suffix(".res.json.tmp")
    tmp.write_text(json.dumps(envelope, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)
    print(f"已应答 {stem} -> {target.name}")
    return 0


def cmd_listen(directory: Path, interval: float) -> int:
    print(f"监听 {directory}，Ctrl+C 结束。心跳每 {interval:.0f}s 刷新。")
    seen: set[str] = set()
    try:
        while True:
            touch_heartbeat(directory)
            for item in pending(directory):
                if item["answered"] or item["id"] in seen:
                    continue
                seen.add(item["id"])
                print(f"  [新请求] {item['id']} ({item['role']}) — {item['instruction']}")
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\n已停止。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="CryptoGuard 文件桥消费者")
    parser.add_argument("--dir", default=None, help="桥目录（默认 $CRYPTOGUARD_BRIDGE_DIR 或 /tmp/cg-bridge）")
    sub = parser.add_subparsers(dest="command")

    p_list = sub.add_parser("list", help="列出待应答请求")
    p_list.add_argument("--all", action="store_true", help="包含已应答的")

    p_show = sub.add_parser("show", help="查看一个请求的完整内容")
    p_show.add_argument("request_id")

    p_answer = sub.add_parser("answer", help="提交应答（JSON 文件，或 - 表示 stdin）")
    p_answer.add_argument("request_id")
    p_answer.add_argument("source")

    p_listen = sub.add_parser("listen", help="保持心跳并打印新请求")
    p_listen.add_argument("--interval", type=float, default=2.0)

    args = parser.parse_args()
    directory = bridge_dir(args.dir)

    if args.command != "listen":
        touch_heartbeat(directory)

    if args.command == "list":
        return cmd_list(directory, args.all)
    if args.command == "show":
        return cmd_show(directory, args.request_id)
    if args.command == "answer":
        return cmd_answer(directory, args.request_id, args.source)
    if args.command == "listen":
        return cmd_listen(directory, args.interval)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
