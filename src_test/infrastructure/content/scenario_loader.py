"""Read draft packages and verify quoted sources inside an explicit root."""

import json
from pathlib import Path

from src_test.domain.scenario.models import AnyScenarioPackage, parse_package


class SourceVerificationError(ValueError):
    """Source availability or quotation failed; this is not semantic approval."""


def load_scenario_draft(path: Path, *, source_root: Path) -> AnyScenarioPackage:
    package = parse_package(json.loads(Path(path).read_text(encoding="utf-8-sig")))
    root = Path(source_root).resolve()
    documents = {}
    for source in package.sources:
        resolved = (root / source.path).resolve()
        if not resolved.is_relative_to(root):
            raise SourceVerificationError(f"source escapes configured root: {source.id}")
        if not resolved.is_file():
            raise SourceVerificationError(f"source file is missing: {source.id}")
        if resolved.suffix.lower() not in {".txt", ".md"}:
            raise SourceVerificationError(f"resolved source is not text or Markdown: {source.id}")
        documents[source.id] = resolved.read_text(encoding="utf-8-sig")
    for excerpt in package.excerpts:
        if excerpt.text not in documents[excerpt.document_id]:
            raise SourceVerificationError(f"quoted text does not match source: {excerpt.id}")
    return package
