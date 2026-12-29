"""Tests for the event hash chain and integrity verification (I3-3)."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from cryptoguard.integrity import canonical_sha256, event_digest, genesis_hash, verify_run
from cryptoguard.models import Budget, RunConfig
from cryptoguard.orchestrator import Orchestrator
from cryptoguard.reporting import write_reports
from cryptoguard.storage import Repository, SCHEMA_VERSION

ROOT = Path(__file__).resolve().parents[1]
AURORA = str(ROOT / "examples" / "aurora_fixture.json")


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cg-integrity-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db_path = str(self.tmp / "state.db")
        self.report_dir = str(self.tmp / "reports")
        self.repo = Repository(self.db_path)
        self.addCleanup(self.repo.close)
        self.orchestrator = Orchestrator(self.repo)
        self.run_id = self.orchestrator.create(
            RunConfig(
                goal="Integrity test on fictional AuroraDAO",
                fixture_path=AURORA,
                report_dir=self.report_dir,
                auto_approve=True,
                budget=Budget(timeout_seconds=120),
            )
        )
        self.result = self.orchestrator.resume(self.run_id)
        self.assertEqual(self.result["state"], "COMPLETED")

    def _copy_db(self, name: str) -> str:
        """Copy the SQLite database (WAL included) so tampering stays isolated."""
        target = self.tmp / name
        for suffix in ("", "-wal", "-shm"):
            src = Path(self.db_path + suffix)
            if src.exists():
                shutil.copy2(src, str(target) + suffix)
        return str(target)

    def _verify_copy(self, tamper) -> dict:
        path = self._copy_db("tampered.db")
        conn = sqlite3.connect(path)
        try:
            tamper(conn)
            conn.commit()
        finally:
            conn.close()
        repo = Repository(path)
        try:
            return verify_run(repo, self.run_id)
        finally:
            repo.close()

    # --------------------------------------------------------------- happy path
    def test_completed_run_verifies_ok(self):
        verdict = verify_run(self.repo, self.run_id)
        self.assertTrue(verdict["ok"])
        self.assertEqual(verdict["status"], "OK")
        self.assertGreater(verdict["events_verified"], 10)
        self.assertEqual(verdict["events_verified"], verdict["event_count"])
        self.assertGreater(verdict["artifacts_checked"], 5)
        self.assertEqual(verdict["artifacts_checked"], verdict["artifact_events_referenced"])
        self.assertEqual(verdict["report_files_checked"], 2)
        self.assertEqual(verdict["errors"], [])
        self.assertEqual(verdict["skipped"], [])

    def test_genesis_and_chain_are_contiguous(self):
        rows = self.repo.raw_events(self.run_id)
        self.assertEqual(rows[0]["prev_hash"], genesis_hash(self.run_id))
        for previous, current in zip(rows, rows[1:]):
            self.assertEqual(current["prev_hash"], previous["event_hash"])
        for row in rows:
            expected = event_digest(
                row["prev_hash"], row["run_id"], row["trace_id"],
                row["kind"], row["actor"], row["payload_json"], row["created_at"],
            )
            self.assertEqual(row["event_hash"], expected)

    def test_report_writer_records_both_digests(self):
        paths = write_reports(self.report_dir, "run_digest_probe", "# hello", {"a": 1})
        self.assertEqual(paths["markdown_sha256"], canonical_sha256(Path(paths["markdown"]).read_text(encoding="utf-8")))
        self.assertEqual(paths["json_sha256"], canonical_sha256(Path(paths["json"]).read_text(encoding="utf-8")))

    # ------------------------------------------------------------ tamper proofs
    def test_payload_tamper_detected(self):
        verdict = self._verify_copy(lambda c: c.execute(
            "UPDATE events SET payload_json='{\"tampered\":true}' WHERE event_id=(SELECT MIN(event_id) FROM events WHERE run_id=?)",
            (self.run_id,),
        ))
        self.assertFalse(verdict["ok"])
        self.assertEqual(verdict["status"], "TAMPERED")
        self.assertTrue(any("EVENT_DIGEST_MISMATCH" in e for e in verdict["errors"]))

    def test_metadata_tamper_detected(self):
        verdict = self._verify_copy(lambda c: c.execute(
            "UPDATE events SET actor='impostor' WHERE event_id=(SELECT MAX(event_id) FROM events WHERE run_id=?)",
            (self.run_id,),
        ))
        self.assertEqual(verdict["status"], "TAMPERED")
        self.assertTrue(any("EVENT_DIGEST_MISMATCH" in e for e in verdict["errors"]))

    def test_event_deletion_detected(self):
        verdict = self._verify_copy(lambda c: c.execute(
            "DELETE FROM events WHERE event_id=(SELECT MIN(event_id)+1 FROM events WHERE run_id=?)",
            (self.run_id,),
        ))
        self.assertEqual(verdict["status"], "TAMPERED")
        self.assertTrue(any("CHAIN_BREAK" in e for e in verdict["errors"]))

    def test_event_insertion_detected(self):
        def insert(c):
            c.execute(
                "INSERT INTO events(run_id,trace_id,kind,actor,payload_json,created_at,prev_hash,event_hash) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (self.run_id, self.run_id, "forged", "attacker", "{}", "2026-01-01T00:00:00Z", "deadbeef", "cafebabe"),
            )
        self.assertEqual(self._verify_copy(insert)["status"], "TAMPERED")

    def test_artifact_content_tamper_detected(self):
        verdict = self._verify_copy(lambda c: c.execute(
            "UPDATE artifacts SET content_json='{\"forged\":true}' WHERE run_id=? AND name='plan' AND version=1",
            (self.run_id,),
        ))
        self.assertEqual(verdict["status"], "TAMPERED")
        self.assertTrue(any("ARTIFACT_DIGEST_MISMATCH" in e for e in verdict["errors"]))
        # The chained artifact_saved event still carries the original digest, so
        # the event chain itself remains intact: the two layers catch different
        # classes of modification.
        self.assertTrue(verdict["checks"]["event_chain"]["ok"])

    def test_artifact_digest_and_content_rewritten_together_detected_by_event(self):
        """Even if an attacker updates both stored content and its column digest,
        the unchanged artifact_saved event in the hash chain still disagrees."""
        def tamper(c):
            forged = '{"forged":true}'
            c.execute(
                "UPDATE artifacts SET content_json=?, content_sha256=? WHERE run_id=? AND name='plan' AND version=1",
                (forged, canonical_sha256(forged), self.run_id),
            )
        verdict = self._verify_copy(tamper)
        self.assertEqual(verdict["status"], "TAMPERED")
        self.assertTrue(any("ARTIFACT_EVENT_MISMATCH" in e for e in verdict["errors"]))

    def test_artifact_event_digest_tamper_detected(self):
        def tamper(c):
            row = c.execute(
                "SELECT payload_json FROM events WHERE run_id=? AND kind='artifact_saved' LIMIT 1",
                (self.run_id,),
            ).fetchone()
            payload = json.loads(row[0])
            payload["sha256"] = "0" * 64
            c.execute(
                "UPDATE events SET payload_json=? WHERE event_id=(SELECT MIN(event_id) FROM events WHERE run_id=? AND kind='artifact_saved')",
                (json.dumps(payload, ensure_ascii=False), self.run_id),
            )
        self.assertEqual(self._verify_copy(tamper)["status"], "TAMPERED")

    def test_report_file_tamper_detected(self):
        final = self.repo.artifact(self.run_id, "final_report")
        path = Path(final["paths"]["markdown"])
        path.write_text(path.read_text(encoding="utf-8") + "\nFORGED", encoding="utf-8")
        verdict = verify_run(self.repo, self.run_id)
        self.assertEqual(verdict["status"], "TAMPERED")
        self.assertTrue(any("REPORT_DIGEST_MISMATCH" in e for e in verdict["errors"]))

    def test_report_file_missing_detected(self):
        final = self.repo.artifact(self.run_id, "final_report")
        Path(final["paths"]["markdown"]).unlink()
        verdict = verify_run(self.repo, self.run_id)
        self.assertEqual(verdict["status"], "TAMPERED")
        self.assertTrue(any("REPORT_MISSING" in e for e in verdict["errors"]))

    # -------------------------------------------------------------- legacy path
    def test_v4_migration_backfills_artifacts_and_flags_legacy_events(self):
        legacy_path = str(self.tmp / "v4.db")
        conn = sqlite3.connect(legacy_path)
        try:
            conn.executescript("""
            CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE runs (run_id TEXT PRIMARY KEY, state TEXT NOT NULL, goal TEXT NOT NULL,
                config_json TEXT NOT NULL, context_json TEXT NOT NULL, created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL, steps INTEGER NOT NULL DEFAULT 0, model_calls INTEGER NOT NULL DEFAULT 0,
                cost_usd REAL NOT NULL DEFAULT 0, error TEXT);
            CREATE TABLE artifacts (run_id TEXT NOT NULL, name TEXT NOT NULL, version INTEGER NOT NULL,
                content_json TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(run_id,name,version));
            CREATE TABLE events (event_id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                trace_id TEXT NOT NULL, kind TEXT NOT NULL, actor TEXT NOT NULL,
                payload_json TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE tool_calls (call_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, agent TEXT NOT NULL,
                tool_name TEXT NOT NULL, params_json TEXT NOT NULL, status TEXT NOT NULL,
                result_json TEXT, error TEXT, duration_ms REAL NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE approvals (approval_id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                kind TEXT NOT NULL, status TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT, created_at TEXT NOT NULL);
            INSERT INTO metadata VALUES('schema_version','4');
            INSERT INTO runs VALUES('run_legacy','COMPLETED','legacy goal','{}','{}','2026-01-01','2026-01-01',1,0,0,NULL);
            INSERT INTO artifacts VALUES('run_legacy','plan',1,'{"steps":[]}','2026-01-01');
            INSERT INTO events VALUES(1,'run_legacy','run_legacy','run_created','cli','{}','2026-01-01');
            """)
            conn.commit()
        finally:
            conn.close()
        repo = Repository(legacy_path)
        try:
            self.assertEqual(repo.conn.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()[0], str(SCHEMA_VERSION))
            artifact_rows = repo.raw_artifacts("run_legacy")
            self.assertEqual(artifact_rows[0]["content_sha256"], canonical_sha256('{"steps":[]}'))
            verdict = verify_run(repo, "run_legacy")
            self.assertFalse(verdict["ok"])
            self.assertEqual(verdict["status"], "LEGACY_UNCHAINED")
            self.assertTrue(all(e.startswith("LEGACY_") for e in verdict["errors"]))

            # Appending to a legacy run must not fabricate a CHAIN_BREAK or
            # falsely accuse the new event of tampering; the run stays
            # unverifiable only because of its legacy predecessor.
            repo.event("run_legacy", "run_legacy", "approval", "human", {"approved": True})
            after = verify_run(repo, "run_legacy")
            self.assertEqual(after["status"], "LEGACY_UNCHAINED")
            self.assertEqual(after["events_verified"], 1)
            self.assertTrue(all(e.startswith("LEGACY_") for e in after["errors"]))
        finally:
            repo.close()

    # --------------------------------------------------------------------- CLI
    def test_cli_verify_exit_codes(self):
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}

        def invoke(run_id: str, db: str) -> tuple[int, dict]:
            proc = subprocess.run(
                [sys.executable, "-m", "cryptoguard", "verify", run_id, "--db", db],
                cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
            )
            return proc.returncode, json.loads(proc.stdout)

        code, data = invoke(self.run_id, self.db_path)
        self.assertEqual(code, 0)
        self.assertEqual(data["status"], "OK")

        code, data = invoke("run_unknown", self.db_path)
        self.assertEqual(code, 1)
        self.assertEqual(data["status"], "NOT_FOUND")

        tampered = self._copy_db("cli-tampered.db")
        conn = sqlite3.connect(tampered)
        try:
            conn.execute(
                "UPDATE events SET payload_json='{\"tampered\":true}' WHERE event_id=(SELECT MIN(event_id) FROM events WHERE run_id=?)",
                (self.run_id,),
            )
            conn.commit()
        finally:
            conn.close()
        code, data = invoke(self.run_id, tampered)
        self.assertEqual(code, 1)
        self.assertEqual(data["status"], "TAMPERED")


if __name__ == "__main__":
    unittest.main()
