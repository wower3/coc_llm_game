"""Only committed, disclosed evidence may produce UI effects; never parse prose."""
from src_test.domain.game.access import AccessDenied
from src_test.domain.game.feed import FeedConflict
from src_test.domain.game.presentation import DiceReveal, KnowledgeReveal, SceneReveal, PresentationView
from src_test.domain.game.settlement import MoveCharacter, receipt_from_record, receipt_id
from src_test.domain.scenario.preparation import digest
from .feed_source import FeedSources
from .session_service import SessionService


class PresentationService:
    def __init__(self, work_factory, *, scene_bindings=None):
        self.work_factory = work_factory
        # Trusted operator configuration, never request/model-provided URLs.
        self.scene_bindings = dict(scene_bindings or {})
        for key, value in self.scene_bindings.items():
            if (not isinstance(key, tuple) or len(key) != 3 or not all(isinstance(v, str) and v for v in key)
                    or value not in ("archive-night", "archive-interior")):
                raise ValueError("invalid trusted scene binding")

    def get(self, actor, room, character, message_id):
        with self.work_factory() as work:
            SessionService.require_actor(work, actor, room, character)
            sources = FeedSources(work, room)
            source = sources.resolve(work.outbox.get(room, message_id), actor.user_id)
            if character not in source.characters:
                raise AccessDenied("access denied")
            payload = source.payload
            receipt = receipt_from_record(work.events.get(room, receipt_id(room, payload.turn_id)))
            visible = [grant for grant in sources.known.values()
                if getattr(grant, "receipt_id", None) == receipt.receipt_id
                and tuple(sorted(grant.value.character_ids)) == source.characters
                and character in grant.value.character_ids]
            effects, disclosed_events, disclosed_checks = [], set(), set()
            identity = lambda kind, key: "effect-" + digest([room, message_id, character, kind, key])
            for grant in sorted(visible, key=lambda grant: grant.disclosure_index):
                if grant.category == "context_reply":
                    continue
                effects.append(KnowledgeReveal(effect_id=identity("knowledge", grant.value.knowledge_id),
                    knowledge_id=grant.value.knowledge_id, category=grant.category))
                for ref in grant.value.sources:
                    disclosed_events.add(ref.source_event_id)
                    if ref.category == "rule_result":
                        row = work.events.get(room, ref.source_event_id)
                        disclosed_checks.update(e.id for e in row.evidence if e.kind == "check_result")
            for key in receipt.proposal.check_ids:
                record = work.checks.get(room, key)
                if (record is None or record.session_id != room or record.turn_id != payload.turn_id
                        or record.applied_state_version != receipt.state_version):
                    raise FeedConflict("presentation check binding disagrees")
                if (key not in disclosed_checks or record.request.hidden
                        or record.character_id != character or record.user_id != actor.user_id):
                    continue
                kind = record.request.plan.kind
                if record.outcome.reward is not None:
                    continue
                if record.outcome.encounter is not None:
                    # Composite enemy rolls and Keeper follow-ups remain private.
                    if kind != "cause_sanity" or record.outcome.units is None:
                        continue
                    kind = "sanity"
                effects.append(DiceReveal(effect_id=identity("dice", key), check_id=key,
                    check_kind=kind, value=record.outcome.value,
                    level=record.outcome.level, loss=record.outcome.loss))
            scene = None
            for index, step in enumerate(receipt.proposal.steps):
                if (isinstance(step, MoveCharacter) and step.character_id == character
                        and any(e.kind == "game_event" and e.id in disclosed_events for e in step.evidence)):
                    resource = self.scene_bindings.get((receipt.release_id, receipt.bundle_hash, step.to_location_id))
                    if resource is not None:
                        scene = SceneReveal(effect_id=identity("scene", str(index)), resource_id=resource)
            if scene is not None:
                effects.append(scene)
            return PresentationView(session_id=room, character_id=character, message_id=message_id,
                turn_id=payload.turn_id, state_version=payload.state_version, effects=tuple(effects))
