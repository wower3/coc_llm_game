"""Register trusted Skill scripts and validate their program-side invocation."""

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Callable

from pydantic import BaseModel

from src_test.domain.game.director_actions import ActionRejected


@dataclass(frozen=True)
class ScriptCapability:
    name: str
    skill: str
    resource: str
    arguments: type[BaseModel]
    result: type[BaseModel]
    invoke: Callable
    replaces_action: str | None = None


class ScriptRegistry:
    def __init__(self, root: Path, packages, providers):
        self.entries = {}
        root = root.resolve()
        for provider in providers:
            package = packages[provider.skill]
            expected = package["scripts"][provider.resource]
            path = (root / package["name"] / provider.resource).resolve()
            if provider.name in self.entries or not path.is_relative_to(root):
                raise ValueError("invalid bundled script registration")
            self.entries[provider.name] = (provider, path, expected)

    def names(self, skill):
        return [name for name, (provider, _, _) in self.entries.items() if provider.skill == skill]

    def replaced_actions(self, skill):
        return {provider.replaces_action for provider, _, _ in self.entries.values()
                if provider.skill == skill and provider.replaces_action is not None}

    def manifest(self):
        return {name: [provider.skill, provider.resource, expected, provider.arguments.model_json_schema(),
                       provider.result.model_json_schema(), provider.replaces_action]
                for name, (provider, _, expected) in self.entries.items()}

    def run(self, scope, claim, request, loaded):
        entry = self.entries.get(request.script)
        if entry is None or entry[0].skill not in loaded:
            raise ActionRejected("skill_script_unavailable_load_skill_first")
        if entry[0].skill not in scope.operation_skills:
            raise ActionRejected("skill_script_unavailable_in_this_room")
        provider, path, expected = entry
        arguments = provider.arguments.model_validate(request.arguments)

        def execute(data):
            try:
                if sha256(path.read_bytes()).hexdigest() != expected:
                    raise ValueError("script differs from pinned package")
                # Bundled scripts receive only explicit input and platform startup variables.
                env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
                completed = subprocess.run(
                    [sys.executable, "-I", "-B", str(path)], cwd=path.parent, env=env,
                    input=json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8"),
                    capture_output=True, check=True, timeout=3,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                return provider.result.model_validate_json(completed.stdout)
            except (OSError, ValueError, subprocess.SubprocessError):
                raise ActionRejected("skill_script_failed") from None

        return provider.invoke(scope, claim, arguments, execute)
