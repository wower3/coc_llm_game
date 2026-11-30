"""Program access and result projection for the registered memory script."""

from typing import Annotated

from pydantic import Field, StringConstraints

from src_test.domain.game.contracts import Contract, RecordID
from src_test.domain.game.director_actions import ActionRejected
from src_test.domain.game.summary import SummarySource, SummarySourcesQuery
from .script_capabilities import ScriptCapability
from .summary_memory import source_cursor


PAGE_SIZE = 20


class FilterSources(Contract):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)] | None = None
    after_ref: RecordID | None = None
    limit: int = Field(default=6, strict=True, ge=1, le=PAGE_SIZE)


class FilteredPositions(Contract):
    positions: Annotated[tuple[Annotated[int, Field(strict=True, ge=0, lt=PAGE_SIZE)], ...], Field(max_length=PAGE_SIZE)]
    consumed: int = Field(strict=True, ge=0, le=PAGE_SIZE)


def filter_sources(scope, claim, request, execute):
    query = SummarySourcesQuery(after_ref=request.after_ref, limit=PAGE_SIZE)
    page = scope.read(claim, "memory_sources", query).data
    rows = page["items"]
    # Represent source identity and audience as page-local groups.
    groups, candidates = {}, []
    for row in rows:
        origin = row.get("source_event_id") or tuple(row["source_event_ids"]) or row["reference"]["id"]
        audience = None if row["character_ids"] is None else tuple(row["character_ids"])
        key = (origin, audience, row["category"])
        candidates.append({"text": row["text"], "group": groups.setdefault(key, len(groups))})
    selection = execute({"rows": candidates, "text": request.text, "limit": request.limit})
    positions, consumed = selection.positions, selection.consumed
    if (not 0 <= consumed <= len(rows) or bool(consumed) != bool(rows)
            or len(positions) > request.limit or positions != tuple(sorted(set(positions)))
            or any(index >= consumed for index in positions)):
        raise ActionRejected("skill_script_invalid_selection")
    cursor = (source_cursor(SummarySource.model_validate(rows[consumed - 1]))
              if consumed < len(rows) else page["next_cursor"])
    actor = scope.frame.data["runtime_confirmed"]["active_character"]["character_id"]

    def describe(audience):
        if audience is None:
            return "仅主持"
        if actor in audience:
            return "当前调查员已获知" if len(audience) == 1 else "当前调查员与其他调查员已获知"
        return "其他调查员已获知"

    return scope.memory_source_view({"items": [rows[index] for index in positions], "next_cursor": cursor},
                                    describe_audience=describe)


MEMORY_SCRIPT = ScriptCapability("filter_memory_sources", "memory", "scripts/filter_sources.py",
                                FilterSources, FilteredPositions, filter_sources,
                                replaces_action="memory_sources")
