#!/usr/bin/env python3
"""One command, whole-system acceptance.

Why a single runner: problems were being found one at a time, in whatever order
they happened to surface. A delivery baseline needs a fixed, repeatable list that
either passes or does not — the same list every time, covering every layer:

  L1  unit tests                  logic and invariants
  L2  CLI end-to-end              approval gate, crash recovery, security
  L3  HTTP API                    contract, negatives, file output
  L4  bridge replay               degradation paths (offline)
  L5  browser acceptance          every view, every dialog, every input field
  L6  live chat semantics         a real model answers outside the knowledge base

L6 costs a fraction of a cent and only runs when a provider is configured; it is
the one check that proves the "only searches, never uses the model" complaint is
actually gone, so it is worth the money and is reported with its cost.

Usage:
    PYTHONPATH=src python3 scripts/acceptance.py             # all available layers
    PYTHONPATH=src python3 scripts/acceptance.py --offline   # no model config, no live calls
    PYTHONPATH=src python3 scripts/acceptance.py --require-live  # SKIP becomes FAIL

A missing browser binary or an absent API key is a property of the *machine*,
not a defect in the product. Recording it as FAIL made the acceptance run
irreproducible: the same commit passed on a configured laptop and failed on a
clean one. The runner therefore keeps three states. SKIP never counts as PASS,
is always printed, is always written to the JSON, and can be promoted to FAIL
with --require-live for a pre-delivery gate.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
RESULTS: list[dict] = []

PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"


def record(layer: str, name: str, ok: bool | str, detail: str = "") -> None:
    """``ok`` accepts a bool for the historical call sites, or an explicit state.

    Three states, not two: ``passed`` means "nothing failed", while
    ``fully_verified`` means "nothing failed and nothing was skipped". Collapsing
    the two is how a clean offline machine used to look like a broken build.
    """
    if isinstance(ok, str):
        status = ok.upper()
        if status not in (PASS, FAIL, SKIP):
            raise ValueError(f"Unknown acceptance status: {ok}")
    else:
        status = PASS if ok else FAIL
    RESULTS.append({"layer": layer, "name": name, "status": status, "ok": status == PASS, "detail": detail})
    print(f"  [{status}] {layer} · {name}" + (f" — {detail}" if detail else ""))


def skip(layer: str, name: str, detail: str) -> None:
    record(layer, name, SKIP, detail)


def summarise(require_live: bool = False) -> dict:
    """Pure function so the state semantics can be unit-tested without a server."""
    results = [dict(item) for item in RESULTS]
    if require_live:
        for item in results:
            if item["status"] == SKIP:
                item["status"] = FAIL
                item["ok"] = False
                item["detail"] += "（--require-live 将 SKIP 提升为 FAIL）"
    failed = [item for item in results if item["status"] == FAIL]
    skipped = [item for item in results if item["status"] == SKIP]
    return {
        "results": results,
        "passed": not failed,
        "fully_verified": not failed and not skipped,
        "failed": failed,
        "skipped": skipped,
    }


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def run(cmd: list[str], cwd: Path = ROOT, timeout: int = 900) -> tuple[int, str]:
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def http_json(url: str, payload: dict | None = None, timeout: float = 60.0):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"},
                                 method="POST" if data else "GET")
    with OPENER.open(req, timeout=timeout) as response:
        return json.loads(response.read().decode())


# ---------------------------------------------------------------- L1..L4
def layer_unit() -> None:
    code, out = run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q"])
    match = re.search(r"Ran (\d+) tests", out)
    count = match.group(1) if match else "?"
    record("L1", "单元测试", code == 0, f"{count} 项" + ("" if code == 0 else " 有失败"))


def layer_scripts() -> None:
    for layer, script, label in (
        ("L2", "scripts/e2e_cli.py", "CLI 端到端"),
        ("L3", "scripts/e2e_api.py", "HTTP API"),
        ("L4", "scripts/e2e_bridge.py", "桥接降级"),
    ):
        code, out = run([sys.executable, script])
        tail = [line for line in out.strip().splitlines() if "passed" in line]
        record(layer, label, code == 0, tail[-1] if tail else out.strip().splitlines()[-1:] or "")


# ------------------------------------------------------------------- L5
def layer_browser(port: int) -> None:
    if not shutil_which("agent-browser"):
        skip("L5", "浏览器验收", "本机未安装 agent-browser，界面层未验证")
        return
    url = f"http://127.0.0.1:{port}/?selftest=1"
    run(["agent-browser", "open", url], timeout=120)
    deadline = time.time() + 90
    text = ""
    while time.time() < deadline:
        code, text = run(["agent-browser", "read"], timeout=60)
        if "SELFTEST-PASS" in text or "SELFTEST-FAIL" in text:
            break
        time.sleep(2)
    steps = re.findall(r'"name":\s*"([^"]+)",\s*"ok":\s*(true|false)', text)
    if not steps:
        record("L5", "浏览器验收", False, "未能读取自测结果（页面可能未加载完或脚本报错）")
        return
    failed = [name for name, ok in steps if ok == "false"]
    # Judge by the step list, not by the page title: `read` returns rendered text
    # and the <title> is not part of it, which made a fully green run look failed.
    detail = f"{len(steps)} 项" + (f"；失败：{', '.join(failed)}" if failed else "，全部通过")
    record("L5", "浏览器验收", not failed, detail)


def layer_browser_chat(port: int) -> None:
    """Drive the real composer: click, type, Enter — then confirm via the API.

    The unit tests prove the service returns a model answer, and the self-test
    proves the fields survive clicks. Neither proves the two are wired together in
    the browser. This is the exact flow that was broken (clicking the box
    re-rendered the page), so it gets its own check rather than being assumed.
    """
    if not shutil_which("agent-browser"):
        skip("L5", "界面完整对话", "本机未安装 agent-browser，真实击键路径未验证")
        return
    base = f"http://127.0.0.1:{port}"
    try:
        before = {item["session_id"] for item in http_json(f"{base}/api/chat/sessions")["sessions"]}
    except Exception as exc:  # noqa: BLE001
        record("L5", "界面完整对话", False, f"读取会话失败：{exc}")
        return

    run(["agent-browser", "open", f"{base}/#/chat"], timeout=120)
    time.sleep(3)
    run(["agent-browser", "click", '[data-act="cg-new-session"]'], timeout=60)
    time.sleep(2)
    run(["agent-browser", "click", "#chat-input"], timeout=60)
    time.sleep(1)
    question = "界面验收：AUR 下一次解锁占流通量多少"
    run(["agent-browser", "keyboard", "type", question], timeout=60)
    time.sleep(1)
    run(["agent-browser", "press", "Enter"], timeout=60)

    answer = ""
    history: dict = {}
    for _ in range(30):
        time.sleep(2)
        try:
            sessions = http_json(f"{base}/api/chat/sessions")["sessions"]
        except Exception:  # noqa: BLE001
            continue
        fresh = [item for item in sessions if item["session_id"] not in before]
        if not fresh:
            continue
        history = http_json(f"{base}/api/chat/sessions/{fresh[0]['session_id']}")
        replies = [m for m in history.get("messages", []) if m["role"] == "assistant"]
        if replies:
            answer = replies[-1]
            break

    if not answer:
        record("L5", "界面完整对话", False, "发送后未取得助手回复")
        return
    meta = answer.get("meta", {})
    # Verify the exact text reached the backend instead of scraping the textarea:
    # `read` returns rendered text without field values, so a DOM check would report
    # a false failure even when the message was delivered.
    user_texts = [m.get("content", "") for m in history.get("messages", []) if m["role"] == "user"]
    delivered = any(question in text for text in user_texts)
    ok = delivered and len(answer.get("content", "")) > 10
    detail = (f"原文送达={delivered} mode={meta.get('mode')} provider={meta.get('provider')} "
              f"回答 {len(answer.get('content', ''))} 字")
    record("L5", "界面完整对话", ok, detail)


def shutil_which(name: str) -> bool:
    for path in os.environ.get("PATH", "").split(os.pathsep):
        candidate = Path(path) / name
        if candidate.exists() and os.access(candidate, os.X_OK):
            return True
    return False


# ------------------------------------------------------------------- L6
def layer_live_chat(port: int, offline: bool = False) -> None:
    """Live-model checks. Absence of a credential is SKIP, never FAIL.

    The case list is defined before any early return so the acceptance manifest
    keeps the same shape on every machine; only the states differ.
    """
    base = f"http://127.0.0.1:{port}"
    cases = [
        ("知识库内问题", "AUR 下一次解锁占流通量多少", True),
        ("知识库外问题", "以太坊合并后采用什么共识机制", False),
    ]
    if offline:
        for label, _, _ in cases:
            skip("L6", label, "--offline：不注入模型配置、不发起真实模型请求")
        return
    try:
        status = http_json(f"{base}/api/model")
    except Exception as exc:  # noqa: BLE001
        for label, _, _ in cases:
            record("L6", label, False, f"读取模型配置失败：{type(exc).__name__}: {exc}")
        return
    if status.get("provider") in (None, "none") or not status.get("usable"):
        for label, _, _ in cases:
            skip("L6", label, "未配置可用模型；离线交付不依赖此层")
        return

    session = http_json(f"{base}/api/chat/sessions", {})["session"]["session_id"]
    for label, question, expect_citation in cases:
        try:
            result = http_json(f"{base}/api/chat/sessions/{session}/messages", {"text": question}, timeout=120)
        except Exception as exc:  # noqa: BLE001
            record("L6", label, False, f"请求失败：{type(exc).__name__}")
            continue
        mode = result.get("mode")
        meta = result.get("message", {}).get("meta", {})
        citations = result.get("message", {}).get("citations", [])
        ok = mode == "llm" and not meta.get("degraded")
        detail = f"mode={mode} provider={meta.get('provider')} 引用={len(citations)}"
        if expect_citation and not citations:
            ok = False
            detail += "（知识库内问题应有引用）"
        if not expect_citation and not meta.get("ungrounded"):
            # Outside the KB the answer must be labelled as not sourced, otherwise
            # an invented citation would look like evidence.
            ok = False
            detail += "（应标记 ungrounded）"
        record("L6", label, ok, detail)


# ------------------------------------------------------------------ main
def _seed_model_config(target: Path) -> None:
    """Copy the saved model configuration into the throwaway database.

    The acceptance run must exercise the *same* provider the user configured, but
    it must not write into their real database. Secrets live in the Keychain keyed
    by provider, so copying the settings rows is enough — nothing secret is copied
    into a file.
    """
    source = ROOT / "data" / "cryptoguard.db"
    if not source.exists():
        return
    sys.path.insert(0, str(ROOT / "src"))
    from cryptoguard.storage import Repository

    reader = Repository(str(source))
    try:
        config = reader.setting("model.config")
        profiles = reader.setting("model.profiles")
    finally:
        reader.close()
    if not config:
        return
    writer = Repository(str(target))
    try:
        writer.set_setting("model.config", config)
        if profiles:
            writer.set_setting("model.profiles", profiles)
    finally:
        writer.close()


def _seed_demo_run(db: Path) -> None:
    """Create one completed run so the UI layers have real data to render.

    Without it the run list is empty and "click a run / open its workspace" cannot
    be verified — the check would fail for lack of fixtures rather than for a
    product defect, which is a false negative.
    """
    code, out = run([sys.executable, "-m", "cryptoguard", "demo", "--db", str(db)])
    if code != 0:
        print(f"  [warn] 预置运行失败：{out.strip()[-200:]}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-ui", action="store_true", help="跳过浏览器层（记为 SKIP）")
    parser.add_argument("--skip-live", action="store_true", help="跳过真实模型层（记为 SKIP）")
    parser.add_argument("--skip-scripts", action="store_true", help="跳过 L2/L3/L4 脚本层（记为 SKIP）")
    parser.add_argument("--offline", action="store_true",
                        help="完全离线：不注入模型配置、不发起真实模型请求")
    parser.add_argument("--require-live", action="store_true",
                        help="交付前门禁：任何 SKIP 提升为 FAIL")
    args = parser.parse_args()

    port = free_port()
    db = ROOT / "data" / "acceptance.db"
    for suffix in ("", "-wal", "-shm"):
        target = Path(str(db) + suffix)
        if target.exists():
            target.unlink()

    # Offline means offline: do not copy the user's provider config (and therefore
    # do not risk spending their credential) into the throwaway database.
    if not args.offline and not args.skip_live:
        _seed_model_config(db)
    _seed_demo_run(db)

    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    server = subprocess.Popen(
        [sys.executable, "-m", "cryptoguard", "serve", "--port", str(port), "--db", str(db)],
        cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(60):
            try:
                http_json(f"http://127.0.0.1:{port}/api/health", timeout=2)
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.5)

        print("=" * 64)
        print(f"CryptoGuard 验收{'（离线模式）' if args.offline else ''}")
        print("=" * 64)
        layer_unit()
        if args.skip_scripts:
            for layer, label in (("L2", "CLI 端到端"), ("L3", "HTTP API"), ("L4", "桥接降级")):
                skip(layer, label, "--skip-scripts：本层未执行")
        else:
            layer_scripts()
        if args.skip_ui:
            skip("L5", "浏览器验收", "--skip-ui：本层未执行")
            skip("L5", "界面完整对话", "--skip-ui：本层未执行")
        else:
            layer_browser(port)
            layer_browser_chat(port)
        layer_live_chat(port, offline=args.offline or args.skip_live)
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()

    summary = summarise(require_live=args.require_live)
    passed_count = sum(1 for item in summary["results"] if item["status"] == PASS)
    print("-" * 64)
    print(f"合计 {len(summary['results'])} 项：通过 {passed_count}，"
          f"失败 {len(summary['failed'])}，跳过 {len(summary['skipped'])}")
    for item in summary["failed"]:
        print(f"  失败：{item['layer']} · {item['name']} — {item['detail']}")
    for item in summary["skipped"]:
        print(f"  跳过：{item['layer']} · {item['name']} — {item['detail']}")
    print(f"passed={summary['passed']}  fully_verified={summary['fully_verified']}")

    out = ROOT / "reports" / "acceptance.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps({**summary, "mode": "offline" if args.offline else "standard",
                    "require_live": args.require_live}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"结果已写入 {out.relative_to(ROOT)}")
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
