"""Model provider configuration: storage rules and honest status reporting."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from cryptoguard import modelconfig
from cryptoguard.chat import classify_message
from cryptoguard.errors import ValidationError
from cryptoguard.storage import Repository


class RepositoryCase(unittest.TestCase):
    def setUp(self):
        # Force the file backend: a test that writes to the real Keychain is not
        # hermetic, leaks credentials, and fails when another test left an entry.
        self._previous_backend = os.environ.get("CRYPTOGUARD_SECRET_BACKEND")
        os.environ["CRYPTOGUARD_SECRET_BACKEND"] = "file"
        self.addCleanup(self._restore_backend)
        self.tmp = Path(tempfile.mkdtemp(prefix="cg-modelcfg-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp
        self.repo = Repository(str(self.tmp / "state.db"))
        self.addCleanup(self.repo.close)

    def _restore_backend(self):
        if self._previous_backend is None:
            os.environ.pop("CRYPTOGUARD_SECRET_BACKEND", None)
        else:
            os.environ["CRYPTOGUARD_SECRET_BACKEND"] = self._previous_backend


class IntentTests(unittest.TestCase):
    def test_greetings_are_smalltalk(self):
        for text in ("你好", "您好！", "hi", "hello", "谢谢", "在吗"):
            self.assertEqual(classify_message(text), "smalltalk", text)

    def test_capability_questions_are_smalltalk(self):
        self.assertEqual(classify_message("你能做什么"), "smalltalk")
        self.assertEqual(classify_message("这个怎么用？"), "smalltalk")

    def test_greeting_with_a_question_is_research(self):
        """Politeness must not swallow the actual question."""
        self.assertEqual(classify_message("你好，AUR 的解锁比例是多少"), "research")
        self.assertEqual(classify_message("帮我看看 AUR"), "research")

    def test_long_text_is_never_smalltalk(self):
        self.assertEqual(classify_message("你好" + "啊" * 40), "research")

    def test_empty_is_research_so_the_caller_still_validates(self):
        self.assertEqual(classify_message("   "), "research")


class SettingsStorageTests(RepositoryCase):
    def test_default_is_no_model_and_it_is_usable(self):
        status = modelconfig.status(self.repo, self.root)
        self.assertEqual(status["provider"], "none")
        self.assertTrue(status["usable"], "no model is a valid state, not an error")
        self.assertFalse(status["generative"])

    def test_saving_deepseek_without_key_reports_not_usable(self):
        modelconfig.save(self.repo, self.root, provider="deepseek", model="deepseek-flash")
        status = modelconfig.status(self.repo, self.root)
        self.assertEqual(status["provider"], "deepseek")
        self.assertFalse(status["key_present"])
        self.assertFalse(status["usable"])

    def test_key_is_stored_but_never_returned(self):
        modelconfig.save(self.repo, self.root, provider="deepseek", model="deepseek-flash", api_key="sk-test-123")
        status = modelconfig.status(self.repo, self.root)
        self.assertTrue(status["key_present"])
        self.assertIn(status["key_store"], ("keychain", "file"))
        blob = json.dumps(status, ensure_ascii=False)
        self.assertNotIn("sk-test-123", blob, "the secret must never appear in status output")
        self.assertNotIn("key_ref", status)

    def test_secret_is_not_written_into_sqlite(self):
        modelconfig.save(self.repo, self.root, provider="deepseek", model="deepseek-flash", api_key="sk-db-check")
        rows = list(self.repo.conn.execute("SELECT key,value FROM settings"))
        for _, value in rows:
            self.assertNotIn("sk-db-check", str(value))

    def test_file_fallback_is_owner_only(self):
        where = modelconfig.store_secret(self.root, "unit:test", "secret-value")
        if where == "file":
            mode = (self.root / "secrets.json").stat().st_mode & 0o777
            self.assertEqual(mode, 0o600)

    def test_unknown_provider_is_rejected(self):
        with self.assertRaises(ValidationError):
            modelconfig.save(self.repo, self.root, provider="does-not-exist")

    def test_switching_to_none_keeps_the_secret_for_switching_back(self):
        """Switching off is not deleting.

        An earlier version purged the secret on the way to "no model", which made
        the one-click switch back impossible. Purging is now explicit.
        """
        modelconfig.save(self.repo, self.root, provider="deepseek", model="deepseek-flash", api_key="sk-keep-me")
        modelconfig.save(self.repo, self.root, provider="none")
        self.assertEqual(modelconfig.status(self.repo, self.root)["key_store"], "none")
        self.assertIsNotNone(modelconfig.read_secret(self.root, "deepseek:default"))

    def test_remove_profile_purges_both_endpoint_and_secret(self):
        modelconfig.save(self.repo, self.root, provider="deepseek", model="deepseek-flash", api_key="sk-purge-me")
        self.assertTrue(modelconfig.remove_profile(self.repo, self.root, "deepseek"))
        self.assertIsNone(modelconfig.read_secret(self.root, "deepseek:default"))
        self.assertNotIn("deepseek", modelconfig.profiles(self.repo))
        self.assertEqual(modelconfig.load(self.repo, self.root).provider, "none")

    def test_blank_key_does_not_erase_an_existing_one(self):
        modelconfig.save(self.repo, self.root, provider="deepseek", model="deepseek-flash", api_key="sk-keep")
        modelconfig.save(self.repo, self.root, provider="deepseek", model="deepseek-flash")
        status = modelconfig.status(self.repo, self.root)
        self.assertTrue(status["key_present"])


class ProbeTests(RepositoryCase):
    def test_no_model_probe_is_a_no_op(self):
        result = modelconfig.probe(modelconfig.ModelSettings(provider="none"), None)
        self.assertTrue(result["ok"])

    def test_missing_endpoint_fails_with_a_reason(self):
        result = modelconfig.probe(modelconfig.ModelSettings(provider="openai-compatible"), None)
        self.assertFalse(result["ok"])
        self.assertIn("端点", result["detail"])

    def test_missing_key_fails_before_touching_the_network(self):
        result = modelconfig.probe(
            modelconfig.ModelSettings(provider="openai-compatible", base_url="http://127.0.0.1:9/v1"),
            None,
        )
        self.assertFalse(result["ok"])
        self.assertIn("API Key", result["detail"])

    def test_unreachable_endpoint_reports_failure_not_success(self):
        result = modelconfig.probe(
            modelconfig.ModelSettings(provider="openai-compatible", base_url="http://127.0.0.1:9/v1", model="x"),
            "sk-fake",
        )
        self.assertFalse(result["ok"], "an unreachable endpoint must never be reported as usable")


class WorkBuddyDetectionTests(RepositoryCase):
    def test_detection_separates_runtime_catalog_and_callability(self):
        info = modelconfig.detected_workbuddy()
        self.assertIn("runtime", info)
        self.assertIn("catalog", info)
        # The important one: having the app installed must not imply the models are
        # callable from this process.
        self.assertIn("callable", info)
        self.assertFalse(info["callable"])
        self.assertIn("detail", info)

    def test_catalog_entries_have_ids_when_present(self):
        for entry in modelconfig.detected_workbuddy().get("catalog", [])[:10]:
            self.assertTrue(entry.get("id"))


if __name__ == "__main__":
    unittest.main()


class SwitchingTests(RepositoryCase):
    def test_switch_restores_the_saved_profile(self):
        modelconfig.save(self.repo, self.root, provider="openai-compatible",
                         base_url="http://127.0.0.1:8123/v1", model="my-model", api_key="sk-a")
        modelconfig.save(self.repo, self.root, provider="deepseek", model="deepseek-flash", api_key="sk-b")
        self.assertEqual(modelconfig.load(self.repo, self.root).provider, "deepseek")

        modelconfig.switch(self.repo, self.root, "openai-compatible")
        restored = modelconfig.load(self.repo, self.root)
        self.assertEqual(restored.provider, "openai-compatible")
        # The custom endpoint must survive the round trip; a preset default would
        # silently point the user at the wrong server.
        self.assertEqual(restored.base_url, "http://127.0.0.1:8123/v1")
        self.assertEqual(restored.model, "my-model")

    def test_switch_back_to_none_keeps_profiles_for_later(self):
        modelconfig.save(self.repo, self.root, provider="deepseek", model="deepseek-flash", api_key="sk-x")
        modelconfig.switch(self.repo, self.root, "none")
        self.assertEqual(modelconfig.status(self.repo, self.root)["provider"], "none")
        modelconfig.switch(self.repo, self.root, "deepseek")
        self.assertEqual(modelconfig.load(self.repo, self.root).provider, "deepseek")

    def test_switch_to_unconfigured_provider_is_refused(self):
        with self.assertRaises(ValidationError):
            modelconfig.switch(self.repo, self.root, "openai-compatible")

    def test_status_lists_profiles_with_key_state(self):
        modelconfig.save(self.repo, self.root, provider="deepseek", model="deepseek-flash", api_key="sk-x")
        profiles = modelconfig.status(self.repo, self.root)["profiles"]
        entry = next(p for p in profiles if p["provider"] == "deepseek")
        self.assertTrue(entry["key_present"])
        self.assertTrue(entry["active"])


class ServiceCacheTests(RepositoryCase):
    """The bug behind "保存了 Key 却不能对话": the services cache never expired."""

    def test_saving_a_model_config_invalidates_the_cached_services(self):
        from cryptoguard.webapp import invalidate_services, services_for

        db = str(self.root / "webapp.db")
        first = services_for(db)
        self.assertIsNone(first.model, "starts with no model configured")

        repo = Repository(db)
        try:
            modelconfig.save(repo, self.root, provider="openai-compatible",
                             base_url="http://127.0.0.1:8123/v1", model="m", api_key="sk-cache")
        finally:
            repo.close()
        invalidate_services(db)

        second = services_for(db)
        self.assertIsNotNone(second.model, "a saved configuration must take effect without a restart")
        second.repo.close()
