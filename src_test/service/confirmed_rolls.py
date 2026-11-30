"""Durable steps of one authorized rules operation."""

from typing import Annotated

from pydantic import Field, StrictBool, StringConstraints

from src_test.domain.game.checks import CheckConflict, CheckOutcome, CheckRequest
from src_test.domain.game.contracts import Contract, RecordID
from src_test.domain.game.gameplay import PublicRoll
from src_test.domain.scenario.preparation import digest


def confirmation_binding(request):
    data = request.model_dump(mode="json")
    data.pop("confirmation_request_id")
    return {"check_action_id": request.action_id, "check_plan_hash": digest(data)}


def verify_confirmation(work, turn, request, request_id, *, step=None, required=None):
    record = work.confirmations.get(turn.session_id, request_id)
    binding = confirmation_binding(request)
    if step is not None:
        binding["check_step"] = step
    if (record is None or record.turn_id != turn.turn_id or record.user_id != turn.user_id
            or record.character_id != turn.character_id or record.decision is None
            or record.expected_state_version != turn.command.expected_state_version
            or record.answered_at is None or not record.required and record.answered_at >= record.expires_at
            or required is not None and record.required != required
            or any(record.private_payload.get(key) != value for key, value in binding.items())):
        raise CheckConflict("confirmation does not authorize this calculation")
    return record.decision


ExplanationText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


class RollExplanation(Contract):
    goal: ExplanationText
    reason: ExplanationText | None = None
    pushed_from: RecordID | None = None
    risk: ExplanationText | None = None
    push: StrictBool = False


class RollWork(Contract):
    request: CheckRequest
    confirmations: dict[str, RecordID] = Field(default_factory=dict)
    outcomes: dict[str, CheckOutcome] = Field(default_factory=dict)
    views: tuple[PublicRoll, ...] = ()
    cancelled: bool = False
    finished: bool = False
    explanation: RollExplanation | None = None
    required: StrictBool = False
    enforce_required: StrictBool = False


class TurnRolls(Contract):
    operations: tuple[RollWork, ...] = ()

    @staticmethod
    def key(turn_id):
        return "turn-rolls-" + digest(turn_id)

    @classmethod
    def read(cls, work, turn, *, for_update=False):
        row = work.states.get(turn.session_id, "director", cls.key(turn.turn_id), for_update=for_update)
        return row, cls.model_validate(row.payload) if row else cls()


class AwaitRoll(Exception):
    def __init__(self, step, label, required=False):
        self.step, self.label, self.required = step, label, required


class ConfirmedRolls:
    def __init__(self, work, turn, saved):
        self.work, self.turn, self.saved = work, turn, saved
        self.outcomes = dict(saved.outcomes)
        self.views = []
        self.cancelled = saved.cancelled

    def test(self, step, label, compute, *, required=False):
        required = self.saved.enforce_required and (self.saved.required or required)
        request_id = self.saved.confirmations.get(step)
        if request_id is None:
            raise AwaitRoll(step, label, required)
        if verify_confirmation(self.work, self.turn, self.saved.request, request_id, step=step, required=required) == "cancel":
            self.cancelled = True
            return None
        return self.number(step, label, compute)

    def number(self, step, label, compute):
        if step not in self.outcomes:
            value = compute()
            self.outcomes[step] = CheckOutcome.model_validate(value.model_dump())
        outcome = self.outcomes[step]
        self.views.append(PublicRoll(roll_id="roll-" + digest([self.saved.request.action_id, step]),
            label=label, value=outcome.value, passed=outcome.passed, level=outcome.level, loss=outcome.loss))
        return outcome


def roll_test(rolls, step, label, compute, *, required=False):
    return compute() if rolls is None else rolls.test(step, label, compute, required=required)


def roll_number(rolls, step, label, compute):
    return compute() if rolls is None else rolls.number(step, label, compute)
