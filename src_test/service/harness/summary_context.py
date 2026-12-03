"""Optional Director memory tools; independent reviewers keep read-only base context."""

from pathlib import Path

from pydantic import ValidationError

from src_test.domain.game.context import ContextQueryResult
from src_test.domain.game.summary import (
    SummaryConflict, SummaryReadQuery, SummarySave, SummarySourcesQuery,
)
from src_test.service.job_service import JobService
from .context_manager import ContextManager, encode
from .summary_memory import SummaryMemory, source_cursor


MEMORY_TOOLS = {"memory_sources": SummarySourcesQuery, "memory_save": SummarySave, "memory_read": SummaryReadQuery}


class SummaryContextManager(ContextManager):
    def __init__(self, work_factory, *, budget=None, memory=None):
        super().__init__(work_factory, budget=budget)
        self.memory = memory or SummaryMemory()

    @property
    def prompt_text(self):
        from .prompt_source import auxiliary_text
        prompt = auxiliary_text('summary.memory.md', lambda: (Path(__file__).with_name("prompts") /
                                "summary_memory.md").read_text(encoding="utf-8"))
        return super().prompt_text + "\n" + prompt + "\n记忆能力限制：\n" + encode(self.memory.limits.model_dump())

    @staticmethod
    def tool_specs():
        descriptions = {"memory_sources": "分页读取可整理的正式发生和知识，返回完整文本、类别、受众及来源摘要。",
            "memory_save": "保存带来源的导演派生摘要，不写世界或进度；不得把玩家主张和未来资料写成历史。",
            "memory_read": "重建并回查来源绑定的导演摘要；未指定 ID 时只返回有界目录。"}
        return (*ContextManager.tool_specs(), *({"name": name, "description": descriptions[name],
            "parameters": kind.model_json_schema()} for name, kind in MEMORY_TOOLS.items()))

    def _enrich(self, data, work, reader, history, ledger, fits):
        # Memory is optional. A stale/corrupt cache cannot erase live progress.
        memory = {"material_kind": "derived_memory_not_facts", "summaries": [],
            "unavailable_count": 0, "omitted_count": 0}
        data["derived_memory_not_facts"] = memory
        try:
            values, invalid, total = self.memory.initial_in(work, reader, history, ledger)
            memory.update(unavailable_count=invalid, omitted_count=total-invalid)
            for value in values:
                memory["summaries"].append(value)
                memory["omitted_count"] -= 1
                if not fits():
                    memory["summaries"].pop()
                    memory["omitted_count"] += 1
                    break
        except (SummaryConflict, ValidationError):
            memory["unavailable_count"] = 1
        if not fits():
            del data["derived_memory_not_facts"]

    def invoke(self, claim, binding, name, arguments):
        kind = MEMORY_TOOLS.get(name)
        if kind is None:
            return super().invoke(claim, binding, name, arguments)
        request = kind.model_validate(arguments)
        with self.work_factory() as work:
            _, turn, reader, history, ledger, current = self._load(work, claim, binding)
            if name == "memory_sources":
                sources = self.memory.sources_in(work, reader, history, ledger)
                offset = 0
                if request.after_ref is not None:
                    positions = [i for i, s in enumerate(sources) if source_cursor(s) == request.after_ref]
                    if not positions:
                        raise SummaryConflict("unknown_memory_source_cursor")
                    offset = positions[0] + 1
                items = []
                data = {"material_kind": "committed_memory_sources", "items": items, "next_cursor": None}
                for source in sources[offset:offset + request.limit]:
                    items.append(source.model_dump(mode="json"))
                    data["next_cursor"] = source_cursor(source)
                    if len(encode(data)) > min(self.budget.max_tool_chars, self.memory.limits.max_tool_chars)-1000:
                        items.pop()
                        if not items:
                            raise SummaryConflict("memory_source_exceeds_page_budget_use_runtime_record")
                        break
                more = offset + len(items) < len(sources)
                data["next_cursor"] = source_cursor(sources[offset + len(items)-1]) if more and items else None
            elif name == "memory_save":
                data = self.memory.save_in(work, turn, reader, history, ledger, request)
            elif request.summary_id is None:
                rows = self.memory.recipes_in(work, reader.session_id)
                # The bounded catalog is metadata only; no invalid note is replayed.
                ids = [r.entity_id for r in rows]
                if request.after_id and request.after_id not in ids:
                    raise SummaryConflict("unknown_summary_catalog_cursor")
                ids = [key for key in ids if key > request.after_id]
                data = {"material_kind": "derived_memory_catalog", "summary_ids": ids[:request.limit],
                    "next_after_id": ids[request.limit-1] if len(ids) > request.limit else None}
            else:
                row = work.states.get(reader.session_id, "director", request.summary_id)
                if row is None:
                    raise SummaryConflict("summary_absent_from_bound_room")
                data = self.memory.rebuild_in(work, reader, history, ledger, row)
            result = ContextQueryResult(kind=name, scope=self._scope(reader, current), data=data, serialized_chars=0)
            for _ in range(3):
                size = len(encode(result.model_dump(mode="json")))
                if size == result.serialized_chars:
                    break
                result = result.model_copy(update={"serialized_chars": size})
            if size > min(self.budget.max_tool_chars, self.memory.limits.max_tool_chars):
                raise SummaryConflict("memory_tool_response_budget")
            JobService._current(work, claim)
            if name == "memory_save":
                work.commit()
            return result
