"""Operator-only, source-bound scene connections for the existing PDF playtest."""
import json
from pathlib import Path

from src_test.domain.game.scene_connections import SceneConnections
from src_test.domain.game.storage import VersionConflict
from src_test.service.harness.scene_connections import TOPOLOGY_KEY, read_connections
from src_test.service.session_service import SessionService


def load_connections(root, bundle):
    path = Path(root) / "scenarios/drafts/kimball_missing_books" / bundle.definition.version / "scene_connections.json"
    value = json.loads(path.read_text(encoding="utf-8"))
    if value["status"] != "operator-test-draft-not-new-human-confirmation":
        raise ValueError("unrecognized operator configuration")
    topology = SceneConnections.model_validate(value["topology"])
    locations = {e.id for e in bundle.definition.entities if e.kind == "location"}
    excerpts = {e.id for e in bundle.definition.excerpts}
    if topology.bundle_hash != bundle.bundle_hash or any(
        e.origin not in locations or e.destination not in locations or not set(e.source_refs) <= excerpts
        for e in topology.connections
    ):
        raise ValueError("scene connections do not match the pinned PDF bundle")
    return topology


def install_connections(work, owner, room_id, bundle, topology):
    SessionService.require_member(work, owner, room_id, owner_only=True)
    work.sessions.lock(room_id)
    world = work.states.get(room_id, "world", "current")
    existing = read_connections(work, room_id, bundle, world.payload["location_ids"])
    if existing is not None:
        if existing != topology:
            raise VersionConflict("existing scene connections must not be replaced silently")
        return
    if work.turns.active(room_id) is not None:
        raise VersionConflict("scene connections can only be installed in an idle room")
    work.states.put(room_id, "director", TOPOLOGY_KEY, topology.model_dump(mode="json"))
