"""Explicit local text import and exclusive, portable draft export."""

from hashlib import sha256
import json
from pathlib import Path

from src_test.domain.scenario.models import SourceDocument
from src_test.domain.scenario.preparation import PreparationRequest


def load_preparation_request(path: Path, *, source_root: Path):
    root = Path(source_root).resolve()
    value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    sources = []
    for item in value["sources"]:
        source = SourceDocument.model_validate(item)
        resolved = (root / source.path).resolve()
        if not resolved.is_relative_to(root) or not resolved.is_file() or resolved.suffix.lower() not in (".txt", ".md"):
            raise ValueError("source is not an allowed text file inside the import root")
        if resolved.stat().st_size > 800000:
            raise ValueError("source is too large")
        sources.append({**source.model_dump(), "text": resolved.read_text(encoding="utf-8-sig")})
    return PreparationRequest.model_validate({**value, "sources": sources})


def export_prepared_draft(draft, sources, *, directory: Path):
    """Create a new directory only. Source paths and the saved package stay identical."""
    target = Path(directory).resolve()
    by_id = {s.id: s for s in sources}
    if set(by_id) != {s.id for s in draft.package.sources}:
        raise ValueError("source snapshot set differs")
    for source in draft.package.sources:
        snapshot = by_id[source.id]
        if source.path != snapshot.path or draft.source_hashes[source.id] != sha256(snapshot.text.encode()).hexdigest():
            raise ValueError("source snapshot changed")
        if not (target / source.path).resolve().is_relative_to(target):
            raise ValueError("export escapes target")
    target.mkdir(parents=True, exist_ok=False)
    for source in sources:
        path = target / source.path
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8", newline="") as stream:
            stream.write(source.text)
    for name, value in (("scenario.json", draft.package.model_dump(mode="json")),
                        ("review.json", draft.model_dump(mode="json", exclude={"package"}))):
        with (target / name).open("x", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
    return target
