"""Validated, application-owned SQL namespace; never supplied by an Agent."""

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class RuntimeNamespace:
    prefix: str = "coc_"

    def __post_init__(self):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,30}_", self.prefix):
            raise ValueError("table prefix must be a short lowercase SQL identifier ending in underscore")

    def table(self, suffix: str) -> str:
        if suffix not in {"schema_migrations", "sessions", "state_records", "game_events", "outbox",
                          "users", "auth_sessions", "room_members", "character_controls",
                          "turns", "room_turns", "confirmations", "checks", "jobs",
                          "preparation_tasks", "preparation_results", "scenario_releases", "session_bindings",
                          "scenario_drafts", "scenario_draft_revisions", "scenario_draft_confirmations",
                          "scenario_authoring_receipts"}:
            raise ValueError("unknown runtime table")
        return self.prefix + suffix

    def render(self, trusted_sql: str) -> str:
        # Only static application SQL reaches this method. Values remain parameters.
        return trusted_sql.replace("coc_", self.prefix)
