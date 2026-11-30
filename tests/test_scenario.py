import unittest

from pydantic import ValidationError

from src_test.domain.scenario import ScenarioPackage


def sample() -> dict:
    return {
        "scenario_id": "repeated_encounter", "version": "draft-1", "title": "Synthetic repeated encounter",
        "package_kind": "synthetic_fixture", "background": "Explicit test fixture, not a historical reproduction.",
        "sources": [{"id": "source", "path": "tests/fixtures/source.md", "kind": "synthetic"}],
        "excerpts": [{"id": "excerpt", "document_id": "source", "locator": "section 1", "text": "First, investigate; later, return."}],
        "entities": [{"id": "creature", "kind": "creature", "name": "The same creature", "description": "Appears twice.", "source_refs": ["excerpt"]}],
        "phases": [{"id": name, "title": name, "goal": "Investigate", "completion_guidance": "Director uses actual records.",
                    "free_investigation": "Either local lead may be explored first.", "source_refs": ["excerpt"]} for name in ("early", "late")],
        "events": [{"id": name, "title": name, "phase_id": phase, "entity_ids": ["creature"], "description": "Similar scene.",
                    "critical": True, "source_refs": ["excerpt"]} for name, phase in (("first", "early"), ("return", "late"))],
        "constraints": [{"id": "phase_order", "kind": "phase", "before_id": "early", "after_id": "late", "rationale": "Confirmed stage order.", "source_refs": ["excerpt"]},
                        {"id": "event_order", "kind": "event", "before_id": "first", "after_id": "return", "rationale": "Two distinct occurrences.", "source_refs": ["excerpt"]}],
    }


class ScenarioTests(unittest.TestCase):
    def test_same_entity_has_distinct_event_definitions_and_roundtrips(self):
        package = ScenarioPackage.model_validate(sample())
        self.assertEqual(package.events[0].entity_ids, package.events[1].entity_ids)
        self.assertNotEqual(package.events[0].id, package.events[1].id)
        self.assertEqual(ScenarioPackage.model_validate_json(package.model_dump_json()), package)

    def test_input_list_order_does_not_create_plot_dependencies(self):
        data = sample()
        data["constraints"] = []
        data["events"].reverse()
        data["phases"].reverse()
        package = ScenarioPackage.model_validate(data)
        self.assertEqual(package.constraints, ())

    def test_missing_references_are_rejected(self):
        for field, value in (("phase_id", "missing"), ("entity_ids", ["missing"]), ("source_refs", ["missing"])):
            data = sample()
            data["events"][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValidationError):
                ScenarioPackage.model_validate(data)
        data = sample()
        data["excerpts"][0]["document_id"] = "missing"
        with self.assertRaises(ValidationError):
            ScenarioPackage.model_validate(data)

    def test_duplicate_definition_ids_are_rejected(self):
        data = sample()
        data["events"][1]["id"] = "first"
        with self.assertRaises(ValidationError):
            ScenarioPackage.model_validate(data)

    def test_self_and_transitive_cycles_are_rejected(self):
        for kind, before, after in (("event", "return", "first"), ("event", "first", "first"), ("phase", "late", "early")):
            data = sample()
            data["constraints"].append({"id": "bad_order", "kind": kind, "before_id": before, "after_id": after,
                                        "rationale": "Invalid order.", "source_refs": ["excerpt"]})
            with self.subTest(kind=kind, before=before, after=after), self.assertRaises(ValidationError):
                ScenarioPackage.model_validate(data)

    def test_backwards_cross_phase_event_dependency_is_rejected(self):
        data = sample()
        data["constraints"][1].update(before_id="return", after_id="first")
        with self.assertRaisesRegex(ValidationError, "contradicts phase"):
            ScenarioPackage.model_validate(data)

    def test_path_traversal_and_absolute_sources_are_rejected(self):
        for path in ("../secret.env", "C:\\secret.env", "/etc/secret", "..\\secret.env", "C:secret", ".env", "scripts/config.py"):
            data = sample()
            data["sources"][0]["path"] = path
            with self.subTest(path=path), self.assertRaises(ValidationError):
                ScenarioPackage.model_validate(data)

    def test_drafts_cannot_self_publish_or_include_runtime_progress(self):
        for patch in ({"status": "published"}, {"current_phase": "late"}, {"completed_events": ["return"]}):
            data = {**sample(), **patch}
            with self.subTest(fields=list(patch)), self.assertRaises(ValidationError):
                ScenarioPackage.model_validate(data)

    def test_strict_flags_and_synthetic_labelling(self):
        data = sample()
        data["events"][0]["critical"] = "false"
        with self.assertRaises(ValidationError):
            ScenarioPackage.model_validate(data)
        data = sample()
        data["sources"][0]["kind"] = "original"
        with self.assertRaises(ValidationError):
            ScenarioPackage.model_validate(data)

    def test_definitions_are_immutable(self):
        package = ScenarioPackage.model_validate(sample())
        with self.assertRaises(ValidationError):
            package.events[0].phase_id = "late"


if __name__ == "__main__":
    unittest.main()
