"""Bounded recovery protocol doubles. Never imported by runtime game routing."""

import json

from src_test.adapter.runtime_services import assemble_harness
from src_test.config.settings import DatabaseSettings, ModelSettings, Settings
from src_test.service.check_service import CheckService
from tests.check_fixtures import SequenceRandom
from tests.director_fixtures import ScriptedDirectorModel, draft_data
from tests.review_fixtures import review_reply
from tests.test_director_actions import call
from tests.test_narration_runner import verdict


APPROVED_TEXT = "程序恢复验证中已批准的一条信息。"


class CheckpointExit(BaseException):
    def __init__(self, code):
        self.code = code


def raise_checkpoint(code):
    raise CheckpointExit(code)


def protocol_settings():
    model = ModelSettings("test-only", "", "https://unused.invalid", 0.1, 0.1)
    return Settings(director=model, summary=model, database=DatabaseSettings("",3306,"","",""),
        max_model_calls=6, max_revisions=2, review=model, narration=model,narration_render_mode='model_rewrite')


def protocol_intent(source):
    return {"steps":[
        {"kind":"record_occurrence", "value":{"event_id":"recovery_record", "category":"observation",
            "description":"明确标记的恢复协议记录，无自然模型语义结论。",
            "evidence":[{"kind":"source_excerpt", "id":source}]}},
        {"kind":"grant_knowledge", "value":{"knowledge_id":"recovery_knowledge",
            "source_event_id":"recovery_record", "disclosed_text":APPROVED_TEXT, "character_ids":["actor-a"]}},
        {"kind":"update_world", "elapsed_minutes":1,
            "evidence":[{"kind":"game_event", "id":"recovery_record"}]}],
        "disclosures":[{"text":APPROVED_TEXT, "character_ids":["actor-a"], "source_event_ids":["recovery_record"]}]}


def recovery_harness(work, mode, *, checkpoint=raise_checkpoint, database=None, active_transactions=lambda:0,
                     source="ex_arrival", phase="phase_cemetery_visit"):
    initial = mode in ("normal", "crash_review")
    director = ScriptedDirectorModel([
        call("calculate_check", {"action_key":"sanity-once", "plan":{"kind":"sanity", "success_loss":"1", "failure_loss":"1"}}),
        call("propose_settlement", protocol_intent(source), "proposal"),
        {"content":json.dumps(draft_data(phase, source_ids=(source,)))}] if initial else [], database=database)
    review = ScriptedDirectorModel([review_reply(source=source)], database=database)
    narrator = ScriptedDirectorModel([{"content":APPROVED_TEXT}] if mode in ("normal", "crash_output") else [], database=database)
    output = ScriptedDirectorModel([], database=database)
    models = (director, review, narrator, output)

    def hook(role):
        def before(count, messages):
            assert active_transactions()==0, "model protocol invoked inside a transaction"
            if role == "review" and mode == "crash_review":
                checkpoint(71)
            if role == "output_review":
                if mode not in ("normal", "crash_output"):
                    raise AssertionError("output approval must be reused without another model call")
                frame = json.loads(messages[1]["content"])["authorized_input"]
                output.replies.append(verdict(frame["current_approved_disclosures"][0]["ref"]))
        return before
    for model, role in zip(models, ("director", "review", "narrator", "output_review")):
        model.hook = hook(role)
    harness = assemble_harness(work, protocol_settings(), director_model=director, review_model=review,
        narration_model=narrator, output_model=output, director_semantic_version=4)
    random = SequenceRandom(5, 0)
    harness.reviewed_director.director.actions.checks = CheckService(work, random_below=random)
    for runner in (harness.reviewed_director.director, harness.reviewed_director.reviewer, harness.narrator):
        runner.ttl_seconds = 900  # Remote test latency only; production defaults unchanged.
    if mode == "crash_output":
        harness.narrator._finish = lambda *args:checkpoint(73)
    return harness, models, random
