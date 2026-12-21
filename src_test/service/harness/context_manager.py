"""Lease-scoped read-only Director context; no model calls or narrative routing."""

import json
from pathlib import Path
import re

from src_test.domain.game.access import AccessDenied
from src_test.domain.game.context import (
    ContextBinding, ContextBudget, ContextBudgetExceeded, ContextError, ContextRecordUnavailable, ContextQueryResult, DirectorContext,
    DefinitionQuery, ExcerptQuery, InvestigatorValueQuery, QUERY_TYPES, RoomMaterialUnavailable, RuntimeHistoryQuery,
    RuntimeRecordQuery, RuntimeKnowledgeQuery,
    ScenarioIndexQuery, ScenarioOverviewQuery, SourceRangeQuery, SourceSearchQuery,
)
from src_test.domain.game.contracts import EvidenceReference
from src_test.domain.game.memory import KnowledgeGrant
from src_test.domain.game.room_state import CharacterState, ItemState, NPCState, WorldState
from src_test.domain.game.storage import VersionConflict
from src_test.domain.scenario.releases import PDFRoomTrialBundle
from src_test.service.job_service import JobService
from src_test.service.memory_service import MemoryReader, occurrence_from_record
from src_test.service.runtime_history import read_history, read_states, rebuild_history
from src_test.domain.game.settlement import receipt_from_record
from src_test.service.knowledge_projection import projection_for, PROJECTION_VERSION
from .scenario_navigation import ScenarioNavigation, select_field, text_slice
from .event_references import event_reference_aliases
from .investigator_context import encounter_conditions
from src_test.domain.game.capabilities import gameplay_record, GameplayError
from src_test.service.opportunity_service import opportunity_status
from src_test.service.reward_service import reward_key


PROMPT = Path(__file__).with_name("prompts") / "director_context.md"
TOOLS = {kind.model_fields["kind"].default: kind for kind in QUERY_TYPES}
STATE_TYPES = {"character": CharacterState, "world": WorldState, "npc": NPCState, "inventory": ItemState}


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def approved_turn_summaries(history, binding, character_id, limit):
    from ..combat_return import FACT, POST
    rows = []
    by_turn = {}
    for record in history:
        if record.state_version > binding.state_version or record.turn_id == binding.turn_id:
            continue
        if record.payload.get("record_type") == "occurrence" and record.event_id.startswith(FACT):
            parent = by_turn.get(record.turn_id)
            if parent is not None:
                parent["battle"] = occurrence_from_record(record).value.description
                parent["refs"].append(record.event_id)
            continue
        if record.payload.get("record_type") != "settlement_receipt":
            continue
        receipt = receipt_from_record(record)
        if receipt.character_id != character_id:
            continue
        proposal = receipt.proposal
        occurrences = [step.value for step in proposal.steps if step.kind == "record_occurrence"]
        facts = proposal.fact_summary or "\n".join(dict.fromkeys(event.description for event in occurrences)) or proposal.action_label
        moves = [[step.from_location_id, step.to_location_id] for step in proposal.steps
                 if step.kind == "move_character" and step.character_id == character_id]
        refs = [event.event_id for event in occurrences]
        if receipt.turn_id.startswith(POST):
            if rows and "battle" in rows[-1]:
                rows[-1]["aftermath"] = facts
                rows[-1]["refs"].extend(refs)
                rows[-1]["moves"].extend(moves)
            continue
        row = {"facts":facts, "moves":moves, "refs":refs, "number":len(rows)+1}
        rows.append(row)
        by_turn[receipt.turn_id] = row
    return rows[-limit:] if limit else []


def occurrence_preview(row):
    value = occurrence_from_record(row)
    return {"event_id":value.value.event_id,"turn_id":value.turn_id,"state_version":value.state_version,
        "sequence":value.sequence,"category":value.value.category,"definition_id":value.value.definition_id,
        "entity_ids":list(value.value.entity_ids[:8]),"entity_count":len(value.value.entity_ids),
        "description":text_slice(value.value.description,0,600),
        "evidence":[e.model_dump(mode="json") for e in value.value.evidence[:6]],"evidence_count":len(value.value.evidence)}


class ContextManager:
    def __init__(self, work_factory, *, budget=None):
        self.work_factory = work_factory
        self.budget = ContextBudget.model_validate((budget or ContextBudget()).model_dump())

    @property
    def prompt_text(self):
        from .prompt_source import auxiliary_text
        return auxiliary_text('context.base.md', lambda: PROMPT.read_text(encoding="utf-8") + "\n" +
                              PROMPT.with_name("knowledge_projection.md").read_text(encoding="utf-8"))

    def _enrich(self, data, work, reader, history, ledger, fits):
        """Optional derived context; subclasses must preserve the mandatory frame."""

    @staticmethod
    def tool_specs():
        descriptions = {
            "scenario_index": "分页浏览本版本的资料目录；目录不是历史。",
            "scenario_definition": "按 ID 读取阶段、事件、实体或已确认约束，附阶段和发生状态。",
            "scenario_overview": "分段读取模组背景或主持说明；资料不是已发生事实。",
            "scenario_excerpt": "读取原文摘录与候选位置；重复摘录不自动选择周边语境。",
            "source_range": "按来源 ID 和字符位置读取冻结原文，不接受文件路径。",
            "source_search": "在指定原文做区分大小写的字面查找，仅用于定位资料。",
            "runtime_history": "分页查询本房间已提交的实际发生，不返回提案、回执或审阅草稿。",
            "runtime_record": "按 ID 查询本房间记录或当前回合确认，可用字段路径缩小结果。",
            "runtime_knowledge": "按角色分页回查本房间已批准的完整获知文字及来源类别；不是送达记录或新世界证据。",
        }
        return tuple({"name": name, "description": descriptions[name], "parameters": kind.model_json_schema()}
                     for name, kind in TOOLS.items())

    @staticmethod
    def _load(work, claim, binding=None):
        job, turn = JobService._current(work, claim)
        if job.kind != "director":
            raise AccessDenied("only active Director jobs can read GM context")
        session = work.sessions.lock(job.session_id)
        if session.state_version != turn.command.expected_state_version:
            raise VersionConflict("room changed since this command was accepted")
        reader = MemoryReader(work, session, turn_id=turn.turn_id)
        actual_binding = ContextBinding(session_id=session.session_id, turn_id=turn.turn_id,
            execution_id=turn.execution_id, turn_revision=turn.revision, state_version=session.state_version,
            release_id=reader.release.release_id, bundle_hash=reader.release.bundle_hash)
        if binding is not None:
            binding = ContextBinding.model_validate(binding.model_dump())
            if binding != actual_binding:
                raise ContextError("context binding no longer matches the active room, turn or release")
        history = read_history(work, session.session_id)
        ledger, _ = rebuild_history(reader, history, state_version=session.state_version)
        return job, turn, reader, history, ledger, actual_binding

    @staticmethod
    def _scope(reader, binding):
        return {"role": "director_only", "session_id": binding.session_id, "turn_id": binding.turn_id,
            "state_version": binding.state_version, "scenario_id": reader.definition.scenario_id,
            "scenario_version": reader.definition.version, "bundle_hash": binding.bundle_hash}

    @staticmethod
    def _knowledge(row, ledger):
        value = KnowledgeGrant.model_validate(row.payload)
        source = ledger.occurrences.get(value.value.source_event_id)
        if (value.session_id != row.session_id or value.value.knowledge_id != row.entity_id
                or source is None or source.category != value.category):
            raise ContextError("knowledge does not match actual room evidence")
        return value

    @staticmethod
    def _confirmation(row, turn):
        if (row.session_id,row.turn_id,row.user_id,row.character_id,row.expected_state_version) != (
                turn.session_id,turn.turn_id,turn.user_id,turn.character_id,turn.command.expected_state_version):
            raise ContextError("confirmation does not belong to the active actor and input")
        return row

    def build(self, claim, *, preferred_source_refs=(), include_current_event_sources=False,
              include_critical_events=False, include_investigator_conditions=False, include_hidden_checks=False,
              include_turn_summaries=False, include_short_event_references=False, include_inline_history_references=False, include_scene_names=False,
              include_scene_connections=False, include_tool_contract_guidance=False, include_scene_routes=False,
              visited_scene_routes_only=False):
        with self.work_factory() as work:
            _, turn, reader, history, ledger, binding = self._load(work, claim)
            navigation = ScenarioNavigation(reader.scenario_bundle, ledger)
            states = read_states(work, binding.session_id)
            actor_row = next((r for r in states if r.namespace == "character" and r.entity_id == turn.character_id), None)
            if actor_row is None:
                raise ContextError("active character is not initialized")
            actor = CharacterState.model_validate(actor_row.payload)
            checks = work.checks.for_turn(binding.session_id, binding.turn_id)
            choices = work.confirmations.for_turn(binding.session_id, binding.turn_id)
            for choice in choices:self._confirmation(choice,turn)
            actual = [r for r in history if r.payload.get("record_type") == "occurrence"]
            recent = actual[-self.budget.recent_records:]
            knowledge = []
            if not include_turn_summaries:
                knowledge = [k for k in projection_for(reader, history, states, state_version=binding.state_version)
                             if turn.character_id in k.value.character_ids]
            phase = None if reader.scene_mode else next(p for p in reader.definition.phases if p.id == ledger.phase_id)
            scene = getattr(reader.scenario_bundle, "scenes", {}).get(actor.current.location_id)
            phase_guide = phase.model_dump(mode="json") if phase else None
            if scene is not None and not reader.scene_mode:
                phase_guide["free_investigation"] += "\n\n当前房间场景\n" + scene.guidance
            room_trial = reader.scenario_bundle if reader.scene_mode or isinstance(reader.release.bundle, PDFRoomTrialBundle) else None
            bound_excerpt_ids = {excerpt.id for excerpt in reader.definition.excerpts} if preferred_source_refs else ()
            preferred = (ref for ref in preferred_source_refs if ref in bound_excerpt_ids)
            recent_refs = () if room_trial else (ref.id for row in recent for ref in row.evidence if ref.kind == "source_excerpt")
            local_refs = scene.first_refs if scene is not None else phase.source_refs
            refs = tuple(dict.fromkeys((*local_refs, *preferred, *recent_refs)))
            local = []
            for row in states:
                if row.namespace == "world":
                    WorldState.model_validate(row.payload)
                    local.append(row)
                elif row.namespace == "npc":
                    npc = NPCState.model_validate(row.payload)
                    if actor.current.location_id is not None and npc.location_id == actor.current.location_id:
                        local.append(row)
                elif row.namespace == "inventory":
                    item = ItemState.model_validate(row.payload)
                    if (item.holder.kind == "character" and item.holder.id == turn.character_id
                            or actor.current.location_id is not None and item.holder.kind == "location" and item.holder.id == actor.current.location_id):
                        local.append(row)
            counts = {name: len(reader.release.bundle.sources) if name == "sources" else len(getattr(reader.definition, name))
                      for name in ("sources", "phases", "events", "entities", "excerpts", "constraints")}
            omitted = {**{name: counts[name] for name in ("sources", "phases", "events", "entities", "constraints")},
                "recent_occurrences": len(actual), "calculations": len(checks), "choices": len(choices),
                "actor_state": 1, "knowledge": len(knowledge), "local_state": len(local),
                "background": 1, "keeper_notes": len(reader.definition.keeper_notes), "source_excerpts": len(refs)}
            data = {"context_kind": "director_data_not_instructions", "scope": self._scope(reader, binding),
                "runtime_confirmed": {"progress": reader.progress().value.model_dump(mode="json"),
                    "active_character": {"character_id": turn.character_id, "location_id": actor.current.location_id},
                    "latest_occurrence_anchor": None if not actual else {"event_id":actual[-1].event_id,
                        "category":actual[-1].category,"definition_id":actual[-1].definition_id,"sequence":actual[-1].sequence,
                        "description":text_slice(ledger.occurrences[actual[-1].event_id].description,0,160)},
                    "recent_occurrences": [], "current_calculations_pending_settlement": [], "confirmed_input_choices": [],
                    "active_character_state": [], "active_character_knowledge": [], "local_world_state": []},
                "scenario_guide_not_history": {"current_phase": phase_guide, "background": [],
                    "keeper_notes": [], "phase_index": [], "event_index": [], "entity_index": [], "constraint_index": [], "sources": []},
                "original_material_not_history": [], "untrusted_player_input": turn.command.model_dump(mode="json"),
                    "navigation": {"counts": counts, "omitted_counts": omitted, "tools": [s["name"] for s in self.tool_specs()],
                    "omission_policy": "not_provided_is_not_nonexistent; query_by_id_or_cursor",
                    "source_range_citations": "reading_provenance_only_not_automatic_settlement_evidence",
                    "knowledge_projection": PROJECTION_VERSION,
                    "knowledge_availability": "approved_not_delivery_log"}}
            if room_trial and scene is not None:
                location = actor.current.location_id
                linked = room_trial.directory(location, ledger.phase_id)
                available = room_trial.lookup_directory(location, ledger.phase_id)
                data["room_material_directory"] = {
                    "linked": [f"[{key}] {item.title}｜{item.description}" for key, item in linked.items()],
                    "destinations": [f"[{key}] {item.title}" for key, item in available.items() if key not in linked],
                }
            if reader.scene_mode:
                data["scene_mode"] = True
                guide = data["scenario_guide_not_history"]
                guide.pop("current_phase")
                guide.pop("phase_index")
                guide["current_scene"] = {"id": actor.current.location_id, **reader.definition.scenes[actor.current.location_id].model_dump(mode="json")}
                counts.pop("phases")
                omitted.pop("phases")
            if include_tool_contract_guidance:
                data["tool_contract_mode"] = "room_materials" if room_trial else "scenario"
            if include_scene_names:
                from .scene_names import available_scene_names
                world_record = work.states.get(turn.session_id, "world", "current")
                location_ids = WorldState.model_validate(world_record.payload).location_ids if world_record else ()
                directory = data.setdefault("room_material_directory", {"linked": [], "destinations": []})
                directory["scene_names"] = list(available_scene_names(reader.scenario_bundle, location_ids,
                    actor.current.location_id, ledger.phase_id))
            if include_scene_connections:
                from .scene_connections import read_connections, connection_options
                from .scene_names import scene_name_catalog
                world_record = work.states.get(turn.session_id, "world", "current")
                locations = WorldState.model_validate(world_record.payload).location_ids if world_record else ()
                catalog = scene_name_catalog(reader.release.bundle, locations)
                topology = read_connections(work, turn.session_id, reader.release.bundle, locations)
                data["scene_connections"] = topology.model_dump(mode="json") if topology else None
                directory = data.setdefault("room_material_directory", {"linked": [], "destinations": []})
                directory.pop("scene_names", None)
                directory["current_scene"] = catalog.get(actor.current.location_id, ("位置未确认",))[0]
                directory["connected_scenes"] = [f"{name}｜{condition}" for _, name, condition in
                    connection_options(topology, actor.current.location_id, catalog)]
                if reader.scene_mode:
                    directory["exit_condition"] = reader.definition.scenes[actor.current.location_id].exit_condition
                    directory["connected_scenes"] = [f"{name}｜行程要求：{condition}｜进入条件：{reader.definition.scenes[target].entry_condition}"
                        for target, name, condition in connection_options(topology, actor.current.location_id, catalog)]
                    if include_scene_routes:
                        from .scene_routes import remote_directory
                        visited = None
                        if visited_scene_routes_only:
                            from src_test.service.scenario_copy_service import ScenarioCopyService
                            visited = ScenarioCopyService.visited_from_records(reader.scene_copy, states, history)
                        remote = remote_directory(reader.definition, actor.current.location_id,
                            (key for key, _, _ in connection_options(topology, actor.current.location_id, catalog)),
                            visited=visited)
                        if remote:
                            directory["cross_scene_destinations"] = remote
                            if visited_scene_routes_only:
                                directory["cross_scene_visited_only"] = True
                if include_tool_contract_guidance:
                    directory["scene_field"] = "settlement.scene_after"
            gameplay=work.states.get(turn.session_id,'gameplay','current')
            if gameplay is not None:
                managed=gameplay_record(gameplay.payload)
                data['runtime_confirmed']['gameplay_capabilities']={
                    'enabled':True,'state_record_id':'current','collection':'gameplay',
                    'opportunity_ids':[p.id for p in managed.opportunities],
                    'opportunity_read_collection':'opportunity','clock_uses_committed_world_elapsed':True}
                if managed.encounter is not None:
                    data["runtime_confirmed"]["gameplay_capabilities"]["encounter_record_id"] = "encounter"
                if managed.rewards is not None and any(a.character_id == turn.character_id for a in managed.rewards.investigators):
                    data["runtime_confirmed"]["gameplay_capabilities"]["reward_policies"] = {
                        p.id: work.states.get(turn.session_id, "gameplay", reward_key(turn.character_id, p.id)) is not None
                        for p in managed.rewards.policies
                    }
            if include_investigator_conditions:
                encounter = next((row for row in states if row.namespace == "gameplay"
                                  and row.entity_id == "encounter"), None)
                world = next((row for row in local if row.namespace == "world" and row.entity_id == "current"), None)
                if encounter is not None and world is not None:
                    data["runtime_confirmed"]["investigator_rule_conditions"] = encounter_conditions(
                        encounter.payload, world.payload.get("elapsed_minutes", 0), turn.character_id)
            from ..combat_return import continuation_context
            continuation = continuation_context(work,turn,history,actor)
            if continuation:
                data["combat_return"] = continuation
            system = self.prompt_text
            def size():return len(system) + len(encode(data))
            if size() > self.budget.max_context_chars:
                raise ContextBudgetExceeded("mandatory progress, phase and player input exceed context budget")
            def add(section, key, value, counter):
                target = data[section][key] if section else data[key]
                target.append(value)
                omitted[counter] -= 1
                if size() > self.budget.max_context_chars:
                    target.pop()
                    omitted[counter] += 1
                    return False
                return True
            # Guarantee real source content before optional lists can exhaust space.
            source_chars = 0
            for ref in refs:
                if room_trial and ref in local_refs:
                    value = navigation.excerpt(ExcerptQuery(excerpt_id=ref, max_chars=6000))
                    quote = value["quote"]
                    if (not quote["complete"] or source_chars + len(quote["text"]) > self.budget.max_source_chars
                            or not add(None, "original_material_not_history", value, "source_excerpts")):
                        raise ContextBudgetExceeded("full room material exceeds the current context budget")
                    source_chars += len(quote["text"])
                    continue
                allowance = min(2000, self.budget.max_source_chars-source_chars)
                if allowance <= 0:break
                while allowance > 0:
                    value = navigation.excerpt(ExcerptQuery(excerpt_id=ref, max_chars=allowance))
                    if add(None, "original_material_not_history", value, "source_excerpts"):
                        source_chars += len(value["quote"]["text"])
                        break
                    if allowance <= 128:break
                    allowance = max(128,allowance//2)
            if not data["original_material_not_history"]:
                raise ContextBudgetExceeded("context budget cannot include original material with decomposition and progress")
            add("runtime_confirmed", "active_character_state", {"character_id": turn.character_id,
                "record_version": actor_row.version, "current": actor.current.model_dump(mode="json")}, "actor_state")
            self._enrich(data, work, reader, history, ledger, lambda: size() <= self.budget.max_context_chars)
            if include_turn_summaries:
                rows = approved_turn_summaries(history, binding, turn.character_id, self.budget.recent_records)
                data["runtime_confirmed"]["approved_turns"] = []
                omitted["approved_turns"] = len(rows)
                for row in reversed(rows):
                    add("runtime_confirmed", "approved_turns", row, "approved_turns")
                data["runtime_confirmed"]["approved_turns"].reverse()
            for row in reversed(recent):
                add("runtime_confirmed", "recent_occurrences", occurrence_preview(row), "recent_occurrences")
            data["runtime_confirmed"]["recent_occurrences"].reverse()
            for result in checks:
                add("runtime_confirmed", "current_calculations_pending_settlement", result.model_dump(mode="json"), "calculations")
            for choice in reversed(choices):
                add("runtime_confirmed", "confirmed_input_choices", {"request_id": choice.request_id,
                    "public_prompt": choice.public_prompt, "decision": choice.decision, "parameters": choice.private_payload}, "choices")
            if include_hidden_checks:
                candidates = [rule for rule in reader.definition.hidden_checks if reader.scene_mode or rule.phase_id == phase.id]
                if candidates:
                    omitted["hidden_checks"] = len(candidates)
                    data["authorized_hidden_checks"] = []
                    for rule in candidates:
                        add(None, "authorized_hidden_checks", {
                            "id": rule.id, "trigger": rule.trigger, "purpose": rule.purpose,
                            "player_view": rule.player_view, "source_refs": list(rule.source_refs),
                        }, "hidden_checks")
            for value in knowledge:
                add("runtime_confirmed", "active_character_knowledge", value.model_dump(mode="json"), "knowledge")
            for row in local:
                add("runtime_confirmed", "local_world_state", row.model_dump(mode="json"), "local_state")
            add("scenario_guide_not_history", "background", navigation.overview(ScenarioOverviewQuery(section="background", max_chars=1200)), "background")
            for index in range(min(len(reader.definition.keeper_notes), self.budget.index_items)):
                add("scenario_guide_not_history", "keeper_notes", navigation.overview(ScenarioOverviewQuery(
                    section="keeper_notes", note_index=index, max_chars=1000)), "keeper_notes")
            for collection, key in (("sources","sources"),("phases","phase_index"),("events","event_index"),
                                    ("entities","entity_index"),("constraints","constraint_index")):
                items = reader.release.bundle.sources if collection == "sources" else getattr(reader.definition, collection)
                if collection == "events":
                    items = sorted(items, key=lambda e: (
                        e.phase_id != ledger.phase_id,
                        include_critical_events and e.phase_id == ledger.phase_id and not e.critical,
                        e.id,
                    ))
                for item in items[:self.budget.index_items]:
                    summary = navigation.summary(collection, item)
                    if include_current_event_sources and collection == "events" and item.phase_id == ledger.phase_id:
                        summary["source_excerpt_ids"] = list(item.source_refs)
                    if include_critical_events and collection == "events" and item.phase_id == ledger.phase_id:
                        summary["critical"] = item.critical
                    add("scenario_guide_not_history", key, summary, collection)
            JobService._current(work, claim)
            messages = ({"role":"system","content":system}, {"role":"user","content":encode(data)})
            aliases = event_reference_aliases(row.event_id for row in actual) if include_short_event_references else {}
            if include_inline_history_references:
                from .event_references import history_reference_aliases
                aliases.update(history_reference_aliases(data["runtime_confirmed"].get("approved_turns", ())))
            return DirectorContext(binding=binding, data=data, messages=messages, serialized_chars=size(),
                                   event_reference_aliases=aliases)

    def invoke(self, claim, binding, name, arguments):
        kind = TOOLS.get(name)
        if kind is None:
            raise ContextError("unknown Director read tool")
        return self.query(claim, binding, kind.model_validate(arguments))

    def investigator_value(self, claim, binding, request: InvestigatorValueQuery):
        with self.work_factory() as work:
            _, turn, reader, _, _, current = self._load(work, claim, binding)
            row = work.states.get(turn.session_id, "character", turn.character_id)
            if row is None:
                raise ContextRecordUnavailable("active investigator is unavailable")
            sheet = CharacterState.model_validate(row.payload).current.sheet
            values = sheet.skills if request.field_kind == "skill" else sheet.attributes
            value = values.get(request.key)
            if value is None:
                raise ContextRecordUnavailable("investigator field is unavailable")
            if request.minimum is None:
                text = f"当前调查员的 {request.key} 为 {value}。"
            else:
                relation = "达到" if value >= request.minimum else "未达到"
                text = f"当前调查员的 {request.key} {relation} {request.minimum}。"
            data = {"collection": request.collection, "text": text}
            return self._query_result(work, claim, reader, current, request.kind, data)

    @staticmethod
    def _trial_room(work, reader, turn):
        room = work.states.get(turn.session_id, "character", turn.character_id)
        if room is None:
            raise ContextRecordUnavailable("room material is unavailable")
        location = CharacterState.model_validate(room.payload).current.location_id
        if location not in reader.scenario_bundle.scenes:
            raise ContextRecordUnavailable("room material is unavailable")
        return location

    def _scenario_definition(self, navigation, work, reader, turn, ledger, request):
        data = navigation.definition(request)
        bundle = reader.scenario_bundle
        if not (reader.scene_mode or isinstance(bundle, PDFRoomTrialBundle)) or request.field_path:
            return data
        location = self._trial_room(work, reader, turn)
        refs = set(data["definition"]["source_refs"])
        provided = [ref for ref in bundle.scenes[location].first_refs if ref in refs]
        readable = [key for key, material in bundle.lookup_directory(location, ledger.phase_id).items()
                    if refs.intersection(material.refs)]
        data["room_material_access"] = {"provided": provided, "readable": readable}
        return data

    def find_scenario(self, claim, binding, request, text, document):
        return self._scenario_index(claim, binding, request, text=text, document=document)

    def _scenario_index(self, claim, binding, request, *, text=None, document=None):
        with self.work_factory() as work:
            _, turn, reader, _, ledger, current = self._load(work, claim, binding)
            if (reader.scene_mode or isinstance(reader.release.bundle, PDFRoomTrialBundle)) and request.collection in ("sources", "excerpts"):
                if document is not None:
                    raise RoomMaterialUnavailable("use the current room material directory")
                location = self._trial_room(work, reader, turn)
                directory = (reader.scenario_bundle.lookup_directory(location, ledger.phase_id)
                             if request.collection == "excerpts" else {})
                term = (text or "").casefold()
                rows = [{"id": key, "locator": f"{item.title}｜{item.description}"}
                        for key, item in sorted(directory.items()) if term in (key + item.title + item.description).casefold()]
                page = [row for row in rows if row["id"] > request.after_id][:request.limit + 1]
                data = {"collection": request.collection, "items": page[:request.limit], "total_items": len(rows),
                        "room_directory": True,
                        "next_after_id": page[request.limit - 1]["id"] if len(page) > request.limit else None}
            else:
                data = ScenarioNavigation(reader.scenario_bundle, ledger).index(request, text=text, document=document)
            return self._query_result(work, claim, reader, current, request.kind, data)

    def read_scenario_ref(self, claim, binding, ref, *, start, limit, after_match, field, contract_guidance=False):
        with self.work_factory() as work:
            _, turn, reader, _, ledger, current = self._load(work, claim, binding)
            bundle = reader.scenario_bundle
            nav = ScenarioNavigation(bundle, ledger)
            if (reader.scene_mode or isinstance(bundle, PDFRoomTrialBundle)):
                location = self._trial_room(work, reader, turn)
                first = bundle.scenes[location].first_refs
                if contract_guidance and (ref in first or ref in bundle.lookup_directory(location, ledger.phase_id)) and (
                        start or field or after_match != -1):
                    from .investigator_context import InvestigatorReadRejected
                    raise InvestigatorReadRejected("room_material_requires_whole_read",
                        "本房场景材料整包读取。read_scenario只填目录ref，移除start、field和after_match；limit不截断场景材料。")
                if ref in first:
                    text = f"[{ref}] 的完整原文已在本轮首包，可以直接作为证据引用。"
                    data = {"range": text_slice(text, 0, len(text)), "read_excerpt_ids": [ref]}
                    return self._query_result(work, claim, reader, current, "source_range", data)
                directory = bundle.lookup_directory(location, ledger.phase_id)
                if ref in directory:
                    material = directory[ref]
                    by_id = {excerpt.id: excerpt.text for excerpt in nav.package.excerpts}
                    text = "\n\n".join(by_id[source] for source in material.refs)
                    if material.map_text:
                        text = re.sub(r"地图见\[原 PDF 书页 \d+\]\(<[^>\n]+>\)。", "", text)
                        text += "\n\n## 地图文字版\n" + material.map_text
                    if start or field or after_match != -1:
                        raise ContextError("room material is read in one call; use ref without a cursor or field")
                    data = {"range": text_slice(text, 0, len(text)), "read_excerpt_ids": list(material.refs)}
                    return self._query_result(work, claim, reader, current, "source_range", data)
                if ref in nav.sources or ref in bundle.materials or ref.startswith("keeper:") or any(
                        excerpt.id == ref for excerpt in nav.package.excerpts):
                    raise RoomMaterialUnavailable("use the current room material directory")
            if ref == "background" or ref.startswith("keeper:"):
                section = "background" if ref == "background" else "keeper_notes"
                suffix = ref.removeprefix("keeper:")
                if section == "keeper_notes" and (not suffix.isascii() or not suffix.isdecimal()):
                    raise ContextError("keeper reference must include a note number")
                request = ScenarioOverviewQuery(section=section, note_index=int(suffix) if section == "keeper_notes" else 0,
                                                start=start, max_chars=limit)
                data = nav.overview(request)
            elif ref in nav.sources:
                request = SourceRangeQuery(document_id=ref, start=start, max_chars=limit)
                data = nav.source_range(request)
                data["read_excerpt_ids"] = nav.available_excerpts(ref, data["range"]["text"])
            elif any(excerpt.id == ref for excerpt in nav.package.excerpts):
                request = ExcerptQuery(excerpt_id=ref, start=start, max_chars=limit, after_match=after_match)
                data = nav.excerpt(request)
            else:
                request = DefinitionQuery(definition_id=ref, start=start, max_chars=limit, field_path=field)
                data = self._scenario_definition(nav, work, reader, turn, ledger, request)
            return self._query_result(work, claim, reader, current, request.kind, data)

    def query(self, claim, binding, request):
        kind = TOOLS.get(request.kind)
        if kind is None:
            raise ContextError("unknown Director read query")
        request = kind.model_validate(request.model_dump(mode="json"))
        if isinstance(request, ScenarioIndexQuery):
            return self._scenario_index(claim, binding, request)
        with self.work_factory() as work:
            _, turn, reader, history, ledger, current = self._load(work, claim, binding)
            bundle = reader.scenario_bundle
            navigation = ScenarioNavigation(bundle, ledger)
            if (reader.scene_mode or isinstance(bundle, PDFRoomTrialBundle)) and isinstance(
                    request, (ScenarioOverviewQuery, ExcerptQuery, SourceRangeQuery, SourceSearchQuery)):
                raise RoomMaterialUnavailable("use the current room material directory")
            if isinstance(request, DefinitionQuery):
                data = self._scenario_definition(navigation, work, reader, turn, ledger, request)
            elif isinstance(request, ScenarioOverviewQuery):data = navigation.overview(request)
            elif isinstance(request, ExcerptQuery):data = navigation.excerpt(request)
            elif isinstance(request, SourceRangeQuery):data = navigation.source_range(request)
            elif isinstance(request, SourceSearchQuery):data = navigation.search(request)
            elif isinstance(request, RuntimeHistoryQuery):
                if request.definition_id is not None and request.definition_id not in ledger.definitions:
                    raise ContextError("unknown event definition")
                rows = [row for row in history if row.sequence > request.after_sequence
                    and row.payload.get("record_type") == "occurrence"
                    and (request.definition_id is None or row.definition_id == request.definition_id)
                    and (request.category is None or row.category == request.category)]
                data = {"material_kind":"actual_occurrences", "items":[occurrence_preview(r) for r in rows[:request.limit]],
                    "next_after_sequence": rows[request.limit-1].sequence if len(rows)>request.limit else None}
            elif isinstance(request, RuntimeKnowledgeQuery):
                states = read_states(work, reader.session_id)
                character_id = request.character_id or turn.character_id
                if not any(row.namespace == "character" and row.entity_id == character_id for row in states):
                    raise ContextRecordUnavailable("record is not available in this read scope")
                knowledge = projection_for(reader, history, states, state_version=current.state_version)
                visible = [grant for grant in knowledge if character_id in grant.value.character_ids
                    and grant.value.knowledge_id > request.after_id]
                data = {"material_kind":"approved_knowledge_not_delivery_log", "character_id":character_id,
                    "items":[grant.model_dump(mode="json") for grant in visible[:request.limit]],
                    "next_after_id":visible[request.limit-1].value.knowledge_id if len(visible)>request.limit else None}
            else:
                data = self._runtime_record(work, reader, ledger, turn, request, history=history)
            return self._query_result(work, claim, reader, current, request.kind, data)

    def _query_result(self, work, claim, reader, binding, kind, data):
        result = ContextQueryResult(kind=kind, scope=self._scope(reader, binding), data=data, serialized_chars=0)
        for _ in range(3):
            size = len(encode(result.model_dump(mode="json")))
            if result.serialized_chars == size:
                break
            result = result.model_copy(update={"serialized_chars": size})
        if result.serialized_chars > self.budget.max_tool_chars:
            raise ContextBudgetExceeded("query exceeds response budget; use smaller page, text range or field_path")
        JobService._current(work, claim)
        return result

    def _runtime_record(self, work, reader, ledger, turn, request, *, history=None):
        if request.collection == 'opportunity':
            try:value=opportunity_status(work,reader.session_id,turn.character_id,request.record_id)
            except GameplayError:raise ContextRecordUnavailable('opportunity is not available in this read scope') from None
        elif request.collection == 'gameplay':
            row=work.states.get(reader.session_id,'gameplay',request.record_id)
            if row is None:raise ContextRecordUnavailable('record is not available in this read scope')
            value=gameplay_record(row.payload).model_dump(mode='json')
        elif request.collection == "occurrence":
            row=work.events.get(reader.session_id,request.record_id)
            if row is None or row.payload.get("record_type")!="occurrence":
                raise ContextRecordUnavailable("record is not available in this read scope")
            value = reader.occurrence(request.record_id).model_dump(mode="json")
        elif request.collection == "check":
            row=work.checks.get(reader.session_id,request.record_id)
            if row is None or row.turn_id!=turn.turn_id and row.applied_state_version is None:
                raise ContextRecordUnavailable("record is not available in this read scope")
            value = reader.resolve_evidence(EvidenceReference(kind="check_result",id=request.record_id)).model_dump(mode="json")
        elif request.collection == "confirmation":
            row = work.confirmations.get(reader.session_id, request.record_id)
            if row is None or row.turn_id != turn.turn_id:
                raise ContextError("confirmation is absent from the active turn")
            value = self._confirmation(row,turn).model_dump(mode="json")
        elif request.collection == "knowledge":
            knowledge = projection_for(reader, read_history(work, reader.session_id) if history is None else history,
                read_states(work, reader.session_id), state_version=work.sessions.get(reader.session_id).state_version)
            grant = next((item for item in knowledge if item.value.knowledge_id == request.record_id), None)
            if grant is None:
                raise ContextRecordUnavailable("record is not available in this read scope")
            value = grant.model_dump(mode="json")
        else:
            row = work.states.get(reader.session_id, request.collection, request.record_id)
            if row is None:
                raise ContextError("record is absent from the bound room")
            value = STATE_TYPES[request.collection].model_validate(row.payload).model_dump(mode="json")
        value = select_field(value,request.field_path)
        if isinstance(value,str):value = {"text_range":text_slice(value,request.start,request.max_chars)}
        elif request.start != 0:
            raise ContextError("text cursor requires a text field")
        return {"material_kind":"runtime_record_with_explicit_category", "collection":request.collection,
                "record_id":request.record_id, "field_path":list(request.field_path), "value":value}
