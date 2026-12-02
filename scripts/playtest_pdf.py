"""Adapt the pinned PDF decomposition for isolated playtesting."""

from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

from typing import Annotated
from pydantic import Field

from scripts.review_pdf_room_materials import VERSION as ROOM_MATERIAL_VERSION, assemble as assemble_room_materials
from src_test.domain.scenario.material_text import (
    MATERIAL_DOCUMENT_ID, MATERIAL_KIND, apply_replacement, build_excerpts, check_materials, read_source,
)
from src_test.domain.scenario.models import ScenarioPackage, SourceDocument
from src_test.domain.scenario.releases import (
    PDFRoomTrialBundle, PDFTrialBundle, SceneTrialBundle, ReleasedSource, ScenarioConflict, ScenarioRelease, TrialMaterial, TrialScene,
)
from src_test.infrastructure.database.release_repository import MySQLReleases
from src_test.service.scenario_service import ScenarioService


PDF_VERSION = "0.2.6-pdf-clean-draft.1"
PDF_DRAFT = Path("scenarios/drafts/kimball_missing_books") / PDF_VERSION / "decomposition.json"
MATERIAL_TEXT_PATH = Path("scenarios/materials/kimball_missing_books/ending.md")
TRIAL_NAMESPACE = "coc_pt_pdf_"


class PDFTrialRelease(ScenarioRelease):
    bundle: Annotated[PDFRoomTrialBundle | PDFTrialBundle | SceneTrialBundle, Field(discriminator="kind")] = Field(repr=False)

    @property
    def scope(self):
        return "trial"


class PDFTrialReleases(MySQLReleases):
    release_type = PDFTrialRelease


@contextmanager
def pdf_work(unit, pool, namespace):
    if not namespace.prefix.startswith(TRIAL_NAMESPACE):
        raise ValueError("PDF trial storage must use its own namespace")
    with unit(pool, namespace=namespace) as work:
        work.releases = PDFTrialReleases(work)
        yield work


def import_pdf_trial(work, actor, bundle):
    with work() as db:
        ScenarioService.account(db, actor, exclusive=True)
        definition = bundle.definition
        saved = db.releases.get(actor.user_id, definition.scenario_id, definition.version)
        if saved is None:
            saved = PDFTrialRelease(release_id="pdf-trial-" + uuid4().hex, imported_by_user_id=actor.user_id,
                                    published_at=db.releases.now(), bundle_hash=bundle.bundle_hash, bundle=bundle)
            db.releases.add(saved)
        elif saved.bundle_hash != bundle.bundle_hash:
            raise ScenarioConflict("PDF trial changed; use a new test instance")
        db.commit()
        return ScenarioService.summary(saved)


def load_pdf_trial(root, source_dir):
    raw = (root / PDF_DRAFT).read_bytes()
    draft = json.loads(raw)
    if draft["version"] != PDF_VERSION or draft["status"] != "awaiting_human_review":
        raise ValueError("unexpected PDF decomposition status or version")
    basis = draft["basis"]
    pdf_sha = sha256((source_dir / basis["pdf"]).read_bytes()).hexdigest()
    transcript = (source_dir / basis["transcript"]).read_bytes()
    transcript_sha = sha256(transcript).hexdigest()
    if (pdf_sha, transcript_sha) != (basis["pdf_sha256"], basis["transcript_sha256"]):
        raise ValueError("PDF or transcript does not match the decomposition")
    text = transcript.decode("utf-8-sig").replace("\r\n", "\n")
    lines = text.splitlines()
    if len(lines) != basis["transcript_lines"]:
        raise ValueError("transcript line count does not match the decomposition")

    document = {"id": "src_pdf", "kind": "original", "path": "sources/pdf/" + basis["transcript"]}
    by_id = {material["id"]: material for material in draft["materials"]}
    excerpts, refs_by_material = [], {}
    for material in by_id.values():
        refs = []
        for index, span in enumerate(material["source_ranges"]):
            first, last = span["first_line"], span["last_line"]
            if not 1 <= first <= last <= len(lines):
                raise ValueError("PDF material range lies outside the transcript")
            ref = material["id"] if index == 0 else f'{material["id"]}_{index + 1}'
            refs.append(ref)
            excerpts.append({"id": ref, "document_id": document["id"], "locator": material["title"],
                             "text": "\n".join(lines[first - 1:last])})
        refs_by_material[material["id"]] = tuple(refs)

    def refs(material_ids):
        return tuple(dict.fromkeys(ref for key in material_ids for ref in refs_by_material[key]))

    scenes = {}
    entities = []
    for scene in draft["scenes"]:
        local = scene["first_packet_materials"]
        optional = scene["query_materials"]
        guidance = [scene["title"], scene["state_selection"]]
        for key in local:
            material = by_id[key]
            guidance.append(f"[{key}] {material['title']}。披露范围：{material['audience']}。")
            guidance.extend(part["text"] for part in material["sections"])
        labels = "、".join(f"[{key}] {by_id[key]['title']}" for key in optional)
        if labels:
            guidance.append("可按需查阅 " + labels + "。")
        scenes[scene["location_id"]] = TrialScene(first_refs=refs(local), guidance="\n".join(guidance))
        entities.append({"id": scene["location_id"], "kind": "location", "name": scene["title"],
                         "description": scene["state_selection"], "source_refs": refs((*local, *optional))})

    kinds = {"NPC": "character", "生物": "creature", "物品": "item", "通路物件": "item", "线索载体": "item"}
    entities.extend({"id": row["id"], "kind": kinds[row["kind"]], "name": row["title"],
                     "description": row["scope"], "source_refs": refs((row["material"],))} for row in draft["entities"])
    phase_guidance, event_guidance = {}, {}
    for order in draft["constraints"]:
        guide = phase_guidance if order["kind"] == "phase" else event_guidance
        key = order["before"] if order["kind"] == "phase" else order["after"]
        guide.setdefault(key, []).append(f'{order["title"]}。{order["scope"]}')
    phases = [{"id": row["id"], "title": row["title"], "goal": row["entry"], "free_investigation": row["play"],
               "completion_guidance": "\n".join((row["advance"], *phase_guidance.get(row["id"], ()))),
               "source_refs": refs(row["materials"])} for row in draft["phases"]]
    material_phase = {"开局": "free", "初期调查": "free", "聚焦行动": "focus", "接触与收尾": "contact"}
    cross_phase = {"evt_arrival": "free", "evt_close": "free", "evt_rewards": "end"}
    events = [{"id": row["id"], "title": row["title"],
               "phase_id": cross_phase.get(row["id"], material_phase[by_id[row["material"]]["group"]]),
               "description": "\n".join((row["scope"], *event_guidance.get(row["id"], ()))),
               "source_refs": refs((row["material"],)), "occurrence": "repeatable"}
              for row in draft["events"]]
    background = next(row["text"] for row in excerpts if row["id"] == "m02")
    definition = ScenarioPackage.model_validate({"scenario_id": draft["scenario_id"], "version": draft["version"],
        "title": draft["title"], "package_kind": "scenario", "background": background, "sources": [document],
        "excerpts": excerpts, "entities": entities, "phases": phases, "events": events})
    return PDFTrialBundle(pdf_sha256=pdf_sha, decomposition_sha256=sha256(raw).hexdigest(),
        definition=definition, scenes=scenes, sources=(ReleasedSource(document=document, text=text,
            file_sha256=transcript_sha, text_sha256=sha256(text.encode()).hexdigest()),))


def read_material_text(root, path=MATERIAL_TEXT_PATH):
    """Optional summarised materials; a missing file leaves every material quoted from the transcript."""
    root, path = Path(root), Path(path)
    resolved = path if path.is_absolute() else root / path
    if not resolved.exists():
        return None, None
    try:
        relative = resolved.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        raise ValueError("material text file must live inside the repository") from None
    return relative, read_source(resolved.read_bytes())


def load_room_trial(root, source_dir, *, public_room_directory=False, material_text_path=MATERIAL_TEXT_PATH):
    base = load_pdf_trial(root, source_dir)
    path = root / PDF_DRAFT.parent.parent / ROOM_MATERIAL_VERSION / "materials.json"
    raw = path.read_bytes()
    draft = json.loads(raw)
    if draft != assemble_room_materials(source_dir):
        raise ValueError("PDF room materials differ from the pinned source and review draft")
    excerpts, materials, ranges = [], {}, []
    for key, material in draft["materials"].items():
        refs = []
        for index, part in enumerate(material["parts"], 1):
            ref = key if index == 1 else f"{key}_{index}"
            excerpts.append({"id": ref, "document_id": "src_pdf", "locator": material["title"], "text": part["text"].strip()})
            ranges.append((ref, part["first_line"], part["last_line"]))
            refs.append(ref)
        materials[key] = TrialMaterial(title=material["title"], description=material["description"], refs=refs,
                                       map_text=material.get("map", {}).get("text"))

    definition = base.definition.model_dump(mode="json")
    sources = base.sources
    relative, summary = read_material_text(root, material_text_path)
    if summary is not None:
        # A summarised material replaces the quoted body as the material's text; the
        # quoted excerpts stay in the release beside it as the verbatim layer.
        extra, refs_by_material = build_excerpts(
            summary.sections, titles={key: value["title"] for key, value in draft["materials"].items()})
        check_materials(refs_by_material, draft["materials"])
        document = SourceDocument(id=MATERIAL_DOCUMENT_ID, kind=MATERIAL_KIND, path=relative)
        excerpts.extend(extra)
        apply_replacement(materials, refs_by_material)
        definition["sources"].append(document.model_dump(mode="json"))
        sources = (*base.sources, ReleasedSource(document=document, text=summary.text,
            file_sha256=summary.file_sha256, text_sha256=summary.text_sha256))

    def refs(keys):
        return tuple(dict.fromkeys(ref for key in keys for ref in materials[key].refs))

    scenes = {key: TrialScene(first_refs=refs(room["first"]), guidance=room["title"])
              for key, room in draft["rooms"].items()}
    old_materials = json.loads((root / PDF_DRAFT).read_text(encoding="utf-8"))["materials"]
    ref_updates = {}
    for material in old_materials:
        for index, part in enumerate(material["source_ranges"], 1):
            key = material["id"] if index == 1 else f'{material["id"]}_{index}'
            ref_updates[key] = [ref for ref, first, last in ranges
                                if first <= part["last_line"] and last >= part["first_line"]]
    for collection in ("entities", "phases", "events"):
        for item in definition[collection]:
            item["source_refs"] = list(dict.fromkeys(ref for old in item["source_refs"] for ref in ref_updates[old]))
    old_ids = {entity.id for entity in base.definition.entities}
    for key, room in draft["rooms"].items():
        if key not in old_ids:
            definition["entities"].append({"id": key, "kind": "location", "name": room["title"],
                                          "description": room["title"], "source_refs": scenes[key].first_refs})
    definition.update(version=draft["version"], excerpts=excerpts)
    public_rooms = {}
    if public_room_directory:
        catalog_path = root / PDF_DRAFT.parent.parent / "0.2.3-pdf-materials-draft.1" / "material_catalog.json"
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        directions = next(item for item in catalog["shared_materials"] if item["id"] == "free_directions")
        public_rooms[directions["phase_id"]] = tuple(item["location_id"] for item in directions["directions"])
    return PDFRoomTrialBundle(pdf_sha256=base.pdf_sha256, decomposition_sha256=sha256(raw).hexdigest(),
        definition=ScenarioPackage.model_validate(definition), sources=sources, scenes=scenes, materials=materials,
        room_directory={key: room["directory"] for key, room in draft["rooms"].items()},
        phase_directory={key: phase["directory"] for key, phase in draft["phases"].items()}, public_rooms=public_rooms)
