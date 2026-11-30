"""Player-safe continuation request; private grants live in the runtime ledger."""
from typing import Literal
from .contracts import Contract, Version


class ContinuationOffer(Contract):
    kind: Literal["director", "narration", "publication"]
    job_revision: Version


class ContinueTurn(Contract):
    kind: Literal["director", "narration", "publication"]
    expected_revision: Version
    expected_job_revision: Version
