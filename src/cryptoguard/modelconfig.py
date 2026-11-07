"""Model provider configuration, stored locally and never echoed back.

Why a module instead of environment variables
---------------------------------------------
Until now the provider was decided by ``DEEPSEEK_API_KEY`` being present and the
model by ``DEEPSEEK_MODEL``. That is fine for a CLI and wrong for an app: the user
cannot see what is configured, cannot change it, and "not configured" presents
itself as an error banner rather than a setting.

Design rules
------------
1. **The key never round-trips to the UI.** ``status()`` reports whether a key
   exists and where it came from, never its value.
2. **The key does not live in SQLite.** It goes to the macOS Keychain. If the
   Keychain is unavailable, it falls back to a ``0600`` file and the UI says so,
   because a silent downgrade of secret storage is worse than a visible one.
3. **"No model" is a valid state, not a failure.** ``provider="none"`` means chat
   answers extractively; the UI presents it as a mode, not an error.
4. **A provider is only usable if a probe says so.** Saving a config does not
   claim it works; ``probe()`` makes a real request and reports what happened.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .errors import ValidationError

SETTINGS_KEY = "model.config"
PROFILES_KEY = "model.profiles"
KEYCHAIN_SERVICE = "cryptoguard"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

PROVIDER_PRESETS: dict[str, dict[str, Any]] = {
    "none": {
        "label": "不启用模型（检索摘要）",
        "base_url": "",
        "model": "",
        "needs_key": False,
        "note": "回答直接引用知识库原文，不做归纳；零成本、可离线。",
    },
    "deepseek": {
        "label": "DeepSeek 官方 API",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-flash",
        "needs_key": True,
        "note": "需要 DeepSeek API Key；按输入/输出 token 计费。",
    },
    "openai-compatible": {
        "label": "OpenAI 兼容端点",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "",
        "needs_key": True,
        "note": "任意 OpenAI 兼容服务（Ollama、vLLM、LM Studio、云厂商网关）。",
    },
}

# Provider ids that produce real generated text.
#
# ``mock`` is not selectable here either: in chat it would produce canned text
# unrelated to the evidence, so selecting it would change nothing and explain
# nothing. It remains available as a workflow provider for regression runs.
#
# ``workbuddy`` is also not selectable: the app exposes no model API to other
# processes, so a user picking it would have an endpoint to fill in and nothing to
# put there. Anyone who does obtain a compatible endpoint uses
# ``openai-compatible``, which is the same protocol without the false promise.
#
# ``bridge`` (file-bridge inference) is deliberately NOT a selectable provider.
# It only works while an agent session is answering requests, which makes it a
# trap for a standalone user: they pick it, and every call waits for a consumer
# that is not running. The implementation stays for automated replay tests
# (``scripts/e2e_bridge.py``), but the product does not offer it.
GENERATIVE = ("deepseek", "openai-compatible")


@dataclass
class ModelSettings:
    provider: str = "none"
    base_url: str = ""
    model: str = ""
    estimated_cost_cny: float = 0.02
    key_ref: str = ""
    key_store: str = "none"  # keychain | file | env | none
    updated_at: str = ""

    def to_public(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("key_ref", None)
        return data


# --------------------------------------------------------------------- storage
def _secrets_file(root: Path) -> Path:
    return root / "secrets.json"


def _backend() -> str:
    """Which secret store to use.

    ``auto`` (default) prefers the Keychain and falls back to a 0600 file.
    ``file`` forces the file store, which is what tests use: a test that writes to
    the user's real Keychain is not hermetic and leaves credentials behind.
    """
    return (os.environ.get("CRYPTOGUARD_SECRET_BACKEND") or "auto").strip().lower()


def _keychain_available() -> bool:
    if _backend() == "file":
        return False
    return bool(shutil.which("security"))


def _keychain_put(account: str, secret: str) -> bool:
    if not _keychain_available():
        return False
    try:
        subprocess.run(
            ["security", "add-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account, "-w", secret, "-U"],
            check=True, capture_output=True, timeout=10,
        )
        return True
    except (subprocess.SubprocessError, OSError):
        return False


def _keychain_get(account: str) -> str | None:
    if not _keychain_available():
        return None
    try:
        result = subprocess.run(
            ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account, "-w"],
            check=True, capture_output=True, text=True, timeout=10,
        )
        return result.stdout.strip() or None
    except (subprocess.SubprocessError, OSError):
        return None


def _keychain_delete(account: str) -> None:
    if not _keychain_available():
        return
    try:
        subprocess.run(
            ["security", "delete-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account],
            check=False, capture_output=True, timeout=10,
        )
    except (subprocess.SubprocessError, OSError):
        pass


def _file_put(root: Path, account: str, secret: str) -> bool:
    path = _secrets_file(root)
    data: dict[str, str] = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
    data[account] = secret
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    return True


def _file_get(root: Path, account: str) -> str | None:
    path = _secrets_file(root)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8")).get(account)
    except json.JSONDecodeError:
        return None


def _file_delete(root: Path, account: str) -> None:
    path = _secrets_file(root)
    if not path.exists():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return
    if data.pop(account, None) is not None:
        path.write_text(json.dumps(data), encoding="utf-8")


def store_secret(root: Path, account: str, secret: str) -> str:
    """Persist a secret, preferring the Keychain. Returns where it landed."""
    if _keychain_put(account, secret):
        return "keychain"
    _file_put(root, account, secret)
    return "file"


def read_secret(root: Path, account: str) -> str | None:
    if _backend() == "file":
        return _file_get(root, account)
    return _keychain_get(account) or _file_get(root, account)


def delete_secret(root: Path, account: str) -> None:
    if _backend() != "file":
        _keychain_delete(account)
    _file_delete(root, account)


# ---------------------------------------------------------------------- config
def load(repo: Any, root: Path) -> ModelSettings:
    raw = repo.setting(SETTINGS_KEY) or {}
    if not isinstance(raw, dict):
        raw = {}
    settings = ModelSettings()
    for key in ("provider", "base_url", "model", "key_store", "updated_at"):
        if raw.get(key):
            setattr(settings, key, str(raw[key]))
    if raw.get("estimated_cost_cny") is not None:
        try:
            settings.estimated_cost_cny = float(raw["estimated_cost_cny"])
        except (TypeError, ValueError):
            pass
    if settings.provider not in PROVIDER_PRESETS:
        settings.provider = "none"
    settings.key_ref = f"{settings.provider}:default"
    if not raw:
        settings.updated_at = ""
    return settings


def save(repo: Any, root: Path, provider: str, base_url: str = "", model: str = "",
         estimated_cost_cny: float = 0.02, api_key: str | None = None) -> ModelSettings:
    if provider not in PROVIDER_PRESETS:
        raise ValidationError(f"未知的服务商：{provider}")
    preset = PROVIDER_PRESETS[provider]
    previous = load(repo, root)
    settings = ModelSettings(
        provider=provider,
        base_url=(base_url or preset["base_url"]).strip(),
        model=(model or preset["model"]).strip(),
        estimated_cost_cny=max(0.0, float(estimated_cost_cny or 0.0)),
        key_ref=f"{provider}:default",
        key_store="none",
    )
    if preset["needs_key"] and not settings.base_url and provider != "workbuddy":
        raise ValidationError("该服务商需要填写 API 端点")
    if api_key:
        settings.key_store = store_secret(root, settings.key_ref, api_key.strip())
    elif read_secret(root, settings.key_ref):
        settings.key_store = "keychain" if _keychain_available() else "file"
    else:
        env_key = _env_key_for(provider)
        settings.key_store = "env" if env_key else "none"
    if provider == "none":
        # Switching to "no model" is a *switch*, not a purge: the profile and its
        # secret stay so the user can switch back with one click. Deleting on the
        # way out looks safe but silently destroys a credential the user still
        # expects to use — the opposite of the earlier bug, same class of mistake.
        # Purging is explicit: see ``remove_profile``.
        settings.key_store = "none"
        if previous.provider != "none":
            settings.key_store = "none"
    from .models import utc_now

    settings.updated_at = utc_now()
    payload = asdict(settings)
    payload.pop("key_ref", None)
    repo.set_setting(SETTINGS_KEY, payload)
    _save_profile(repo, settings)
    return settings


def _env_key_for(provider: str) -> str | None:
    if provider == "deepseek":
        return os.environ.get("DEEPSEEK_API_KEY") or os.environ.get("CRYPTOGUARD_DEEPSEEK_API_KEY")
    if provider in ("openai-compatible", "workbuddy"):
        return os.environ.get("CRYPTOGUARD_API_KEY") or os.environ.get("OPENAI_API_KEY")
    return None


def api_key_for(settings: ModelSettings, root: Path) -> str | None:
    """Stored secret first, environment second. The environment is a fallback for
    headless use, not a second source of truth."""
    stored = read_secret(root, settings.key_ref) if settings.key_ref else None
    return stored or _env_key_for(settings.provider)


def profiles(repo: Any) -> dict[str, dict[str, Any]]:
    """Per-provider saved endpoints.

    Switching provider without this would lose a custom base_url: save() fills in
    the preset default, so an OpenAI-compatible endpoint the user typed is gone the
    moment they switch to DeepSeek and back. Keeping one profile per provider makes
    switching a restore rather than a reset.
    """
    raw = repo.setting(PROFILES_KEY) or {}
    if not isinstance(raw, dict):
        return {}
    return {key: value for key, value in raw.items() if isinstance(value, dict)}


def _save_profile(repo: Any, settings: ModelSettings) -> None:
    if settings.provider == "none":
        return
    data = profiles(repo)
    data[settings.provider] = {
        "base_url": settings.base_url,
        "model": settings.model,
        "estimated_cost_cny": settings.estimated_cost_cny,
        "updated_at": settings.updated_at,
    }
    repo.set_setting(PROFILES_KEY, data)


def switch(repo: Any, root: Path, provider: str) -> ModelSettings:
    """Switch to a provider that already has a saved profile."""
    if provider not in PROVIDER_PRESETS:
        raise ValidationError(f"未知的服务商：{provider}")
    if provider == "none":
        return save(repo, root, provider="none")
    profile = profiles(repo).get(provider)
    if not profile:
        raise ValidationError(f"{PROVIDER_PRESETS[provider]['label']} 还没有保存过配置")
    return save(
        repo, root,
        provider=provider,
        base_url=str(profile.get("base_url") or ""),
        model=str(profile.get("model") or ""),
        estimated_cost_cny=float(profile.get("estimated_cost_cny") or 0.0),
        api_key=None,  # keep whatever secret is already stored for this provider
    )


def remove_profile(repo: Any, root: Path, provider: str) -> bool:
    """Forget a provider's endpoint *and* its stored secret.

    Separate from switching so that "不要用这个了" and "把这个配置删掉" are two
    different, unambiguous actions. Switching must never destroy a credential;
    deleting must never leave one behind.
    """
    if provider not in PROVIDER_PRESETS or provider == "none":
        raise ValidationError(f"不能删除该服务商的配置：{provider}")
    data = profiles(repo)
    existed = provider in data
    data.pop(provider, None)
    repo.set_setting(PROFILES_KEY, data)
    delete_secret(root, f"{provider}:default")
    if load(repo, root).provider == provider:
        save(repo, root, provider="none")
    return existed


def status(repo: Any, root: Path) -> dict[str, Any]:
    settings = load(repo, root)
    preset = PROVIDER_PRESETS[settings.provider]
    has_key = bool(api_key_for(settings, root)) if preset["needs_key"] else False
    return {
        "provider": settings.provider,
        "label": preset["label"],
        "base_url": settings.base_url,
        "model": settings.model,
        "estimated_cost_cny": settings.estimated_cost_cny,
        "needs_key": preset["needs_key"],
        "key_present": has_key,
        "key_store": settings.key_store,
        "generative": settings.provider in GENERATIVE,
        "usable": (not preset["needs_key"]) or has_key,
        "updated_at": settings.updated_at,
        "profiles": [
            {
                "provider": key,
                "label": PROVIDER_PRESETS[key]["label"],
                "base_url": value.get("base_url", ""),
                "model": value.get("model", ""),
                "key_present": bool(read_secret(root, f"{key}:default") or _env_key_for(key)),
                "active": key == settings.provider,
            }
            for key, value in profiles(repo).items()
            if key in PROVIDER_PRESETS
        ],
        "presets": [
            {"id": pid, **{k: v for k, v in spec.items()}}
            for pid, spec in PROVIDER_PRESETS.items()
        ],
    }


# ----------------------------------------------------------------------- probe
def _http_json(url: str, key: str | None, payload: dict[str, Any] | None = None, timeout: float = 20.0) -> tuple[int, Any]:
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    try:
        with OPENER.open(request, timeout=timeout) as response:
            body = response.read().decode()
            return response.status, (json.loads(body) if body.strip() else {})
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode()[:300]
        except Exception:  # noqa: BLE001
            pass
        return exc.code, {"detail": detail or str(exc.reason)}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return 0, {"detail": str(exc)[:200]}


def probe(settings: ModelSettings, key: str | None) -> dict[str, Any]:
    """Make one real request. Reports what happened instead of assuming success.

    Tries ``GET /models`` first because it is cheap; if the endpoint does not
    implement it, falls back to a one-token completion, which is the only thing
    that proves the model actually answers.
    """
    if settings.provider in ("none", "mock"):
        return {"ok": True, "detail": "该模式不需要连接测试", "models": []}
    if settings.provider == "bridge":
        # The bridge has no endpoint to ping. What matters is whether a consumer
        # holds a fresh heartbeat — otherwise every request is a guaranteed timeout.
        from .bridge import consumer_alive

        directory = Path(os.environ.get("CRYPTOGUARD_BRIDGE_DIR", "/tmp/cg-bridge"))
        if consumer_alive(directory):
            return {"ok": True, "detail": f"已检测到消费者在监听（{directory}）", "models": []}
        return {
            "ok": False,
            "detail": (
                f"没有消费者在监听 {directory}。"
                "请在 Agent 会话中运行：python3 scripts/bridge_consumer.py listen"
            ),
            "models": [],
        }
    if not settings.base_url:
        return {"ok": False, "detail": "未填写 API 端点", "models": []}
    if not key:
        return {"ok": False, "detail": "未填写 API Key", "models": []}

    base = settings.base_url.rstrip("/")
    status_code, body = _http_json(f"{base}/models", key)
    models: list[str] = []
    if status_code == 200 and isinstance(body, dict):
        for item in body.get("data") or []:
            if isinstance(item, dict) and item.get("id"):
                models.append(str(item["id"]))
        if models:
            return {"ok": True, "detail": f"端点可达，返回 {len(models)} 个模型", "models": models}

    model = settings.model or (models[0] if models else "")
    if not model:
        return {
            "ok": False,
            "detail": f"端点返回 {status_code}，且未配置模型名，无法验证推理",
            "models": models,
        }
    status_code, body = _http_json(
        f"{base}/chat/completions",
        key,
        {"model": model, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 8},
    )
    if status_code == 200:
        return {"ok": True, "detail": f"模型 {model} 已响应", "models": models or [model]}
    detail = ""
    if isinstance(body, dict):
        error = body.get("error")
        detail = (error.get("message") if isinstance(error, dict) else str(error)) if error else str(body.get("detail", ""))
    return {"ok": False, "detail": f"推理请求失败（HTTP {status_code}）：{detail[:200]}", "models": models}


def _read_workbuddy_catalog() -> list[dict[str, Any]]:
    """Read the model catalog WorkBuddy caches locally.

    The app stores its resolved product config under ``~/.workbuddy/cache``. Reading
    it lets the provider picker show the models WorkBuddy actually supports instead
    of an empty box. It is a *catalog*, not a credential: seeing a model id does not
    grant access to it.
    """
    cache = Path.home() / ".workbuddy" / "cache"
    if not cache.exists():
        return []
    files = sorted(cache.glob("acc-product-config-v3-*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
    for path in files[:3]:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        entries = payload.get("models")
        if not isinstance(entries, list) or not entries:
            continue
        catalog: list[dict[str, Any]] = []
        for entry in entries:
            if not isinstance(entry, dict) or not entry.get("id"):
                continue
            catalog.append({
                "id": str(entry["id"]),
                "name": str(entry.get("name") or entry["id"]),
                "max_output_tokens": entry.get("maxOutputTokens"),
                "note": str(entry.get("descriptionZh") or "")[:60],
            })
        if catalog:
            return catalog
    return []


def detected_workbuddy() -> dict[str, Any]:
    """Report what is actually usable through the local WorkBuddy, in three parts.

    ``runtime``      the app is installed
    ``catalog``      which models it supports (read from its local cache)
    ``callable``     whether *this process* can call them

    The third is what matters and is false: the gateway requires a token issued
    inside the app session. Splitting the three stops the UI from turning
    "the app is running" into "the models work", which is the failure mode that
    makes a provider picker untrustworthy.
    """
    catalog = _read_workbuddy_catalog()
    runtime = (Path.home() / ".workbuddy").exists() or bool(os.environ.get("WORKBUDDY_APP_PATH"))
    hints = {
        key: os.environ.get(key)
        for key in ("WORKBUDDY_VLM_CHAT_URL", "CODEBUDDY_SERVICE_PROXY_URL")
        if os.environ.get(key)
    }
    if not runtime:
        return {
            "runtime": False, "callable": False, "catalog": [], "endpoints": hints,
            "detail": "未检测到本机 WorkBuddy。可改用其他服务商，或在 WorkBuddy 会话中启用文件桥模式。",
        }
    detail = (
        f"已检测到 WorkBuddy，可列出 {len(catalog)} 个其支持的模型；"
        "但本进程无法取得其网关令牌，因此不能直接调用。"
        "如已获得端点与令牌，请填入下方的 API 端点与 Key（协议为 OpenAI 兼容）。"
    )
    return {"runtime": True, "callable": False, "catalog": catalog, "endpoints": hints, "detail": detail}
