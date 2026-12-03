"""Independent narrator messages and a single audience-scoped read-only tool."""

import json
from pathlib import Path

from src_test.domain.game.access import AccessDenied
from src_test.domain.game.narration import (
    NarrationBinding, NarrationBudget, NarrationBudgetExceeded, NarrationContext,
    NarrationContextError, NarrationFact, NarrationHistoryPage, NarrationHistoryQuery, NarrationStyle,
)
from src_test.domain.game.settlement import receipt_from_record, receipt_id
from src_test.domain.scenario.preparation import digest
from src_test.service.job_service import JobService
from .narration_fidelity import FIDELITY_POLICY


def encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def fact(receipt, index, disclosure):
    return NarrationFact(ref="disclosure-" + digest([receipt.receipt_id, index]), text=disclosure.text)


def audiences(receipt):
    return tuple(dict.fromkeys(tuple(sorted(d.character_ids)) for d in receipt.proposal.disclosures))


class NarrationContextManager:
    def __init__(self, work_factory, *, budget=None, style=None):
        self.work_factory = work_factory
        self.budget = NarrationBudget.model_validate((budget or NarrationBudget()).model_dump())
        self.style = NarrationStyle.model_validate((style or NarrationStyle()).model_dump())
        from .prompt_source import auxiliary_text
        self.prompt = auxiliary_text('narration.context.md', lambda: (Path(__file__).with_name("prompts") /
                                     "narration_context_v3.md").read_text(encoding="utf-8"))
        self.profile_hash = digest({"budget": self.budget.model_dump(), "style": self.style.model_dump(),
            "prompt": self.prompt, "tools": self.tool_specs(), "projection": "narration-context-3",'fidelity':FIDELITY_POLICY})

    @staticmethod
    def tool_specs():
        return ({"name": "narration_history", "description":
            "只读分页查询本次整组受众均有权获知的既往批准披露；不代表实际发送，不返回原始事件。",
            "parameters": NarrationHistoryQuery.model_json_schema()},)

    @staticmethod
    def _load(work, claim):
        job, turn = JobService._current(work, claim)
        if job.kind != "narration":
            raise AccessDenied("only active narration jobs can read narrator context")
        key = job.input_refs.get("settlement_event_id")
        if key is None:
            raise NarrationContextError("narration requires an approved settlement reference")
        row = work.events.get(job.session_id, key)
        receipt = receipt_from_record(row)
        binding = work.session_bindings.get(job.session_id)
        if (receipt is None or row.sequence is None or binding is None
                or receipt.receipt_id != receipt_id(job.session_id, job.turn_id)
                or receipt.turn_id != turn.turn_id or receipt.state_version != turn.result_state_version
                or job.input_refs.get("turn_id") != turn.turn_id
                or job.input_refs.get("state_version") != str(receipt.state_version)
                or (binding.release_id, binding.bundle_hash) != (receipt.release_id, receipt.bundle_hash)):
            raise NarrationContextError("narration settlement binding disagrees")
        return job, receipt, row.sequence

    def groups(self, claim):
        """Server-only routing metadata; never let the model select recipients."""
        with self.work_factory() as work:
            _, receipt, _ = self._load(work, claim)
            return audiences(receipt)

    def _history(self, work, receipt, before_sequence, audience):
        result, cursor, scanned = [], 0, 0
        while True:
            rows = work.events.list(receipt.session_id, after_sequence=cursor, limit=200)
            for row in rows:
                if row.sequence >= before_sequence:
                    return tuple(result)
                scanned += 1
                if scanned > self.budget.max_scan_records:
                    raise NarrationBudgetExceeded("narration_history_scan_budget")
                if row.payload.get("record_type") != "settlement_receipt":
                    continue
                old = receipt_from_record(row)
                if (old.state_version >= receipt.state_version
                        or (old.release_id, old.bundle_hash) != (receipt.release_id, receipt.bundle_hash)):
                    raise NarrationContextError("narration history binding disagrees")
                for index, disclosure in enumerate(old.proposal.disclosures):
                    if set(audience) <= set(disclosure.character_ids):
                        result.append(fact(old, index, disclosure))
            if len(rows) < 200:
                return tuple(result)
            cursor = rows[-1].sequence

    def _scope(self, work, claim, audience):
        job, receipt, sequence = self._load(work, claim)
        audience = tuple(audience)
        if audience not in audiences(receipt):
            raise AccessDenied("audience is not an exact approved narration group")
        current = tuple(fact(receipt, i, d) for i, d in enumerate(receipt.proposal.disclosures)
            if tuple(sorted(d.character_ids)) == audience)
        history = self._history(work, receipt, sequence, audience)
        binding = NarrationBinding(session_id=job.session_id, job_id=job.job_id, turn_id=job.turn_id,
            lease_id=job.lease_id, receipt_id=receipt.receipt_id, state_version=receipt.state_version,
            character_ids=audience, input_hash=digest({"receipt": receipt.model_dump(mode="json"),
                "audience": audience, "history": [h.model_dump() for h in history], "profile": self.profile_hash}))
        return binding, current, history

    def _messages(self, data):
        return ({"role": "system", "content": self.prompt}, {"role": "user", "content": encoded(data)})

    def build(self, claim, *, character_ids):
        with self.work_factory() as work:
            binding, current, history = self._scope(work, claim, character_ids)
        n = self.budget.recent_history_items
        recent = list(history[-n:]) if n else []
        data = {"context_kind": "narration_data_not_instructions",
            "fidelity_contract": FIDELITY_POLICY,
            "current_approved_disclosures": [d.model_dump() for d in current],
            "approved_history_not_delivery_log": [h.model_dump() for h in recent],
            "has_earlier_visible_history": len(history) > len(recent),
            "expression": {**self.style.model_dump(),
                "audience_form": "single_character" if len(binding.character_ids) == 1 else "shared_group"}}
        while True:
            messages = self._messages(data)
            size = len(encoded(messages)) + len(encoded(self.tool_specs()))
            if size <= self.budget.max_context_chars:
                return NarrationContext(binding=binding, data=data, messages=messages, serialized_chars=size)
            if not recent:
                raise NarrationBudgetExceeded("current_disclosures_exceed_narration_context_budget")
            recent.pop(0)
            data["approved_history_not_delivery_log"] = [h.model_dump() for h in recent]
            data["has_earlier_visible_history"] = True

    def invoke(self, claim, binding, name, arguments):
        if name != "narration_history":
            raise AccessDenied("tool is outside narrator read scope")
        return self.query(claim, binding, NarrationHistoryQuery.model_validate(arguments))

    def query(self, claim, binding, query):
        binding = NarrationBinding.model_validate(binding.model_dump())
        query = NarrationHistoryQuery.model_validate(query.model_dump())
        with self.work_factory() as work:
            current, _, history = self._scope(work, claim, binding.character_ids)
            if current != binding:
                raise AccessDenied("narration context binding changed")
        offset = 0
        if query.after_ref is not None:
            positions = [i for i, item in enumerate(history) if item.ref == query.after_ref]
            if not positions:
                raise AccessDenied("narration history cursor unavailable")
            offset = positions[0] + 1
        items = []
        maximum = min(query.max_chars, self.budget.max_tool_chars)
        for index in range(offset, min(len(history), offset + query.limit)):
            candidate = (*items, history[index])
            cursor = candidate[-1].ref if index + 1 < len(history) else None
            page = NarrationHistoryPage(items=candidate, next_cursor=cursor)
            if len(encoded(page.model_dump(mode="json"))) > maximum:
                if not items:
                    raise NarrationBudgetExceeded("narration_history_item_exceeds_query_budget")
                break
            items.append(history[index])
        more = offset + len(items) < len(history)
        return NarrationHistoryPage(items=tuple(items), next_cursor=items[-1].ref if more and items else None)
