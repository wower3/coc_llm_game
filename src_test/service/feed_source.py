"""Revalidate completed server-approved output; no generic outbox projection."""

from dataclasses import dataclass

from src_test.domain.game.access import AccessDenied
from src_test.domain.game.feed import FeedConflict, FeedPayload
from src_test.domain.game.narration_work import NarrationWork
from src_test.domain.game.settlement import receipt_from_record, receipt_id
from src_test.domain.scenario.preparation import digest
from .harness.narration_context import audiences
from .harness.narration_runner import work_id
from .knowledge_projection import disclosure_knowledge_id, projection_for
from .memory_service import MemoryReader
from .runtime_history import read_history, read_states, rebuild_history


@dataclass(frozen=True)
class FeedSource:
    message: object
    payload: FeedPayload
    characters: tuple[str, ...]
    publication: object


class FeedSources:
    def __init__(self, work, session_id):
        self.work, self.session_id = work, session_id
        session = work.sessions.lock(session_id)
        self.reader = MemoryReader(work, session)
        history = read_history(work, session_id)
        rebuild_history(self.reader, history, state_version=session.state_version)
        known = projection_for(self.reader, history, read_states(work, session_id, namespaces=("character", "knowledge")),
            state_version=session.state_version)
        self.known = {grant.value.knowledge_id:grant for grant in known}
        self.state_version = session.state_version

    def resolve(self, message, user_id):
        if message is None or message.topic != "narration.ready" or user_id not in message.audience:
            raise AccessDenied("access denied")
        payload = FeedPayload.model_validate(message.payload)
        work, room = self.work, self.session_id
        row = work.states.get(room, "director", work_id(payload.turn_id))
        if row is None:
            raise FeedConflict("message has no completed narration")
        record = NarrationWork.model_validate(row.payload)
        receipt = receipt_from_record(work.events.get(room, record.receipt_id))
        narration = work.jobs.for_turn(room, payload.turn_id, "narration")
        publication = work.jobs.for_turn(room, payload.turn_id, "publication")
        turn = work.turns.get(room, payload.turn_id)
        if (message.session_id != room or row.session_id != room or record.session_id != room
                or record.turn_id != payload.turn_id or record.status != "completed"
                or receipt is None or receipt.receipt_id != receipt_id(room, payload.turn_id)
                or receipt.turn_id != payload.turn_id or receipt.state_version != record.state_version
                or payload.state_version != record.state_version or record.state_version > self.state_version
                or (receipt.release_id, receipt.bundle_hash) != (self.reader.release.release_id, self.reader.release.bundle_hash)
                or turn is None or turn.status != "completed" or turn.result_state_version != record.state_version
                or narration is None or narration.status != "succeeded"
                or narration.input_refs.get("settlement_event_id") != receipt.receipt_id
                or narration.result_refs.get("approved_narration_id") != record.approved_narration_id
                or publication is None or publication.status not in ("queued", "waiting", "succeeded")
                or tuple(group.character_ids for group in record.groups) != audiences(receipt)
                or len(record.message_ids) != len(record.groups) or len(record.recipient_users) != len(record.groups)):
            raise FeedConflict("message approval or runtime binding disagrees")
        approved = "narration-" + digest({"receipt":record.receipt_id,"profile":record.profile_hash,
            "groups":[{"characters":group.character_ids,"text":group.output_text,"mode":group.status} for group in record.groups]})
        expected_ids = tuple("narration-message-" + digest([approved, index]) for index in range(len(record.groups)))
        expected_refs = {"narration_job_id":narration.job_id,
            **{f"message_{index}":key for index,key in enumerate(expected_ids)}}
        if (record.approved_narration_id != approved or record.message_ids != expected_ids
                or publication.input_refs != expected_refs or message.message_id not in expected_ids):
            raise FeedConflict("message is not bound to its publication")
        for group in record.groups:
            current = [disclosure for disclosure in receipt.proposal.disclosures
                if tuple(sorted(disclosure.character_ids)) == group.character_ids]
            if group.status in ("approved_source", "fallback"):
                if group.output_text != "\n\n".join(disclosure.text for disclosure in current):
                    raise FeedConflict("approved source text changed")
            elif group.status == "approved":
                if (group.output_text != group.draft or not any(evaluation.result.verdict == "approve"
                        and evaluation.candidate_hash == digest(group.output_text) for evaluation in group.evaluations)):
                    raise FeedConflict("rewritten message has no saved approval")
            else:
                raise FeedConflict("message group is not approved")
        for index,disclosure in enumerate(receipt.proposal.disclosures):
            known = self.known.get(disclosure_knowledge_id(room, receipt.receipt_id, index))
            if (known is None or known.value.disclosed_text != disclosure.text
                    or known.value.character_ids != disclosure.character_ids):
                raise FeedConflict("message lacks matching authorized knowledge")
        index = expected_ids.index(message.message_id)
        group = record.groups[index]
        expected_payload = {"schema_version":"narration-message-1", "turn_id":record.turn_id,
            "state_version":record.state_version, "text":group.output_text}
        if message.payload != expected_payload or message.audience != record.recipient_users[index]:
            raise FeedConflict("outbox text or recipients differ from approved output")
        # Both original recipient identity and current character authority are required.
        # A later controller never acquires an old private message automatically.
        if not any((control := work.controls.get(room, character)) is not None
                and control.controller_user_id == user_id for character in group.character_ids):
            raise AccessDenied("access denied")
        return FeedSource(message, payload, group.character_ids, publication)
