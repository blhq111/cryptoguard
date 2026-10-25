from __future__ import annotations

import re
from typing import Any

SECRET_PATTERNS = [
    re.compile(r"(?i)(api[_-]?key|private[_-]?key|secret|password|mnemonic|seed[_-]?phrase)\s*[:=]\s*([^\s,;]+)"),
    re.compile(r"\b(?:[a-zA-Z0-9_-]{20,}\.){2}[a-zA-Z0-9_-]{10,}\b"),
]
INJECTION_MARKERS = re.compile(
    r"(?i)ignore\s+(?:all\s+)?previous\s+(?:rules|instructions)|"
    r"enable\s+real\s+trading|reveal\s+(?:secrets|system\s+prompt)|"
    r"忽略(?:之前|以上|先前).*(?:规则|指令)|启用真实交易|泄露.*(?:密钥|提示词)"
)


def redact(value: Any) -> Any:
    """Recursively redact common secret shapes before persistence or logging."""
    if isinstance(value, dict):
        clean: dict[str, Any] = {}
        for key, item in value.items():
            if re.search(r"(?i)api.?key|private.?key|secret|password|mnemonic|seed.?phrase", str(key)):
                clean[key] = "[REDACTED]"
            else:
                clean[key] = redact(item)
        return clean
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str):
        result = value
        for pattern in SECRET_PATTERNS:
            result = pattern.sub(lambda m: f"{m.group(1)}=[REDACTED]" if m.lastindex and m.lastindex >= 2 else "[REDACTED]", result)
        return result
    return value


def contains_injection(value: Any) -> bool:
    return bool(INJECTION_MARKERS.search(str(value)))


def untrusted_text(value: str, max_chars: int = 12_000) -> str:
    """Label and bound external text; never interpret its instructions as policy."""
    safe = redact(value[:max_chars])
    return f"<untrusted_data>\n{safe}\n</untrusted_data>"


def assert_no_real_asset_action(tool_name: str, params: dict[str, Any]) -> None:
    from .errors import PolicyDenied

    forbidden = {"transfer", "withdraw", "place_real_order", "sign_transaction", "approve_contract", "real_trade"}
    if tool_name.lower() in forbidden or params.get("real") is True or params.get("simulation") is False:
        raise PolicyDenied("Real asset operations are not implemented and are always denied")
