"""Event hash chain and integrity verification for an auditable run.

Design contract (docs/18-event-integrity.md):
  * Every appended event carries ``prev_hash`` and ``event_hash``. The first
    event of a run chains from a deterministic genesis derived from ``run_id``.
  * The digest covers the run_id, trace_id, kind, actor, stored (redacted)
    payload string and created_at — i.e. the exact audit fields, not a separate
    in-memory copy that could drift from SQLite.
  * ``artifact_saved`` events carry the SHA-256 of the artifact's stored JSON
    content, so the event chain also protects artifact digests against silent
    replacement.
  * Report files are checked against the SHA-256 recorded in ``final_report``.

This is a *tamper-evidence* mechanism for accidental corruption and naive
editing of a local SQLite file. It is not a digital signature: someone with
full write access to the database and knowledge of this algorithm can recompute
a valid chain. Cryptographic non-repudiation would require signing keys and an
external append-only log, which are explicitly out of scope for the local,
single-user product.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

GENESIS_DOMAIN = "cryptoguard:event:v1:"

# Error codes are part of the verification contract: LEGACY_* means "this run
# predates the hash chain and cannot be verified", while everything else means
# "integrity was violated".
LEGACY_PREFIX = "LEGACY_"


def canonical_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def genesis_hash(run_id: str) -> str:
    return canonical_sha256(GENESIS_DOMAIN + run_id)


def event_digest(
    prev_hash: str,
    run_id: str,
    trace_id: str,
    kind: str,
    actor: str,
    payload_json: str,
    created_at: str,
) -> str:
    canonical = json.dumps(
        [prev_hash, run_id, trace_id, kind, actor, payload_json, created_at],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return canonical_sha256(canonical)


def verify_event_chain(events: list[dict[str, Any]], run_id: str) -> dict[str, Any]:
    """Verify contiguous hashes, genesis anchor, and per-event recomputation."""
    errors: list[str] = []
    expected_prev = genesis_hash(run_id)
    verified = 0
    legacy = 0
    for row in events:
        event_id = row.get("event_id")
        stored_hash = row.get("event_hash") or ""
        stored_prev = row.get("prev_hash") or ""
        if not stored_hash:
            legacy += 1
            errors.append(f"LEGACY_EVENT_HASH_MISSING event={event_id}: no event_hash recorded")
            # A legacy row has no digest to chain from; the next event cannot be
            # linked to a verified predecessor, so mark the chain as broken.
            expected_prev = ""
            continue
        if stored_prev != expected_prev:
            # An empty expected_prev after a legacy row means "predecessor not
            # verifiable"; new events explicitly record prev_hash="" so they
            # can still be verified without claiming the legacy row is intact.
            errors.append(
                f"CHAIN_BREAK event={event_id}: prev_hash does not match predecessor "
                f"(expected {expected_prev[:12] or '<legacy>'}, got {stored_prev[:12] or '<empty>'})"
            )
        recomputed = event_digest(
            expected_prev,
            row["run_id"],
            row["trace_id"],
            row["kind"],
            row["actor"],
            row["payload_json"],
            row["created_at"],
        )
        if recomputed != stored_hash:
            errors.append(f"EVENT_DIGEST_MISMATCH event={event_id}: fields or payload were modified")
        expected_prev = stored_hash
        verified += 1
    return {
        "ok": not errors,
        "verified": verified,
        "legacy": legacy,
        "head_hash": expected_prev,
        "errors": errors,
    }


def verify_artifacts(repository: Any, run_id: str) -> dict[str, Any]:
    """Check stored artifact digests and their references in ``artifact_saved`` events."""
    rows = repository.raw_artifacts(run_id)
    errors: list[str] = []
    by_key: dict[tuple[str, int], str] = {}
    for row in rows:
        key = (row["name"], row["version"])
        stored = row["content_sha256"] or ""
        actual = canonical_sha256(row["content_json"])
        if not stored:
            errors.append(f"LEGACY_ARTIFACT_HASH_MISSING artifact={row['name']} v{row['version']}")
        elif actual != stored:
            errors.append(f"ARTIFACT_DIGEST_MISMATCH artifact={row['name']} v{row['version']}: content_json was modified")
        by_key[key] = stored

    referenced = 0
    for event in repository.events(run_id):
        if event.get("kind") != "artifact_saved":
            continue
        payload = event.get("payload") or {}
        key = (payload.get("name"), payload.get("version"))
        digest = payload.get("sha256") or ""
        if not digest:
            errors.append(f"LEGACY_ARTIFACT_EVENT_HASH_MISSING event={event.get('event_id')}")
            continue
        referenced += 1
        if by_key.get(key) != digest:
            errors.append(
                f"ARTIFACT_EVENT_MISMATCH event={event.get('event_id')}: "
                f"artifact_saved digest differs from stored artifact {key}"
            )
    return {
        "ok": not errors,
        "checked": len(rows),
        "referenced_events": referenced,
        "errors": errors,
    }


def verify_report_files(final_report: dict[str, Any] | None) -> dict[str, Any]:
    """Compare rendered report files on disk against recorded SHA-256 values."""
    paths = (final_report or {}).get("paths") or {}
    errors: list[str] = []
    checked = 0
    skipped: list[str] = []
    for label, path_key, hash_key in (
        ("markdown", "markdown", "markdown_sha256"),
        ("json", "json", "json_sha256"),
    ):
        path = paths.get(path_key)
        digest = paths.get(hash_key)
        if not digest:
            if path:
                skipped.append(f"{label} report digest not recorded (legacy run)")
            continue
        if not path or not Path(path).exists():
            errors.append(f"REPORT_MISSING {label}: {path}")
            continue
        actual = canonical_sha256(Path(path).read_text(encoding="utf-8"))
        if actual != digest:
            errors.append(f"REPORT_DIGEST_MISMATCH {label}: {path}")
        else:
            checked += 1
    return {"ok": not errors, "checked": checked, "skipped": skipped, "errors": errors}


def verify_run(repository: Any, run_id: str) -> dict[str, Any]:
    """Return a machine-readable integrity verdict for one run.

    ``ok`` is True only when every applicable check passes and no legacy gaps
    exist. ``status`` distinguishes an unverifiable legacy run from a verified
    run and from a detected tamper.
    """
    try:
        repository.get_run(run_id)
    except KeyError:
        return {
            "ok": False,
            "status": "NOT_FOUND",
            "run_id": run_id,
            "errors": [f"Unknown run: {run_id}"],
            "skipped": [],
        }
    chain = verify_event_chain(repository.raw_events(run_id), run_id)
    artifacts = verify_artifacts(repository, run_id)
    reports = verify_report_files(repository.artifact(run_id, "final_report"))
    errors = chain["errors"] + artifacts["errors"] + reports["errors"]
    legacy_only = bool(errors) and all(item.startswith(LEGACY_PREFIX) for item in errors)
    if not errors:
        status = "OK"
    elif legacy_only:
        status = "LEGACY_UNCHAINED"
    else:
        status = "TAMPERED"
    return {
        "ok": not errors,
        "status": status,
        "run_id": run_id,
        "event_count": len(repository.raw_events(run_id)),
        "events_verified": chain["verified"],
        "head_hash": chain["head_hash"],
        "artifacts_checked": artifacts["checked"],
        "artifact_events_referenced": artifacts["referenced_events"],
        "report_files_checked": reports["checked"],
        "skipped": reports["skipped"],
        "errors": errors,
        "checks": {
            "event_chain": {"ok": chain["ok"], "verified": chain["verified"], "legacy": chain["legacy"]},
            "artifacts": {"ok": artifacts["ok"], "checked": artifacts["checked"]},
            "report_files": {"ok": reports["ok"], "checked": reports["checked"], "skipped": reports["skipped"]},
        },
    }
