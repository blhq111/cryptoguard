"""Model provider that hands inference to an external operator over a file bridge.

Why this exists
---------------
The only reliable channel to a hosted model in this environment is the agent
session itself; there is no HTTP endpoint a local process can call, and shipping
a key would contradict the project's offline-first guarantee. So the model call
is treated as a *queued request* instead of an HTTP round-trip:

    agent  --writes-->  <seq>_<role>.req.json
           <--reads---   <seq>_<role>.res.json   (written by the operator)

The operator is a WorkBuddy agent call with ``model=<id>``. That keeps the
process boundary honest (this repo never pretends to have credentials) and makes
every exchange a file, which is auditable and replayable.

Two modes, one contract
-----------------------
* **live**   – wait for the operator to answer, with a bounded timeout.
* **replay** – answer from a recorded transcript, so the whole end-to-end flow is
  reproducible in CI without a model. Replay never invents content: it only
  returns what was recorded, and fails loudly on a cache miss.

A timeout is *not* an exception to swallow: it surfaces as ``degraded=True`` so
the agent falls back to deterministic rules and labels the result. Silently
returning an empty answer here would look like model agreement, which is the
failure mode this project spends most of its design effort avoiding.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import SourceUnavailable

DEFAULT_DIR = Path(os.environ.get("CRYPTOGUARD_BRIDGE_DIR", "/tmp/cg-bridge"))
DEFAULT_TIMEOUT = float(os.environ.get("CRYPTOGUARD_BRIDGE_TIMEOUT", "180"))
# A consumer writes a heartbeat while it is listening. Without one, waiting the
# full timeout is pure dead time for the user: the request cannot be answered.
HEARTBEAT_NAME = "consumer.heartbeat"
HEARTBEAT_FRESH_SECONDS = 15.0
FASTFAIL_SECONDS = float(os.environ.get("CRYPTOGUARD_BRIDGE_FASTFAIL", "6"))


def consumer_alive(directory: Path) -> bool:
    """True when a bridge consumer has written a heartbeat recently."""
    beat = Path(directory) / HEARTBEAT_NAME
    try:
        return (time.time() - beat.stat().st_mtime) < HEARTBEAT_FRESH_SECONDS
    except OSError:
        return False


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _read(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


@dataclass
class BridgeModel:
    """File-bridge provider. ``role`` + call order is the replay key."""

    directory: Path = field(default_factory=lambda: DEFAULT_DIR)
    timeout_seconds: float = DEFAULT_TIMEOUT
    replay_path: Path | None = None
    label: str = "workbuddy-bridge"
    estimated_cost_cny: float = 0.0
    name: str = "bridge"
    model_name: str = ""

    def __post_init__(self) -> None:
        self.directory = Path(self.directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.model_name = self.label
        self._sequence = 0
        self._transcript: list[dict[str, Any]] = []
        self._recorded: list[dict[str, Any]] = []
        if self.replay_path:
            payload = _read(Path(self.replay_path)) or {}
            self._recorded = payload.get("exchanges", [])
        self.transcript_path = self.directory / f"transcript-{uuid.uuid4().hex[:8]}.json"

    # ------------------------------------------------------------------ model
    def complete_json(self, role: str, instruction: str, payload: dict[str, Any], schema_hint: str | None = None) -> Any:
        from .model import ModelReply

        self._sequence += 1
        seq = self._sequence
        request = {
            "id": f"{seq:02d}-{role}",
            "seq": seq,
            "role": role,
            "instruction": instruction,
            "schema_hint": schema_hint,
            "payload": payload,
            "created_at": time.time(),
        }
        started = time.perf_counter()

        if self.replay_path is not None:
            data, note = self._replay(seq, role)
            degraded = data is None
            if degraded:
                data = {}
            reply = ModelReply(
                data=data, provider="bridge-replay", model=self.label,
                degraded=degraded, note=note, latency_ms=(time.perf_counter() - started) * 1000,
            )
            self._log(request, reply, degraded)
            return reply

        req_path = self.directory / f"{seq:02d}_{role}.req.json"
        res_path = self.directory / f"{seq:02d}_{role}.res.json"
        _atomic_write(req_path, request)

        deadline = time.time() + self.timeout_seconds
        response: dict[str, Any] | None = None
        grace = time.time() + FASTFAIL_SECONDS
        while time.time() < deadline:
            response = _read(res_path)
            if response is not None:
                break
            # Nobody is listening: fail in seconds with an actionable message
            # instead of holding the UI for the full timeout and then pretending
            # it was a provider hiccup.
            if time.time() > grace and not consumer_alive(self.directory):
                note = (
                    f"文件桥没有消费者在监听（{req_path.name}）。"
                    "请在 WorkBuddy/Agent 会话中运行 scripts/bridge_consumer.py，"
                    "或改用「DeepSeek / OpenAI 兼容」服务商。"
                )
                reply = ModelReply(
                    data={}, provider="bridge", model=self.label, degraded=True, note=note,
                    latency_ms=(time.perf_counter() - started) * 1000,
                )
                self._log(request, reply, True)
                return reply
            time.sleep(0.2)

        if response is None:
            note = f"bridge timeout after {self.timeout_seconds:.0f}s on {role}; falling back to deterministic rules"
            reply = ModelReply(
                data={}, provider="bridge", model=self.label, degraded=True, note=note,
                latency_ms=(time.perf_counter() - started) * 1000,
            )
            self._log(request, reply, True)
            return reply

        if not response.get("ok", False):
            raise SourceUnavailable(f"bridge operator rejected {role}: {response.get('error') or response}")

        data = response.get("data")
        if not isinstance(data, dict):
            raise SourceUnavailable(f"bridge operator returned non-object for {role}: {str(data)[:200]}")

        reply = ModelReply(
            data=data, provider="bridge", model=str(response.get("model") or self.label),
            degraded=False, note=str(response.get("note") or ""),
            latency_ms=(time.perf_counter() - started) * 1000,
        )
        self._log(request, reply, False)
        return reply

    # ---------------------------------------------------------------- helpers
    def _replay(self, seq: int, role: str) -> tuple[dict[str, Any] | None, str]:
        for item in self._recorded:
            if item.get("seq") == seq and item.get("role") == role:
                return item.get("data") or {}, f"replayed from {self.replay_path}"
        return None, f"replay miss for #{seq} {role}; recorded {len(self._recorded)} exchange(s)"

    def _log(self, request: dict[str, Any], reply: Any, degraded: bool) -> None:
        self._transcript.append(
            {
                "seq": request["seq"],
                "role": request["role"],
                "instruction": request["instruction"],
                "schema_hint": request.get("schema_hint"),
                # ``data`` is what makes replay possible. Recording only the key
                # names produced a transcript that could describe a run but not
                # reproduce it, which is the difference between a log and a fixture.
                "data": reply.data,
                "payload_keys": sorted(request["payload"]),
                "payload_chars": len(json.dumps(request["payload"], ensure_ascii=False)),
                "reply_keys": sorted(reply.data),
                "degraded": degraded,
                "note": reply.note,
                "latency_ms": round(reply.latency_ms, 1),
                "at": time.time(),
            }
        )
        _atomic_write(self.transcript_path, {"model": self.label, "exchanges": self._transcript})

    def save_transcript(self, path: str | Path) -> Path:
        """Freeze the run's exchanges so the same flow can be replayed in CI."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(target, {"model": self.label, "exchanges": self._transcript})
        return target
