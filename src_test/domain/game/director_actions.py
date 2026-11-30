"""Model-selected requests. Identity, result IDs and approval are server-owned."""

from typing import Annotated

from pydantic import Field, StrictBool

from .checks import Plan
from .contracts import Contract, DefinitionID, RecordID, Text
from .settlement import ApprovedDisclosure, Step


class ActionRejected(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class CalculateCheckQuery(Contract):
    action_key: DefinitionID
    plan: Plan
    hidden: StrictBool = False
    opportunity_id: DefinitionID | None = None


class RequestCheckConfirmationQuery(CalculateCheckQuery):
    pass


class OccurrenceDisclosureQuery(Contract):
    """Ordinary settlement only: reply context is owned by propose_reply."""
    text: Text
    character_ids: Annotated[tuple[RecordID, ...], Field(min_length=1)]
    source_event_ids: Annotated[tuple[RecordID, ...], Field(min_length=1)]


class ProposeSettlementQuery(Contract):
    # event_id / revision_id / knowledge_id are LOCAL aliases in this request.
    steps: Annotated[tuple[Step, ...], Field(max_length=64)] = ()
    disclosures: Annotated[tuple[OccurrenceDisclosureQuery, ...], Field(max_length=32)] = ()


class ProposeReplyQuery(Contract):
    text: Annotated[str, Field(min_length=1, max_length=8000)]


ACTION_QUERIES = {"calculate_check": CalculateCheckQuery,
    "request_check_confirmation": RequestCheckConfirmationQuery,
    "propose_settlement": ProposeSettlementQuery,
    "propose_reply": ProposeReplyQuery}
