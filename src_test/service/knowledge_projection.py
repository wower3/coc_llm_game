"""Exact, audience-bound knowledge rebuilt from committed approval and legacy grants.

This module never interprets prose, promotes a claim, writes state or infers delivery.
Mixed provenance stays mixed; context replies are communications, not occurrences.
"""

from src_test.domain.game.memory import (
    DisclosedInformation, DisclosureKnowledge, DisclosureKnowledgeInput, KnowledgeGrant,
    KnowledgeSource, KnownInformation, MemoryConflict,
)
from src_test.domain.game.settlement import receipt_from_record, receipt_id
from src_test.domain.scenario.preparation import digest
from .memory_service import occurrence_from_record


PROJECTION_VERSION = "approved-knowledge-1"


def disclosure_knowledge_id(session_id, approved_receipt_id, index):
    return "disclosed-" + digest([session_id, approved_receipt_id, index])


def project_knowledge(*, session_id, release_id, bundle_hash, state_version, history, states):
    """Caller supplies the same locked room/release snapshot used for authorization."""
    occurrences, receipts, previous_sequence, event_ids = {}, [], 0, set()
    for row in history:
        if (row.session_id != session_id or row.state_version > state_version
                or row.sequence <= previous_sequence or row.event_id in event_ids):
            raise MemoryConflict("knowledge history scope or order disagrees")
        previous_sequence = row.sequence
        event_ids.add(row.event_id)
        if row.payload.get("record_type") == "occurrence":
            occurrences[row.event_id] = occurrence_from_record(row)
        elif row.payload.get("record_type") == "settlement_receipt":
            receipt = receipt_from_record(row)
            if (receipt.receipt_id != receipt_id(session_id, receipt.turn_id)
                    or (receipt.release_id, receipt.bundle_hash) != (release_id, bundle_hash)):
                raise MemoryConflict("knowledge approval release or identity disagrees")
            receipts.append((row.sequence, receipt))
    if any(row.session_id != session_id for row in states):
        raise MemoryConflict("knowledge state belongs to another room")
    characters = {row.entity_id for row in states if row.namespace == "character"}
    result, used_ids = [], set()
    for row in states:
        if row.namespace != "knowledge":
            continue
        grant = KnowledgeGrant.model_validate(row.payload)
        source = occurrences.get(grant.value.source_event_id)
        if (grant.session_id != session_id or grant.value.knowledge_id != row.entity_id
                or grant.state_version > state_version or source is None
                or source.state_version > grant.state_version or source.value.category != grant.category
                or not set(grant.value.character_ids) <= characters or row.entity_id in used_ids):
            raise MemoryConflict("knowledge grant does not match room evidence")
        used_ids.add(row.entity_id)
        result.append(grant)
    for sequence, receipt in receipts:
        for index, disclosure in enumerate(receipt.proposal.disclosures):
            if not set(disclosure.character_ids) <= characters:
                raise MemoryConflict("knowledge disclosure audience is not in this room")
            sources = []
            for event_id in disclosure.source_event_ids:
                source = occurrences.get(event_id)
                if (source is None or source.sequence >= sequence
                        or source.state_version > receipt.state_version):
                    raise MemoryConflict("knowledge disclosure source is missing or later than approval")
                sources.append(KnowledgeSource(source_event_id=event_id, category=source.value.category))
            if disclosure.context_basis is not None:
                if (receipt.proposal.steps or receipt.proposal.check_ids
                        or disclosure.character_ids != (receipt.character_id,)):
                    raise MemoryConflict("knowledge context reply has effects or a different audience")
                category = "context_reply"
            else:
                categories = {source.category for source in sources}
                category = next(iter(categories)) if len(categories) == 1 else "mixed"
            key = disclosure_knowledge_id(session_id, receipt.receipt_id, index)
            if key in used_ids:
                raise MemoryConflict("knowledge projection identity collision")
            used_ids.add(key)
            result.append(DisclosureKnowledge(session_id=session_id, turn_id=receipt.turn_id,
                state_version=receipt.state_version, receipt_id=receipt.receipt_id,
                proposal_hash=receipt.proposal_hash, disclosure_index=index, sequence=sequence, category=category,
                value=DisclosureKnowledgeInput(knowledge_id=key, disclosed_text=disclosure.text,
                    character_ids=disclosure.character_ids, sources=tuple(sources), context_basis=disclosure.context_basis)))
    return tuple(sorted(result, key=lambda grant: grant.value.knowledge_id))


def public_information(grant):
    if isinstance(grant, KnowledgeGrant):
        return KnownInformation(knowledge_id=grant.value.knowledge_id, category=grant.category,
            text=grant.value.disclosed_text, source_event_id=grant.value.source_event_id)
    return DisclosedInformation(knowledge_id=grant.value.knowledge_id, category=grant.category,
        text=grant.value.disclosed_text, source_event_ids=tuple(source.source_event_id for source in grant.value.sources),
        source_categories=grant.value.sources, context_basis=grant.value.context_basis)


def projection_for(reader, history, states, *, state_version):
    return project_knowledge(session_id=reader.session_id, release_id=reader.release.release_id,
        bundle_hash=reader.release.bundle_hash, state_version=state_version, history=history, states=states)
