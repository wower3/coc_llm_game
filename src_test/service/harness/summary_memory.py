"""Agent-authored GM notes with re-resolved sources and exact audience projections."""

from pydantic import ValidationError

from src_test.domain.game.summary import (
    SummaryConflict, SummaryLimits, SummaryRecipe, SummaryReference, SummarySave, SummarySource,
)
from src_test.domain.game.memory import KnowledgeGrant
from src_test.domain.scenario.preparation import digest
from src_test.service.memory_service import occurrence_from_record
from src_test.service.runtime_history import read_states
from src_test.service.knowledge_projection import projection_for
from .context_manager import encode


PREFIX = "memory-summary-"


def source_cursor(source):
    return "source-" + digest([source.reference.kind, source.reference.id])


def recipe_id(session_id, release_id, bundle_hash, items):
    return PREFIX + digest([session_id, release_id, bundle_hash, [i.model_dump(mode="json") for i in items]])


class SummaryMemory:
    def __init__(self, limits=None):
        self.limits = limits or SummaryLimits()

    def sources_in(self, work, reader, history, ledger):
        if len(history) > self.limits.max_scan_records:
            raise SummaryConflict("summary_history_scan_budget")
        sources = []
        for row in history:
            if row.payload.get("record_type") != "occurrence":
                continue
            item = occurrence_from_record(row)
            if item.session_id != reader.session_id:
                raise SummaryConflict("summary_source_room_disagrees")
            sources.append(SummarySource(reference=SummaryReference(kind="occurrence", id=row.event_id,
                content_hash=digest(item.model_dump(mode="json"))), source_event_id=row.event_id,
                sequence=item.sequence, category=item.value.category, text=item.value.description))
        # Only reviewed disclosed_text is eligible for audience reconstruction.
        rows = read_states(work, reader.session_id, namespaces=("knowledge",))
        if len(rows) + len(history) > self.limits.max_scan_records:
            raise SummaryConflict("summary_source_scan_budget")
        state_version = work.sessions.get(reader.session_id).state_version
        states = read_states(work, reader.session_id)
        for grant in projection_for(reader, history, states, state_version=state_version):
            if grant.state_version > state_version:
                raise SummaryConflict("summary_knowledge_ahead_of_room")
            if isinstance(grant, KnowledgeGrant):
                original = reader.occurrence(grant.value.source_event_id)
                value = {"grant": grant.model_dump(mode="json"), "source": original.model_dump(mode="json")}
                source_event_id, source_event_ids, sequence = grant.value.source_event_id, (), original.sequence
            else:
                originals = [reader.occurrence(source.source_event_id) for source in grant.value.sources]
                value = {"disclosure":grant.model_dump(mode="json"),
                    "sources":[original.model_dump(mode="json") for original in originals]}
                source_event_id, source_event_ids, sequence = None, tuple(source.value.event_id for source in originals), grant.sequence
            sources.append(SummarySource(reference=SummaryReference(kind="knowledge", id=grant.value.knowledge_id,
                content_hash=digest(value)), source_event_id=source_event_id, source_event_ids=source_event_ids,
                sequence=sequence, category=grant.category, text=grant.value.disclosed_text,
                character_ids=tuple(sorted(grant.value.character_ids))))
        if len(sources) > self.limits.max_scan_records:
            raise SummaryConflict("summary_source_scan_budget")
        return tuple(sorted(sources, key=lambda s: (s.sequence, s.reference.kind, s.reference.id)))

    def recipes_in(self, work, session_id):
        result, cursor = [], PREFIX
        while True:
            rows = work.states.list(session_id, "director", after_entity_id=cursor, limit=100)
            for row in rows:
                if not row.entity_id.startswith(PREFIX):
                    return tuple(result)
                result.append(row)
                if len(result) > self.limits.max_saved:
                    raise SummaryConflict("summary_catalog_budget")
            if len(rows) < 100:
                return tuple(result)
            cursor = rows[-1].entity_id

    @staticmethod
    def resolve(recipe, reader, history, sources):
        if (recipe.session_id, recipe.release_id, recipe.bundle_hash) != (
                reader.session_id, reader.release.release_id, reader.release.bundle_hash):
            raise SummaryConflict("summary_release_or_room_changed")
        if recipe.summary_id != recipe_id(recipe.session_id, recipe.release_id, recipe.bundle_hash, recipe.items):
            raise SummaryConflict("summary_recipe_content_changed")
        # A recipe does not freeze progress. Old, valid sources remain useful.
        boundary = max((r.sequence for r in history), default=0)
        if recipe.history_through_sequence > boundary:
            raise SummaryConflict("summary_history_boundary_missing")
        by_key = {(s.reference.kind, s.reference.id): s for s in sources}
        selected = []
        for item in recipe.items:
            records = []
            for ref in item.sources:
                source = by_key.get((ref.kind, ref.id))
                if (source is None or source.reference != ref
                        or source.sequence > recipe.history_through_sequence):
                    raise SummaryConflict("summary_source_missing_or_changed")
                records.append(source)
            audience = None
            if all(s.character_ids is not None for s in records):
                audience = sorted(set.intersection(*(set(s.character_ids) for s in records)))
            selected.append({"note": item.note, "categories": list(dict.fromkeys(s.category for s in records)),
                "source_character_ids": audience, "source_refs": [s.reference.model_dump() for s in records],
                "source_event_ids": list(dict.fromkeys(event_id for s in records
                    for event_id in ((s.source_event_id,) if s.source_event_id is not None else s.source_event_ids)))})
        return {"material_kind": "agent_summary_not_authoritative", "summary_id": recipe.summary_id,
            "base_state_version": recipe.base_state_version, "history_through_sequence": recipe.history_through_sequence,
            "items": selected, "progress_authority": "read_runtime_confirmed_progress_each_turn"}

    def rebuild_in(self, work, reader, history, ledger, row, *, sources=None):
        recipe = SummaryRecipe.model_validate(row.payload)
        if (row.session_id, row.entity_id, row.namespace) != (reader.session_id, recipe.summary_id, "director"):
            raise SummaryConflict("summary_storage_identity_disagrees")
        if recipe.base_state_version > work.sessions.get(reader.session_id).state_version:
            raise SummaryConflict("summary_state_ahead_of_room")
        return self.resolve(recipe, reader, history,
            self.sources_in(work, reader, history, ledger) if sources is None else sources)

    def save_in(self, work, turn, reader, history, ledger, request):
        request = SummarySave.model_validate(request.model_dump())
        if len(encode(request.model_dump(mode="json"))) > self.limits.max_summary_chars:
            raise SummaryConflict("summary_size_budget")
        sid = recipe_id(reader.session_id, reader.release.release_id, reader.release.bundle_hash, request.items)
        row = work.states.get(reader.session_id, "director", sid, for_update=True)
        if row is not None:
            return self.rebuild_in(work, reader, history, ledger, row)
        if len(self.recipes_in(work, reader.session_id)) >= self.limits.max_saved:
            raise SummaryConflict("summary_catalog_budget")
        recipe = SummaryRecipe(summary_id=sid, session_id=reader.session_id, release_id=reader.release.release_id,
            bundle_hash=reader.release.bundle_hash, created_turn_id=turn.turn_id,
            base_state_version=turn.command.expected_state_version,
            history_through_sequence=max((r.sequence for r in history), default=0), items=request.items)
        view = self.resolve(recipe, reader, history, self.sources_in(work, reader, history, ledger))
        work.states.put(reader.session_id, "director", sid, recipe.model_dump(mode="json"))
        return view

    def initial_in(self, work, reader, history, ledger):
        rows = self.recipes_in(work, reader.session_id)
        valid, invalid = [], 0
        sources = self.sources_in(work, reader, history, ledger)
        for row in rows:
            try:
                value = self.rebuild_in(work, reader, history, ledger, row, sources=sources)
            except (SummaryConflict, ValidationError):
                invalid += 1
                continue
            valid.append(value)
        # Sort only validated values; corrupt metadata cannot break live context.
        valid.sort(key=lambda v: (-v["base_state_version"], v["summary_id"]))
        return valid[:self.limits.initial_summaries], invalid, len(rows)

    def audience_in(self, work, reader, history, ledger, row, character_ids):
        """Internal exact-text projection; caller must establish room/actor authority.

        Never return semantic notes, GM event bodies, or their private references.
        This is authorized knowledge, not a delivery log or narrator input adapter.
        """
        audience = tuple(sorted(character_ids))
        if not audience or len(audience) != len(set(audience)):
            raise SummaryConflict("invalid_summary_audience")
        sources = self.sources_in(work, reader, history, ledger)
        self.rebuild_in(work, reader, history, ledger, row, sources=sources)
        recipe = SummaryRecipe.model_validate(row.payload)
        refs = {(r.kind, r.id) for i in recipe.items for r in i.sources}
        texts = list(dict.fromkeys(s.text for s in sources if (s.reference.kind, s.reference.id) in refs
            and s.character_ids is not None and set(audience) <= set(s.character_ids)))
        return {"material_kind": "exact_authorized_knowledge_not_delivery_log", "texts": texts}
