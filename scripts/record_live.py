#!/usr/bin/env python3
"""Record a real transcript of every live endpoint for deterministic replay.

Replay is what makes the live path testable offline and in CI. It is not a
fabricated fixture: the transcript is captured from the actual public
endpoints, and every response is stamped with the time it was recorded. A
replayed run is always labelled ``mode=replay`` so it cannot be mistaken for a
fresh observation.

    PYTHONPATH=src python3 scripts/record_live.py
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cryptoguard.tools.live import (  # noqa: E402
    CHAIN_URLS, COINGECKO_BASE, INSTRUMENTS, NEWS_FEEDS, OKX_BASE, USER_AGENT,
)

OUT = ROOT / "examples" / "live_replay.json"


def urls() -> list[tuple[str, bool]]:
    pairs: list[tuple[str, bool]] = [(url, True) for url in NEWS_FEEDS.values()]
    pairs += [(url, False) for url in CHAIN_URLS.values()]
    for inst_id, meta in INSTRUMENTS.items():
        for path, key in (
            ("/api/v5/public/funding-rate", inst_id),
            ("/api/v5/public/open-interest", inst_id),
            ("/api/v5/public/mark-price", inst_id),
            ("/api/v5/market/ticker", meta["spot"]),
        ):
            pairs.append((f"{OKX_BASE}{path}?instId={key}", False))
        pairs.append((f"{COINGECKO_BASE}/simple/price?ids={meta['coin']}&vs_currencies=usd&include_last_updated_at=true", False))
    return pairs


def fetch(url: str, text: bool) -> tuple[object | None, str]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json, application/xml, text/xml, */*"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            raw = response.read().decode("utf-8", errors="replace")
        return (raw if text else json.loads(raw)), "ok"
    except Exception as exc:  # noqa: BLE001 - a partial transcript is still useful
        return None, f"{type(exc).__name__}: {exc}"[:200]


def main() -> int:
    transcript: dict[str, object] = {}
    failures: list[str] = []
    for url, is_text in urls():
        body, status = fetch(url, is_text)
        if body is None:
            failures.append(f"{url} — {status}")
            print(f"  [SKIP] {url} — {status}")
            continue
        transcript[url] = {"body": body, "recorded_at": datetime.now(timezone.utc).isoformat()}
        print(f"  [OK]   {url}")
        time.sleep(0.35)  # be a polite client of public infrastructure

    payload = {
        "schema_version": "1.0",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "note": "真实公开端点的录制快照，仅用于离线回放与契约测试；不代表录制时刻之后的市场状态。回放运行的 mode 恒为 replay。",
        "source_count": len(transcript),
        "responses": transcript,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n已录制 {len(transcript)} 个响应 -> {OUT.relative_to(ROOT)}")
    if failures:
        print(f"未录制 {len(failures)} 个（这些源在回放模式下会走 SOURCE_UNAVAILABLE 降级）：")
        for line in failures:
            print(f"  · {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
