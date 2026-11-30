"""Explicit synthetic calculations / review doubles, not a scenario route."""
from contextlib import nullcontext
from src_test.domain.game.checks import CheckRequest
from src_test.domain.game.contracts import PlayerCommand
from src_test.domain.game.feed import FeedAcknowledgement
from src_test.service.check_service import CheckService
from src_test.service.feed_service import FeedService
from src_test.service.game_service import GameService
from src_test.service.harness.narration_runner import NarrationRunner
from src_test.service.job_service import JobExecution, JobService, job_id
from src_test.service.settlement_service import SettlementService
from src_test.service.turn_service import TurnService
from tests.check_fixtures import SequenceRandom
from tests.director_fixtures import ScriptedDirectorModel
from tests.dossier_fixtures import dossier_fixture
from tests.settlement_fixtures import TestReviewer, occurrence, proposal


def render_turn(work_factory, turn_id, room="room-a"):
    jobs = JobService(work_factory)
    claim = jobs.claim(room, job_id(room, turn_id, "narration"), worker_id="presentation-test", ttl_seconds=900)
    models = [ScriptedDirectorModel([]), ScriptedDirectorModel([])]
    result = NarrationRunner(work_factory, *models).run(JobExecution(jobs, claim))
    assert result.status == "completed" and all(model.calls == 0 for model in models)


def finish_demo_turn(db, player, run, *, hidden=False, disclose=True, move=True, clue="检定已完成。（演示）", confirmation_request_id=None, observe=None):
    observe = observe or (lambda _name: nullcontext())
    room = run.session_id
    with observe('worker_check'):
        result = CheckService(db.work, random_below=SequenceRandom(0, 0)).resolve(room, run.turn_id,
            execution_id=run.execution_id, expected_revision=run.revision,
            request=CheckRequest(action_id="demo-sanity", hidden=hidden, confirmation_request_id=confirmation_request_id,
                plan={"kind": "sanity", "success_loss": "0", "failure_loss": "2"}))
    key = "result-" + run.turn_id
    steps = [occurrence(key, None, category="rule_result", evidence=[{"kind": "check_result", "id": result.check_id}])]
    if move:
        with db.work() as work:
            current = work.states.get(room, "character", "actor-a").payload["current"]["location_id"]
        destination = "loc_y" if current != "loc_y" else "loc_x"
        steps.append({"kind": "move_character", "character_id": "actor-a", "from_location_id": current,
            "to_location_id": destination, "evidence": [{"kind": "game_event", "id": key}]})
    disclosures = [{"text": clue, "character_ids": ["actor-a"], "source_event_ids": [key]}] if disclose else []
    with observe('worker_settlement'):
        receipt = SettlementService(db.work, reviewer=TestReviewer()).settle(player, room, run.turn_id,
            execution_id=run.execution_id, expected_revision=run.revision,
            proposal=proposal(*steps, checks=(result.check_id,), version=run.command.expected_state_version,
                key="proposal-" + run.turn_id, disclosures=disclosures))
    with observe('worker_narration'):
        render_turn(db.work, run.turn_id, room)
    return receipt, result


def presentation_fixture(*, hidden=False, disclose=True, move=True):
    db, owner, player, other, _ = dossier_fixture(include_other=False, render=True)
    feeds = FeedService(db.work)
    for message in feeds.page(player, "room-a").items:
        feeds.acknowledge(player, "room-a", message.message_id, FeedAcknowledgement(receipt_token=message.receipt_token))
    version = db.data["sessions"]["room-a"].state_version
    view = GameService(db.work).submit(player, "room-a", "actor-a", PlayerCommand(
        command_id="presentation-fixture", expected_state_version=version, message="演示动作"))
    run = TurnService(db.work).start("room-a", view.turn_id, expected_revision=view.revision)
    receipt, check = finish_demo_turn(db, player, run, hidden=hidden, disclose=disclose, move=move)
    messages = [row for row in db.data["outbox"].values() if row.payload.get("turn_id") == run.turn_id]
    return db, owner, player, other, receipt, check, messages


def scene_bindings(receipt):
    return {(receipt.release_id, receipt.bundle_hash, "loc_y"): "archive-interior",
        (receipt.release_id, receipt.bundle_hash, "loc_x"): "archive-night"}
