"""Offline runners kept skill bindings in the confirmation prefix before v38."""
from copy import deepcopy
from dataclasses import dataclass

from src_test.domain.game.director import ProvidedReferences


@dataclass(frozen=True)
class ConfirmationPrefix:
    signature: str
    messages: list
    call_id: str
    tool_ids: frozenset
    loaded_skills: frozenset
    memory_refs: dict
    memory_sources: dict
    exposure: ProvidedReferences

    @classmethod
    def capture(cls, signature, messages, call_id, ids, scope, record):
        return cls(signature, deepcopy(messages), call_id, frozenset(ids), frozenset(scope.loaded),
                   scope.memory_refs.copy(), deepcopy(scope.memory_sources), record.exposure)

    def restore_scope(self, scope):
        if not self.loaded_skills <= scope.available:
            return False
        for name in sorted(self.loaded_skills):
            scope.skill_actions.update(scope._skill_tool_declarations(name))
        scope.loaded.update(self.loaded_skills)
        scope.memory_refs.update(self.memory_refs)
        scope.memory_sources.update(self.memory_sources)
        return True
