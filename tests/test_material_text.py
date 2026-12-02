"""Summarised materials replace a quoted body without breaking source binding."""

import tempfile
import unittest
from hashlib import sha256
from pathlib import Path

from scripts.playtest_pdf import read_material_text
from src_test.domain.scenario.material_text import (
    apply_replacement, build_excerpts, check_materials, parse_sections, read_source,
)
from src_test.domain.scenario.models import (
    EntityDefinition, PhaseDefinition, ScenarioPackage, SourceDocument, SourceExcerpt,
)
from src_test.domain.scenario.releases import PDFTrialBundle, ReleasedSource, TrialMaterial, TrialScene


TRANSCRIPT = "第一段原文\n第二段原文"
SUMMARY = "结局的条件归拢于此。\n委托人会在结案后付款。"


def digest(value):
    return sha256(value.encode()).hexdigest()


def released(document, text):
    return ReleasedSource(document=document, text=text, file_sha256=digest(text), text_sha256=digest(text))


def bundle(*excerpts, sources=None):
    document = SourceDocument(id="src_pdf", path="sources/pdf/transcript.md", kind="original")
    summary = SourceDocument(id="src_summary", path="scenarios/materials/case/ending.md", kind="synthetic")
    definition = ScenarioPackage(
        scenario_id="summary_case", version="v1", title="总结材料", package_kind="scenario",
        background=TRANSCRIPT, sources=(document, summary), excerpts=excerpts,
        entities=(EntityDefinition(id="location_a", kind="location", name="甲", description="甲", source_refs=("m01",)),),
        phases=(PhaseDefinition(id="p1", title="一", goal="调查", completion_guidance="推进",
                                free_investigation="自由", source_refs=("m01",)),),
        events=())
    return PDFTrialBundle(pdf_sha256=digest("pdf"), decomposition_sha256=digest("decomposition"),
                          definition=definition, sources=sources or (released(document, TRANSCRIPT),
                                                                    released(summary, SUMMARY)),
                          scenes={"location_a": TrialScene(first_refs=("m01",), guidance="甲")})


class MaterialParsingTests(unittest.TestCase):
    def test_sections_ignore_file_header_and_keep_order(self):
        sections = parse_sections("文件头说明\n\n## [ending] 结局\n正文一\n\n## [ending] 结算\n正文二\n")
        self.assertEqual([(s.material_key, s.title, s.body) for s in sections],
                         [("ending", "结局", "正文一"), ("ending", "结算", "正文二")])

    def test_empty_section_body_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_sections("## [ending] 空\n\n## [ending] 有正文\n内容\n")

    def test_section_refers_to_missing_material(self):
        sections = parse_sections("## [endingx] 结局\n正文\n")
        with self.assertRaises(ValueError):
            check_materials({"endingx": ("endingx_summary_1",)}, {"ending": ()})

    def test_excerpts_are_numbered_per_material(self):
        excerpts, refs = build_excerpts(parse_sections("## [ending] 甲\n一\n\n## [ending] 乙\n二\n\n## [ending] 丙\n三\n"))
        self.assertEqual([item["id"] for item in excerpts],
                         ["ending_summary_1", "ending_summary_2", "ending_summary_3"])
        self.assertEqual(refs, {"ending": ("ending_summary_1", "ending_summary_2", "ending_summary_3")})

    def test_excerpt_locator_uses_the_material_title(self):
        excerpts, _ = build_excerpts(parse_sections("## [ending] 判定\n正文\n"), titles={"ending": "尾声与报酬"})
        self.assertEqual(excerpts[0]["locator"], "尾声与报酬 · 判定")

    def test_source_hash_covers_the_authored_file(self):
        source = read_source(("## [ending] 结局\n" + SUMMARY).encode())
        self.assertEqual(source.text_sha256, sha256(source.text.encode()).hexdigest())
        self.assertEqual(source.sections[0].material_key, "ending")


class MaterialReplacementTests(unittest.TestCase):
    def test_summary_replaces_the_quoted_body(self):
        materials = {"ending": TrialMaterial(title="尾声与报酬", description="结案", refs=("ending",)),
                     "ending_2": TrialMaterial(title="另载", description="另载", refs=("ending_2",))}
        apply_replacement(materials, {"ending": ("ending_summary_1", "ending_summary_2")})
        self.assertEqual(materials["ending"].refs, ("ending_summary_1", "ending_summary_2"))
        self.assertEqual(materials["ending"].title, "尾声与报酬")
        self.assertEqual(materials["ending_2"].refs, ("ending_2",))

    def test_replacement_keeps_the_quoted_ref_out_of_the_body(self):
        materials = {"ending": TrialMaterial(title="尾声与报酬", description="结案", refs=("ending",))}
        apply_replacement(materials, {"ending": ("ending_summary_1",)})
        self.assertNotIn("ending", materials["ending"].refs)


class MaterialBundleTests(unittest.TestCase):
    def test_summary_excerpt_binds_to_its_own_document(self):
        original = SourceExcerpt(id="m01", document_id="src_pdf", locator="原文", text=TRANSCRIPT)
        summary = SourceExcerpt(id="m01_summary_1", document_id="src_summary", locator="总结", text=SUMMARY)
        saved = bundle(original, summary)
        self.assertEqual([source.document.id for source in saved.sources], ["src_pdf", "src_summary"])
        self.assertEqual(saved.bundle_hash, saved.bundle_hash)

    def test_quote_from_the_other_document_is_rejected(self):
        original = SourceExcerpt(id="m01", document_id="src_pdf", locator="原文", text=TRANSCRIPT)
        mislabelled = SourceExcerpt(id="m01_bad", document_id="src_pdf", locator="原文", text=SUMMARY)
        with self.assertRaises(ValueError):
            bundle(original, mislabelled)

    def test_excerpt_naming_an_unknown_document_is_rejected(self):
        original = SourceExcerpt(id="m01", document_id="src_pdf", locator="原文", text=TRANSCRIPT)
        stray = SourceExcerpt(id="m01_stray", document_id="src_unknown", locator="来源不明", text=SUMMARY)
        with self.assertRaises(ValueError):
            bundle(original, stray)

    def test_single_source_bundle_still_loads(self):
        document = SourceDocument(id="src_pdf", path="sources/pdf/transcript.md", kind="original")
        definition = ScenarioPackage(
            scenario_id="summary_case", version="v1", title="无总结", package_kind="scenario",
            background=TRANSCRIPT, sources=(document,),
            excerpts=(SourceExcerpt(id="m01", document_id="src_pdf", locator="原文", text=TRANSCRIPT),),
            entities=(EntityDefinition(id="location_a", kind="location", name="甲", description="甲", source_refs=("m01",)),),
            phases=(PhaseDefinition(id="p1", title="一", goal="调查", completion_guidance="推进",
                                    free_investigation="自由", source_refs=("m01",)),),
            events=())
        saved = PDFTrialBundle(pdf_sha256=digest("pdf"), decomposition_sha256=digest("decomposition"),
                               definition=definition, sources=(released(document, TRANSCRIPT),),
                               scenes={"location_a": TrialScene(first_refs=("m01",), guidance="甲")})
        self.assertEqual(len(saved.sources), 1)


class MaterialFileTests(unittest.TestCase):
    def test_missing_file_keeps_the_transcript_alone(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(read_material_text(root, Path("materials/absent.md")), (None, None))

    def test_relative_path_is_recorded_repository_relative(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "materials" / "ending.md"
            path.parent.mkdir(parents=True)
            path.write_bytes("## [ending] 结局\n正文\n".encode())
            relative, source = read_material_text(root, Path("materials/ending.md"))
            self.assertEqual(relative, "materials/ending.md")
            self.assertEqual(source.sections[0].material_key, "ending")

    def test_file_outside_repository_is_rejected(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            path = Path(outside) / "ending.md"
            path.write_bytes("## [ending] 结局\n正文\n".encode())
            with self.assertRaises(ValueError):
                read_material_text(root, path)


if __name__ == "__main__":
    unittest.main()
