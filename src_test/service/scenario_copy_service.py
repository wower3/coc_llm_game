"""Transactional per-game copy access. No model calls or independent commits."""
from src_test.domain.game.storage import VersionConflict
from src_test.domain.scenario.models import SceneScenarioPackage
from src_test.domain.scenario.preparation import digest
from src_test.domain.scenario.session_copy import COPY_KEY, SessionScenarioCopy, RuntimeScenePackage


class ScenarioCopyService:
    @staticmethod
    def read(work, session_id, release, *, required=True):
        if not isinstance(release.bundle.definition, SceneScenarioPackage):
            return None
        row = work.states.get(session_id, "director", COPY_KEY)
        if row is None:
            if required:
                raise VersionConflict("scene-mode game has no initialized decomposition copy")
            return None
        value = SessionScenarioCopy.model_validate(row.payload)
        if (value.session_id != session_id or value.source_bundle_hash != release.bundle_hash
                or value.source_scenario_version != release.bundle.definition.version):
            raise VersionConflict("game decomposition copy belongs to a different source")
        template = release.bundle.definition.model_dump(mode="json")
        current = value.decomposition.model_dump(mode="json")
        for scene_id in template["scenes"]:
            if scene_id not in current["scenes"]:
                raise VersionConflict("game decomposition scene set changed")
            for field in ("entry_condition", "exit_condition"):
                current["scenes"][scene_id][field] = template["scenes"][scene_id][field]
            current["scenes"][scene_id].pop("visited", None)
        if current != template:
            raise VersionConflict("game decomposition changed outside its condition fields")
        return row.version, value

    @classmethod
    def create(cls, work, session_id, release):
        existing = cls.read(work, session_id, release, required=False)
        if existing:
            return existing[1]
        definition = release.bundle.definition
        if not isinstance(definition, SceneScenarioPackage):
            return None
        from .runtime_history import read_states
        starts = {r.payload["current"]["location_id"] for r in read_states(work, session_id, ("character",))}
        data = definition.model_dump(mode="json")
        for key, scene in data["scenes"].items():
            scene["visited"] = key in starts
        value = SessionScenarioCopy(copy_id="copy-" + digest([session_id, release.bundle_hash]),
            session_id=session_id, source_scenario_version=definition.version,
            source_bundle_hash=release.bundle_hash,
            decomposition=RuntimeScenePackage.model_validate(data))
        work.states.put(session_id, "director", COPY_KEY, value.model_dump(mode="json"))
        return value

    @classmethod
    def apply(cls, work, session_id, release, expected_copy_hash, *, origin, destination,
              result, turn_id, proposal_hash, path=None):
        version, value = cls.read(work, session_id, release)
        if value.content_hash != expected_copy_hash:
            raise VersionConflict("game decomposition changed during condition evaluation")
        if any(a.turn_id == turn_id and a.proposal_hash == proposal_hash for a in value.audits):
            raise VersionConflict("condition evaluation was already committed")
        # The condition role validates its exact scope; visits still follow every move.
        # Keep all-path results only for historical v3 jobs restored with that profile.
        condition_path = path if {e.scene_id for e in result.evaluations} != {origin, destination} else None
        updated = value.evaluate(origin=origin, destination=destination, result=result,
                                 turn_id=turn_id, proposal_hash=proposal_hash, path=condition_path)
        if path is not None:
            updated = cls.with_visits(work, session_id, updated, path)
        work.states.put(session_id, "director", COPY_KEY, updated.model_dump(mode="json"), expected_version=version)
        return updated

    @staticmethod
    def visited_ids(work, session_id, value):
        """Only saved positions and approved movements count, never prose/material reads."""
        from .runtime_history import read_history, read_states
        return ScenarioCopyService.visited_from_records(value,
            read_states(work, session_id, ("character",)), read_history(work, session_id))

    @staticmethod
    def visited_from_records(value, states, history):
        found = {key for key, scene in value.decomposition.scenes.items() if scene.visited is True}
        found.update(r.payload["current"]["location_id"] for r in states if r.namespace == "character")
        for event in history:
            if event.payload.get("record_type") != "settlement_receipt":
                continue
            for step in event.payload.get("proposal", {}).get("steps", []):
                if step.get("kind") == "move_character":
                    found.update((step.get("from_location_id"), step.get("to_location_id")))
        return found & value.decomposition.scenes.keys()

    @classmethod
    def with_visits(cls, work, session_id, value, path):
        visited = cls.visited_ids(work, session_id, value) | set(path)
        data = value.decomposition.model_dump(mode="json")
        for key, scene in data["scenes"].items():
            scene["visited"] = key in visited
        return value.model_copy(update={"decomposition": RuntimeScenePackage.model_validate(data)})

    @classmethod
    def mark_visits(cls, work, session_id, release, expected_copy_hash, path):
        version, value = cls.read(work, session_id, release)
        if value.content_hash != expected_copy_hash:
            raise VersionConflict("game decomposition changed before visit tracking")
        updated = cls.with_visits(work, session_id, value, path)
        if updated.content_hash != value.content_hash:
            updated = updated.model_copy(update={"revision": value.revision + 1})
            work.states.put(session_id, "director", COPY_KEY, updated.model_dump(mode="json"), expected_version=version)
        return updated
