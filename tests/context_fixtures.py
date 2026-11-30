"""Completed-run fixtures for read-only context; no actual transport or AI review."""

from hashlib import sha256
import json
from uuid import uuid4

from src_test.domain.game.contracts import PlayerCommand
from src_test.domain.game.storage import OutboxRecord
from src_test.domain.scenario.models import ScenarioPackage
from src_test.domain.scenario.preparation import digest
from src_test.domain.scenario.releases import ConfirmedScenario, ReleasedSource
from src_test.service.job_service import JobService, job_id
from src_test.service.settlement_service import SettlementService
from src_test.service.turn_service import TurnService
from tests.settlement_fixtures import TestReviewer, occurrence, proposal, revision


def source_variant(bundle, text, quote, *, goal=None, version=None):
    values=bundle.definition.model_dump(mode="json")
    values["excerpts"][0]["text"]=quote
    if version is not None:values["version"]=version
    if goal is not None:values["phases"][0]["goal"]=goal
    definition=ScenarioPackage.model_validate(values)
    text_hash=sha256(text.encode()).hexdigest()
    source=ReleasedSource(document=definition.sources[0],text=text,file_sha256=text_hash,text_sha256=text_hash)
    stamp=bundle.confirmation.source_files[0].model_copy(update={"file_sha256":text_hash,"text_sha256":text_hash})
    confirmation=bundle.confirmation.model_copy(update={"package_content_sha256":digest(definition.model_dump(mode="json")),
        "package_file_sha256":sha256(json.dumps(definition.model_dump(mode="json"),ensure_ascii=False).encode()).hexdigest(),
        "version":definition.version,"source_files":(stamp,)})
    return ConfirmedScenario(definition=definition,confirmation=confirmation,sources=(source,))


def begin_director(factory,player,room,*,message="继续调查，并查原文。",ttl=300):
    with factory() as work:version=work.sessions.get(room).state_version
    view=TurnService(factory).submit(player,room,"actor-a",PlayerCommand(command_id="ctx-"+uuid4().hex,
        expected_state_version=version,message=message))
    return JobService(factory).claim(room,job_id(room,view.turn_id,"director"),worker_id="test-context-director",
        ttl_seconds=ttl,expected_turn_revision=0)


def finish_output(factory, room, turn_id, player):
    """Test output receipts only; does not deliver anything to a user."""
    jobs=JobService(factory)
    claim=jobs.claim(room,job_id(room,turn_id,"narration"),worker_id="test-only-output",ttl_seconds=900)
    with factory() as work:
        _,publication=jobs.finish_narration_in(work,claim,approved_narration_id="test-only-output",
            approved_messages=(OutboxRecord(session_id=room,message_id="test-output-"+uuid4().hex,topic="test-only",
                payload={"text":"test-only output fixture, no transport"},audience=(player.user_id,)),))
        work.commit()
    claim=jobs.claim(room,publication.job_id,worker_id="test-only-output",ttl_seconds=900)
    with factory() as work:
        jobs.finish_in(work,claim,result_refs={"receipt_id":"test-only-no-transport"})
        work.commit()


def completed_protocol_turn(factory,player,room="room-a",*,ttl=300):
    claim=begin_director(factory,player,room,ttl=ttl)
    with factory() as work:turn=work.turns.get(room,claim.turn_id)
    plan=proposal(occurrence(),revision("phase-b-entry","phase_b","actual-a"),occurrence("actual-b","event_b"),
        {"kind":"grant_knowledge","value":{"knowledge_id":"own-knowledge","source_event_id":"actual-b",
            "disclosed_text":"active-character-known-detail","character_ids":["actor-a"]}},
        {"kind":"grant_knowledge","value":{"knowledge_id":"other-knowledge","source_event_id":"actual-a",
            "disclosed_text":"other-character-private-detail","character_ids":["actor-b"]}},version=turn.command.expected_state_version)
    receipt=SettlementService(factory,reviewer=TestReviewer()).settle(player,room,turn.turn_id,execution_id=turn.execution_id,
        expected_revision=turn.revision,proposal=plan)
    finish_output(factory,room,turn.turn_id,player)
    return receipt
