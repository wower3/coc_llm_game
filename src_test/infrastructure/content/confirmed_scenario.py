"""Load exact human-confirmed snapshots; no publication or approval by file flag."""

from hashlib import sha256
import json
from pathlib import Path

from src_test.domain.scenario.releases import ConfirmedScenario, HumanConfirmation, ReleasedSource
from .scenario_loader import load_scenario_draft


def load_confirmed_scenario(review_path:Path, confirmation_path:Path, *, source_root:Path):
    root=Path(source_root).resolve()
    review=json.loads(Path(review_path).read_text(encoding="utf-8-sig"))
    confirmation=HumanConfirmation.model_validate_json(Path(confirmation_path).read_text(encoding="utf-8-sig"))
    relative=Path(review["package_path"])
    package_path=(root/relative).resolve()
    if relative.is_absolute() or not package_path.is_relative_to(root) or package_path.suffix.lower()!=".json":
        raise ValueError("reviewed package escapes source root")
    if package_path.stat().st_size>2000000:
        raise ValueError("package is too large")
    raw=package_path.read_bytes()
    if sha256(raw).hexdigest()!=confirmation.package_file_sha256 or review["package_file_sha256"]!=confirmation.package_file_sha256:
        raise ValueError("reviewed package file changed")
    if (review["scenario_id"]!=confirmation.scenario_id or review["version"]!=confirmation.version
            or review["package_content_sha256"]!=confirmation.package_content_sha256
            or review["source_files"]!=[s.model_dump() for s in confirmation.source_files]):
        raise ValueError("review manifest differs from confirmation")
    definition=load_scenario_draft(package_path,source_root=root)
    stamps={s.id:s for s in confirmation.source_files}
    sources=[]
    for document in definition.sources:
        path=(root/document.path).resolve()
        if not path.is_relative_to(root) or path.stat().st_size>1600000:
            raise ValueError("invalid source snapshot")
        stamp=stamps[document.id]
        if sha256(path.read_bytes()).hexdigest()!=stamp.file_sha256:
            raise ValueError("confirmed source file changed")
        sources.append(ReleasedSource(document=document,text=path.read_text(encoding="utf-8-sig"),
            file_sha256=stamp.file_sha256,text_sha256=stamp.text_sha256))
    return ConfirmedScenario(definition=definition,confirmation=confirmation,sources=tuple(sources))


def save_confirmed_bundle(bundle:ConfirmedScenario,path:Path):
    bundle=ConfirmedScenario.model_validate(bundle.model_dump())
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open("x",encoding="utf-8",newline="\n") as stream:
        stream.write(bundle.model_dump_json(indent=2)+"\n")
