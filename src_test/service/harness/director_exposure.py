"""Track material actually supplied in a call chain, not all IDs in a database."""

from src_test.domain.game.director import ProvidedReferences


class Exposure:
    def __init__(self):
        self.values={key:set() for key in ProvidedReferences.model_fields}

    @classmethod
    def from_record(cls, record):
        value = cls()
        value.values = {key:set(items) for key,items in record.model_dump().items()}
        return value

    def add(self,key,value):
        if value is not None:self.values[key].add(value)

    def initial(self,frame,*,visible=None):
        data=frame.data if visible is None else visible
        runtime,guide=data["runtime_confirmed"],data["scenario_guide_not_history"]
        if "current_phase" in guide:
            self.add("phase_ids",guide["current_phase"]["id"])
        for row in guide.get("phase_index", ()):self.add("phase_ids",row["id"])
        for row in guide.get("entity_index", ()):self.add("entity_ids",row["id"])
        for row in guide.get("event_index", ()):self.add("event_definition_ids",row["id"])
        for row in data["original_material_not_history"]:self.add("source_excerpt_ids",row["excerpt_id"])
        approved_turns = frame.data["runtime_confirmed"].get("approved_turns")
        for row in runtime.get("recent_occurrences", ()):
            if approved_turns is None:
                self.add("event_ids",row["event_id"])
            if visible is not None:
                self.add("event_definition_ids", row.get("definition_id"))
                for entity_id in row.get("entity_ids", ()):
                    self.add("entity_ids", entity_id)
        for turn in approved_turns or ():
            for ref in turn["refs"]:
                self.add("event_ids", ref)
        if approved_turns is None and runtime.get("latest_occurrence_anchor"):
            self.add("event_ids",runtime["latest_occurrence_anchor"]["event_id"])
        for row in runtime.get("current_calculations_pending_settlement", ()):self.add("check_ids",row["check_id"])

    def tool(self,name,result,*,require_excerpt_text=False):
        data=result.data
        if name=="scenario_excerpt":
            if not require_excerpt_text or data["quote"]["text"]:
                self.add("source_excerpt_ids",data["excerpt_id"])
        elif name=="source_range":
            for excerpt in data.get("read_excerpt_ids", ()):self.add("source_excerpt_ids",excerpt)
        elif name=="runtime_history":
            for row in data["items"]:self.add("event_ids",row["event_id"])
        elif name=="runtime_record":
            key={"occurrence":"event_ids","check":"check_ids"}.get(data["collection"])
            if key:self.add(key,data["record_id"])
        elif name=="scenario_index":
            key={"phases":"phase_ids","entities":"entity_ids","events":"event_definition_ids"}.get(data["collection"])
            if key:
                for row in data["items"]:self.add(key,row["id"])
        elif name=="scenario_definition":
            if "stage_relation" in data:
                self.add("event_definition_ids" if "phase_id" in data else "phase_ids",data["id"])
            elif "entity_kind" in data:self.add("entity_ids",data["id"])
            elif "occurrence_status" in data:self.add("event_definition_ids",data["id"])

    def record(self):return ProvidedReferences(**{key:tuple(sorted(values)) for key,values in self.values.items()})

    def validate(self,draft,frame):
        paths=[]
        phase=frame.data["runtime_confirmed"]["progress"].get("confirmed_phase_id")
        assessment,proposal=getattr(draft,"assessment",None),draft.proposal
        if not frame.data.get("scene_mode"):
            if assessment is None or assessment.confirmed_phase_id!=phase:paths.append("assessment.confirmed_phase_id_mismatch")
            if assessment is not None:
                if not set(assessment.supporting_event_ids)<=self.values["event_ids"]:paths.append("assessment.supporting_event_ids_not_provided")
                if not set(assessment.source_excerpt_ids)<=self.values["source_excerpt_ids"]:paths.append("assessment.source_excerpt_ids_not_read")
                if assessment.suggested_phase_id and assessment.suggested_phase_id not in self.values["phase_ids"]:
                    paths.append("assessment.suggested_phase_id_not_provided")
        elif proposal.progress is not None:
            paths.append("scene_mode_has_no_phase_revisions")
        if not set(proposal.action.target_entity_ids)<=self.values["entity_ids"]:paths.append("proposal.action.unknown_targets")
        evidence=[]
        for fact in proposal.facts:
            if fact.subject_entity_id not in self.values["entity_ids"]:paths.append("proposal.facts.unknown_subject")
            evidence.extend(fact.evidence)
        if proposal.progress and not frame.data.get("scene_mode"):
            progress=proposal.progress
            expected=assessment.suggested_phase_id if assessment.assessment in ("propose_transition","correct_drift") else phase
            if progress.phase_id!=expected:paths.append("proposal.progress.assessment_mismatch")
            if progress.phase_id not in self.values["phase_ids"]:paths.append("proposal.progress.unknown_phase")
            if not set(progress.event_definition_ids)<=self.values["event_definition_ids"]:paths.append("proposal.progress.unknown_event_definitions")
            evidence.extend(progress.evidence)
        for ref in evidence:
            key={"source_excerpt":"source_excerpt_ids","game_event":"event_ids","check_result":"check_ids"}[ref.kind]
            if ref.id not in self.values[key]:paths.append("proposal.evidence.not_provided")
        return tuple(dict.fromkeys(paths))
