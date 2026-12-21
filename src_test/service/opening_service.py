"""Operator-prepared immutable openings; public application only confirms a hash.

No model calls, legacy-card lookup, scenario routing, or reset capability.
"""

from src_test.domain.game.access import AccessDenied
from src_test.domain.dice.trusted import parse_expression
from src_test.domain.game.checks import UnsupportedRule
from src_test.domain.game.encounter_rules import CheckedSanLoss, EncounterState
from src_test.domain.game.constraints import ConstraintLedger
from src_test.domain.game.memory import ProgressRevisionInput, SceneOpeningInput
from src_test.domain.scenario.models import SceneScenarioPackage
from src_test.domain.game.opening import (
    InitializeOpeningRequest, OpeningConflict, OpeningPlan, OpeningReceipt,
    OpeningResult, OpeningSpec, OpeningStatus,
)
from src_test.domain.game.room_state import CharacterBaseline
from src_test.domain.game.rewards import CashFee, SanityRecovery
from src_test.domain.game.settlement import ConstraintViolation
from src_test.domain.scenario.preparation import digest
from .memory_service import MemoryService
from .room_state_service import RoomStateService
from .scenario_service import ScenarioService
from .session_service import SessionService


RECEIPT_ID = "opening-receipt"
PLAN_PREFIX = "opening-plan-"


class OpeningService:
    def __init__(self, work_factory):
        self.work_factory = work_factory

    @staticmethod
    def _authority(work, actor, session_id, *, owner_only=True):
        SessionService.require_member(work, actor, session_id, owner_only=owner_only)
        session = work.sessions.get(session_id)
        release = ScenarioService.bound_release(work, session)
        binding = work.session_bindings.get(session_id)
        if owner_only and actor.user_id != binding.owner_user_id:
            raise AccessDenied("access denied")
        return session, release

    @staticmethod
    def _pristine(work, session):
        room = session.session_id
        if (session.state_version != 0 or work.turns.has_history(room)
                or work.events.list(room, limit=1)
                or work.states.get(room, "director", RECEIPT_ID)):
            raise OpeningConflict("room has already started")
        for namespace in ("character", "world", "npc", "inventory", "progress", "knowledge", "gameplay"):
            if work.states.list(room, namespace, limit=1):
                raise OpeningConflict("room already contains runtime state")
        if any(work.states.get(room, "director", key) for key in ("scenario-copy", "scene-memory")):
            raise OpeningConflict("room already contains scene-mode runtime state")

    @staticmethod
    def _revision(plan):
        if plan.spec.schema_version == "opening-spec-scene-1":
            return SceneOpeningInput(revision_id="opening-scene-"+plan.content_hash, rationale=plan.spec.rationale,
                evidence=tuple({"kind":"source_excerpt", "id":ref} for ref in plan.spec.source_refs))
        return ProgressRevisionInput(revision_id="opening-progress-"+plan.content_hash,
            phase_id=plan.spec.phase_id, rationale=plan.spec.rationale,
            evidence=tuple({"kind":"source_excerpt", "id":ref} for ref in plan.spec.source_refs))

    @classmethod
    def _validate(cls, work, session, release, plan):
        spec, package = plan.spec, release.bundle.definition
        if ((spec.scenario_id, spec.scenario_version, spec.bundle_hash) !=
                (session.scenario_id, session.scenario_version, release.bundle_hash)):
            raise OpeningConflict("opening source version differs from room")
        controls = {c.character_id:c.controller_user_id for c in work.controls.list(session.session_id)}
        if controls != {c.character_id:c.controller_user_id for c in spec.characters}:
            raise OpeningConflict("opening character control bindings changed")
        for character in spec.characters:
            SessionService._target_member(work, session.session_id, character.controller_user_id)
        excerpts = {e.id for e in package.excerpts}
        phases = {p.id:p for p in package.phases}
        phase = phases.get(spec.phase_id)
        scene_mode = isinstance(package, SceneScenarioPackage)
        if scene_mode:
            refs = {ref for actor in spec.characters if actor.location_id in package.scenes for ref in package.first_refs(actor.location_id)}
            if (spec.schema_version != "opening-spec-scene-1" or spec.phase_id is not None
                    or not set(spec.source_refs) <= excerpts or not set(spec.source_refs).intersection(refs)
                    or any(actor.location_id not in package.scenes for actor in spec.characters)):
                raise OpeningConflict("scene opening requires an actual scene and bound source evidence")
        elif (spec.schema_version != "opening-spec-1" or not set(spec.source_refs) <= excerpts or phase is None
                or not set(spec.source_refs).intersection(phase.source_refs)):
            raise OpeningConflict("opening needs bound phase source evidence")
        ledger = ConstraintLedger(package)
        revision = cls._revision(plan)
        try:
            ledger.evidence(revision.evidence, lambda ref: None)
            if not scene_mode:
                ledger.revision(revision, initial=True)
        except ConstraintViolation:
            raise OpeningConflict("opening violates confirmed critical order") from None
        entities = {e.id:e for e in package.entities}
        locations = set(spec.world.location_ids)
        if not locations or any(key not in entities or entities[key].kind != "location" for key in locations):
            raise OpeningConflict("opening locations need bound definitions")
        for character in spec.characters:
            if character.location_id is not None and character.location_id not in locations:
                raise OpeningConflict("character location is not registered")
        if spec.gameplay is not None:
            for policy in spec.gameplay.opportunities:
                if not set(policy.source_refs)<=excerpts:
                    raise OpeningConflict('opportunity policy needs bound source excerpts')
        for instances, kinds in ((spec.npcs, ("character", "creature")), (spec.items, ("item",))):
            for instance in instances:
                entity = entities.get(instance.value.definition_id)
                if (entity is None or entity.kind not in kinds or not set(instance.source_refs) <= excerpts
                        or not set(instance.source_refs).intersection(entity.source_refs)):
                    raise OpeningConflict("opening instance needs bound definition and sources")
        for npc in spec.npcs:
            if npc.value.location_id is not None and npc.value.location_id not in locations:
                raise OpeningConflict("NPC location is not registered")
        holders = {"location":locations, "character":set(controls), "npc":{n.instance_id for n in spec.npcs}}
        if spec.gameplay is not None:
            for account in spec.gameplay.accounts:
                if account.holder.id not in holders[account.holder.kind]:
                    raise OpeningConflict('cash account holder is not registered')
            if spec.gameplay.encounter is not None:
                cls._validate_encounter(spec, excerpts, holders["npc"])
            if spec.gameplay.rewards is not None:
                cls._validate_rewards(spec, excerpts, {event.id for event in package.events})
        for item in spec.items:
            if item.value.holder.id not in holders[item.value.holder.kind]:
                raise OpeningConflict("opening item holder is not registered")

    @staticmethod
    def _validate_rewards(spec, excerpts, event_ids):
        setup = spec.gameplay.rewards
        sheets = {actor.character_id: actor.sheet for actor in spec.characters}
        accounts = {account.id: account for account in spec.gameplay.accounts}
        encounter = spec.gameplay.encounter
        encounter_actors = {actor.character_id for actor in encounter.investigators} if encounter else set()
        for actor in setup.investigators:
            sheet = sheets.get(actor.character_id)
            mythos = sheet.skills.get(actor.mythos_skill) if sheet else None
            if mythos is None or not 0 <= mythos <= 99 or sheet.vitals.sanity > 99 - mythos:
                raise OpeningConflict("reward investigator needs a valid Mythos and SAN sheet")
            if actor.wallet is not None:
                wallet = accounts.get(actor.wallet)
                if wallet is None or (wallet.holder.kind, wallet.holder.id) != ("character", actor.character_id):
                    raise OpeningConflict("reward wallet must belong to its investigator")
        for policy in setup.policies:
            required, excluded = set(policy.required_events), set(policy.disqualifying_events)
            if (not required | excluded <= event_ids or required & excluded
                    or not set(policy.source_refs) <= excerpts):
                raise OpeningConflict("reward needs consistent bound events and source excerpts")
            if policy.requires_insanity and not all(a.character_id in encounter_actors for a in setup.investigators):
                raise OpeningConflict("insanity reward needs bound investigator encounter state")
            if policy.required_exposure_group is not None:
                groups = {g for cause in encounter.sanity_causes for g in cause.exposure_groups} if encounter else set()
                if (policy.required_exposure_group not in groups
                        or not all(a.character_id in encounter_actors for a in setup.investigators)):
                    raise OpeningConflict("reward needs a bound investigator SAN exposure")
            effect = policy.effect
            if isinstance(effect, CashFee):
                account = accounts.get(effect.from_account)
                if (account is None or account.holder.kind != "npc"
                        or any(actor.wallet is None for actor in setup.investigators)
                        or (effect.deduction is not None and effect.deduction.event_id not in event_ids)):
                    raise OpeningConflict("cash reward needs payer, investigator wallet and bound deduction")
            elif isinstance(effect, SanityRecovery):
                try:
                    expression = parse_expression(effect.expression)
                except UnsupportedRule:
                    raise OpeningConflict("invalid reward recovery expression") from None
                if expression.minimum < 1 or expression.maximum > 99:
                    raise OpeningConflict("reward recovery outside 1–99")

    @staticmethod
    def _validate_encounter(spec, excerpts, npc_ids):
        setup = spec.gameplay.encounter
        sheets = {actor.character_id: actor.sheet for actor in spec.characters}
        items = {item.instance_id: item.value for item in spec.items}

        def require_fields(values, keys):
            if any(not 1 <= values.get(key, 0) <= 100 for key in keys):
                raise OpeningConflict("encounter needs bound 1–100 character fields")

        def require_expression(value, minimum):
            try:
                expression = parse_expression(value)
            except UnsupportedRule:
                raise OpeningConflict("invalid opening encounter dice expression") from None
            if expression.minimum < minimum:
                raise OpeningConflict("opening encounter loss or damage below its minimum")

        for actor in setup.investigators:
            sheet = sheets.get(actor.character_id)
            if sheet is None or not 0 < sheet.vitals.hit_points <= actor.max_hp:
                raise OpeningConflict("encounter needs a registered investigator with starting HP within maximum")
            require_fields(sheet.skills, (actor.brawl, actor.dodge))
            require_fields(sheet.attributes, (actor.constitution, actor.intelligence))
        for duel in setup.duels:
            if duel.npc_id not in npc_ids or not set(duel.source_refs) <= excerpts:
                raise OpeningConflict("duel needs a registered NPC and bound source excerpts")
            require_expression(duel.fist_damage, 1)
            require_expression(duel.claw_damage, 1)
            if duel.firearm is not None:
                if duel.firearm.item_id not in items:
                    raise OpeningConflict("duel firearm must be a registered opening item")
                require_fields(sheets[duel.character_id].skills, (duel.firearm.skill,))
                require_expression(duel.firearm.damage, 1)
        for cause in setup.sanity_causes:
            if not set(cause.source_refs) <= excerpts:
                raise OpeningConflict("SAN cause needs bound source excerpts")
            values = (cause.loss.success, cause.loss.failure) if isinstance(cause.loss, CheckedSanLoss) else (cause.loss.expression,)
            for value in values:
                require_expression(value, 0)

    @staticmethod
    def _plan_id(session_id, owner_id, release_id, spec):
        return PLAN_PREFIX+digest([session_id, owner_id, release_id, spec.model_dump(mode="json")])

    @classmethod
    def _load_plan(cls, work, session, release, owner_id, plan_id):
        row = work.states.get(session.session_id, "director", plan_id)
        if row is None:
            raise OpeningConflict("prepared opening not found")
        plan = OpeningPlan.model_validate(row.payload)
        expected_id = cls._plan_id(session.session_id, owner_id, release.release_id, plan.spec)
        if (row.version != 0 or plan.plan_id != plan_id or plan_id != expected_id
                or plan.session_id != session.session_id or plan.owner_user_id != owner_id
                or plan.release_id != release.release_id or plan.spec.bundle_hash != release.bundle_hash):
            raise OpeningConflict("prepared opening integrity mismatch")
        return plan

    @staticmethod
    def _plan_rows(work, session_id):
        return tuple(row for row in work.states.list(session_id, "director", after_entity_id=PLAN_PREFIX, limit=21)
                     if row.entity_id.startswith(PLAN_PREFIX))

    @staticmethod
    def _include_npc_stats(spec, package):
        """Include source stats before hashing the plan. Explicit room values take priority."""
        stats = {e.id: e.npc_stats for e in package.entities if e.npc_stats}
        if not stats:
            return spec
        npcs = []
        for npc in spec.npcs:
            source = stats.get(npc.value.definition_id)
            if not source:
                npcs.append(npc)
                continue
            fields = source.model_dump(exclude_none=True)
            variables = npc.value.variables
            recorded = set(variables)
            if isinstance(variables.get("vitals"), dict):
                recorded.update(variables["vitals"])
            for key, alias in (("hp", "hit_points"), ("mp", "magic_points"), ("sanity", "san")):
                if alias in recorded:
                    recorded.add(key)
            for key in list(fields):
                if key in ("attributes", "skills"):
                    fields[key] = {k:v for k,v in fields[key].items() if k not in recorded}
                    fields[key].update(variables.get(key, {}))
                elif key in recorded:
                    fields.pop(key)
            fields = {**variables, **fields}
            card = npc.value.model_copy(update={"variables": fields})
            npcs.append(npc.model_copy(update={"value": card}))
        return spec.model_copy(update={"npcs": tuple(npcs)})

    def prepare(self, actor, session_id, spec: OpeningSpec):
        """Trusted maintenance ONLY. Operator reviews snapshot provenance beforehand."""
        spec = OpeningSpec.model_validate(spec.model_dump(mode="json"))
        with self.work_factory() as work:
            session, release = self._authority(work, actor, session_id)
            self._pristine(work, session)
            spec = self._include_npc_stats(spec, release.bundle.definition)
            plan_id = self._plan_id(session_id, actor.user_id, release.release_id, spec)
            plan = OpeningPlan(plan_id=plan_id, session_id=session_id, owner_user_id=actor.user_id,
                release_id=release.release_id, created_at=work.jobs.now(), spec=spec)
            self._validate(work, session, release, plan)
            if work.states.get(session_id, "director", plan_id):
                return self._load_plan(work, session, release, actor.user_id, plan_id)
            if len(self._plan_rows(work, session_id)) >= 20:
                raise OpeningConflict("prepared opening limit reached")
            work.states.put(session_id, "director", plan_id, plan.model_dump(mode="json"))
            work.commit()
            return plan

    def review(self, actor, session_id, plan_id):
        with self.work_factory() as work:
            session, release = self._authority(work, actor, session_id)
            plan = self._load_plan(work, session, release, actor.user_id, plan_id)
            return {"plan":plan.model_dump(mode="json"), "content_hash":plan.content_hash}

    def plans(self, actor, session_id):
        with self.work_factory() as work:
            session, release = self._authority(work, actor, session_id)
            plans = [self._load_plan(work, session, release, actor.user_id, row.entity_id)
                     for row in self._plan_rows(work, session_id)]
            return tuple({"plan_id":p.plan_id, "content_hash":p.content_hash,
                          "title":p.spec.title, "created_at":p.created_at} for p in plans)

    @staticmethod
    def _receipt(work, session):
        row = work.states.get(session.session_id, "director", RECEIPT_ID)
        if row is None:
            return None
        receipt = OpeningReceipt.model_validate(row.payload)
        audit = work.events.get(session.session_id, receipt.revision_id)
        if (row.version != 0 or receipt.session_id != session.session_id or session.state_version < 1
                or receipt.request.expected_state_version != 0
                or audit is None or audit.turn_id is not None or audit.state_version != 1
                or audit.payload.get("record_type") not in ("progress_revision", "scene_opening")):
            raise OpeningConflict("opening receipt integrity mismatch")
        return receipt

    def status(self, actor, session_id):
        with self.work_factory() as work:
            session, _ = self._authority(work, actor, session_id, owner_only=False)
            receipt = self._receipt(work, session)
            return OpeningStatus(session_id=session_id, initialized=receipt is not None,
                current_state_version=session.state_version, initial_state_version=1 if receipt else None)

    @classmethod
    def status_from_locked(cls, work, session):
        """Internal composition: caller already holds current room authority."""
        ScenarioService.bound_release(work,session)
        receipt=cls._receipt(work,session)
        return OpeningStatus(session_id=session.session_id,initialized=receipt is not None,
            current_state_version=session.state_version,initial_state_version=1 if receipt else None)

    def initialize(self, actor, session_id, request: InitializeOpeningRequest):
        request = InitializeOpeningRequest.model_validate(request.model_dump())
        with self.work_factory() as work:
            session, release = self._authority(work, actor, session_id)
            receipt = self._receipt(work, session)
            plan = self._load_plan(work, session, release, actor.user_id, request.plan_id)
            if plan.content_hash != request.confirmed_plan_hash:
                raise OpeningConflict("opening confirmation hash differs")
            if receipt is not None:
                revision = self._revision(plan)
                audit = work.events.get(session_id, receipt.revision_id)
                if (receipt.request != request or receipt.revision_id != revision.revision_id
                        or audit.payload.get("request") != revision.model_dump(mode="json")
                        or audit.payload.get("previous_phase_id") is not None or audit.evidence != revision.evidence):
                    raise OpeningConflict("room already initialized by another request")
            else:
                if request.expected_state_version != 0:
                    raise OpeningConflict("fresh opening requires room version zero")
                self._pristine(work, session)
                self._validate(work, session, release, plan)
                editor = RoomStateService.for_initialization(work, actor, session_id, expected_state_version=0)
                editor.put_world(plan.spec.world)
                for character in plan.spec.characters:
                    editor.add_character(character.character_id, CharacterBaseline(source_id=character.source_id,
                        source_revision="sha256:"+digest(character.sheet.model_dump(mode="json")), sheet=character.sheet),
                        location_id=character.location_id)
                for npc in plan.spec.npcs:
                    editor.put_npc(npc.instance_id, npc.value)
                for item in plan.spec.items:
                    editor.put_item(item.instance_id, item.value)
                if plan.spec.gameplay is not None:
                    from src_test.domain.game.capabilities import GameplayState
                    editor.put_gameplay(GameplayState.model_validate(plan.spec.gameplay.model_dump(mode='json')))
                    if plan.spec.gameplay.encounter is not None:
                        editor.put_encounter(EncounterState.initial(plan.spec.gameplay.encounter))
                revision = self._revision(plan)
                if isinstance(release.bundle.definition, SceneScenarioPackage):
                    from .scenario_copy_service import ScenarioCopyService
                    ScenarioCopyService.create(work, session_id, release)
                    MemoryService.for_initialization(work, actor, session_id, editor).initialize_scene(revision)
                else:
                    MemoryService.for_initialization(work, actor, session_id, editor).revise_progress(revision)
                receipt = OpeningReceipt(session_id=session_id, request=request, revision_id=revision.revision_id)
                work.states.put(session_id, "director", RECEIPT_ID, receipt.model_dump(mode="json"))
                work.commit()
                session = session.model_copy(update={"state_version":editor.state_version})
            return OpeningResult(session_id=session_id, initialized=True, current_state_version=session.state_version,
                initial_state_version=receipt.initial_state_version, request_id=request.request_id,
                plan_id=request.plan_id, confirmed_plan_hash=request.confirmed_plan_hash)
