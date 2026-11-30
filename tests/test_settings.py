import importlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src_test.config.settings import load_settings


class SettingsTests(unittest.TestCase):
    def test_thinking_default_disabled_and_independent_role_overrides(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"missing.env"
            base=load_settings(path,environ={})
            self.assertEqual(base.director.thinking_mode,"provider_default")
            chosen=load_settings(path,environ={"COC_DIRECTOR_THINKING_MODE":"disabled",
                "COC_REVIEW_THINKING_MODE":"provider_default","COC_PREPARATION_THINKING_MODE":"disabled"})
            self.assertEqual(chosen.director.thinking_mode,"disabled")
            self.assertEqual(chosen.narration.thinking_mode,"disabled")
            self.assertEqual(chosen.review.thinking_mode,"provider_default")
            self.assertEqual(chosen.preparation.thinking_mode,"disabled")
            with self.assertRaises(ValueError):
                load_settings(path,environ={"COC_DIRECTOR_THINKING_MODE":"maybe"})
    def test_narration_has_separate_role_without_changing_director_or_review(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"missing.env"
            base={"COC_DIRECTOR_MODEL":"deepseek-flash","COC_DIRECTOR_API_KEY":"test-secret",
                "COC_DIRECTOR_BASE_URL":"https://director.invalid","COC_DIRECTOR_TIMEOUT":"180"}
            settings=load_settings(path,environ=base)
            self.assertEqual(settings.narration.model,settings.director.model)
            self.assertEqual(settings.narration.api_key,settings.director.api_key)
            self.assertEqual(settings.narration.timeout_seconds,180)
            self.assertFalse(settings.narration.json_mode)
            overridden=load_settings(path,environ={**base,"COC_NARRATION_MODEL":"different-model",
                "COC_NARRATION_API_KEY":"narration-secret","COC_NARRATION_BASE_URL":"https://narration.invalid",
                "COC_NARRATION_TEMPERATURE":"0.2","COC_NARRATION_JSON_MODE":"true"})
            self.assertEqual(overridden.narration.temperature,0.2)
            self.assertEqual(overridden.narration.model,"different-model")
            self.assertEqual(overridden.director.model,"deepseek-flash")
            self.assertEqual(overridden.review.temperature,0.1)
            self.assertNotIn("narration-secret",repr(overridden))
            for invalid in ({"COC_NARRATION_TIMEOUT":"nan"},{"COC_NARRATION_JSON_MODE":"yes"}):
                with self.assertRaises(ValueError):load_settings(path,environ={**base,**invalid})
    def test_review_configuration_reuses_authorized_director_connection_but_is_independent(self):
        with tempfile.TemporaryDirectory() as directory:
            settings=load_settings(Path(directory)/"missing.env",environ={"COC_DIRECTOR_MODEL":"deepseek-flash",
                "COC_DIRECTOR_API_KEY":"test-secret","COC_DIRECTOR_BASE_URL":"https://director.invalid",
                "COC_DIRECTOR_TEMPERATURE":"0.7","COC_DIRECTOR_TIMEOUT":"180"})
            self.assertEqual(settings.review.model,settings.director.model)
            self.assertEqual(settings.review.api_key,settings.director.api_key)
            self.assertEqual(settings.review.temperature,0.1)
            self.assertEqual(settings.director.temperature,0.7)
            self.assertTrue(settings.review.json_mode)
            self.assertEqual(settings.review.timeout_seconds,180)
            self.assertNotIn("test-secret",repr(settings))
    def test_environment_overrides_file_without_mutating_process(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text("ALIYUN_API_KEY=file-secret\nALIYUN_URL=https://example.invalid\n", encoding="utf-8")
            before = dict(os.environ)
            settings = load_settings(path, environ={"ALIYUN_API_KEY": "env-secret", "COC_RUNTIME_TABLE_PREFIX": "isolated_"})
            self.assertEqual(settings.director.api_key, "env-secret")
            self.assertEqual(settings.director.base_url, "https://example.invalid")
            self.assertEqual(settings.runtime_table_prefix, "isolated_")
            self.assertEqual(dict(os.environ), before)
            self.assertNotIn("env-secret", repr(settings))

    def test_missing_connection_is_only_required_when_used(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = load_settings(Path(directory) / "missing.env", environ={})
            with self.assertRaises(ValueError):
                settings.director.require_connection()
            with self.assertRaises(ValueError):
                settings.database.require_connection()

    def test_director_revision_budget_defaults_to_four_and_accepts_override(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing.env"
            self.assertEqual(load_settings(path, environ={}).max_revisions, 4)
            self.assertEqual(load_settings(path, environ={"COC_MAX_REVISIONS": "2"}).max_revisions, 2)

    def test_invalid_budget_port_and_nonfinite_temperature_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing.env"
            for env in ({"COC_MAX_MODEL_CALLS": "0"}, {"COC_MAX_REVISIONS": "-1"},
                        {"PORT": "70000"}, {"COC_DIRECTOR_TEMPERATURE": "nan"},
                        {"COC_PREPARATION_JSON_MODE":"yes"}):
                with self.subTest(env=env), self.assertRaises(ValueError):
                    load_settings(path, environ=env)

    def test_importing_demo_does_not_create_a_model_client(self):
        with patch("langchain_openai.ChatOpenAI") as client:
            module = importlib.import_module("src_test.adapter.cli.agent_test")
            importlib.reload(module)
            client.assert_not_called()

    def test_preparation_config_is_independent_and_does_not_relax_director_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = load_settings(Path(directory)/"missing.env", environ={"COC_MAX_MODEL_CALLS":"1",
                "ALIYUN_API_KEY":"director-secret", "ALIYUN_URL":"https://director.invalid",
                "COC_PREPARATION_API_KEY":"preparation-secret", "COC_PREPARATION_MODEL":"preparation-model",
                "COC_PREPARATION_BASE_URL":"https://preparation.invalid", "COC_PREPARATION_MAX_CALLS":"8"})
            self.assertEqual(settings.max_model_calls, 1)
            self.assertEqual(settings.preparation_max_calls, 8)
            self.assertEqual(settings.preparation.model,"preparation-model")
            self.assertEqual(settings.director.base_url,"https://director.invalid")
            self.assertNotIn("preparation-secret",repr(settings))
            self.assertNotIn("director-secret",repr(settings))

    def test_explicit_director_connection_does_not_change_legacy_or_preparation(self):
        with tempfile.TemporaryDirectory() as directory:
            settings=load_settings(Path(directory)/"missing.env",environ={
                "ALIYUN_API_KEY":"legacy-secret","ALIYUN_URL":"https://legacy.invalid",
                "COC_DIRECTOR_API_KEY":"new-secret","COC_DIRECTOR_BASE_URL":"https://director.invalid",
                "COC_DIRECTOR_MODEL":"new-director","COC_DIRECTOR_TIMEOUT":"180","COC_DIRECTOR_JSON_MODE":"true"})
            self.assertEqual(settings.director.model,"new-director")
            self.assertEqual(settings.director.base_url,"https://director.invalid")
            self.assertEqual(settings.director.timeout_seconds,180)
            self.assertTrue(settings.director.json_mode)
            self.assertEqual(settings.preparation.api_key,"legacy-secret")
            self.assertEqual(settings.summary.timeout_seconds,60)
            self.assertNotIn("new-secret",repr(settings))


if __name__ == "__main__":
    unittest.main()
