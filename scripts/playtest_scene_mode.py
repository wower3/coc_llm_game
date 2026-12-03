"""Build the scene-mode PDF trial from pinned sources and reviewed conditions."""
from hashlib import sha256
import json
from pathlib import Path
from src_test.domain.scenario.models import SceneScenarioPackage
from src_test.domain.scenario.releases import SceneTrialBundle

_RETENTION_PATH = Path(__file__).resolve().parents[1] / "scenarios/retention.json"
_RETENTION = json.loads(_RETENTION_PATH.read_text(encoding="utf-8"))["scene_playtest"]["kimball_missing_books"]
VERSION = _RETENTION["current"]
PREVIOUS_VERSION = _RETENTION["previous"]
SUPPORTED_VERSIONS = (VERSION, PREVIOUS_VERSION)
DRAFT_PATH=Path("scenarios/drafts/kimball_missing_books")/VERSION/"scene_conditions.json"


def load_scene_trial(root,source_dir,*,allow_draft=False,version=VERSION):
    from scripts.playtest_pdf import load_room_trial
    root,source_dir=Path(root),Path(source_dir)
    if version not in SUPPORTED_VERSIONS:
        raise ValueError("unknown scene conditions version")
    draft_path=DRAFT_PATH.parent.parent/version/"scene_conditions.json"
    raw=(root/draft_path).read_bytes();draft=json.loads(raw)
    if draft["version"] != version or (draft["status"] != "approved_for_trial" and not allow_draft):
        raise ValueError("scene conditions need review of this exact draft before a live trial")
    for name,expected in draft["source_bindings"].items():
        path=(root/name).resolve()
        if not path.is_relative_to(root.resolve()) or sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError("scene draft source binding changed")
    base=load_room_trial(root,source_dir,public_room_directory=True)
    values=base.definition.model_dump(mode="json")
    values.pop("phases")
    for group in ("events","hidden_checks"):
        for row in values.get(group,[]):row.pop("phase_id",None)
    values["constraints"]=[row for row in values["constraints"] if row["kind"]=="event"]
    values.update(schema_version="2.0",version=version,
        materials={key:item.model_dump(mode="json") for key,item in base.materials.items()},
        scenes=draft["scenes"],connections=draft["connections"])
    return SceneTrialBundle(pdf_sha256=base.pdf_sha256,decomposition_sha256=sha256(raw).hexdigest(),
        definition=SceneScenarioPackage.model_validate(values),sources=base.sources)
