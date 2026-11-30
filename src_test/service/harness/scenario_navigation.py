"""Frozen scenario navigation. Literal search is reading, never progress inference."""

from src_test.domain.game.context import ContextError


def text_slice(text, start, max_chars):
    if start > len(text):
        raise ContextError("text cursor is outside the saved material")
    end = min(len(text), start + max_chars)
    return {"text": text[start:end], "start": start, "end": end, "total_chars": len(text),
            "complete": start == 0 and end == len(text), "next_start": end if end < len(text) else None}


def select_field(value, path):
    for key in path:
        if isinstance(value,dict) and key in value:
            value = value[key]
        elif isinstance(value,list) and key.isdecimal() and int(key) < len(value):
            value = value[int(key)]
        else:
            raise ContextError("field is absent from this record")
    return value


class ScenarioNavigation:
    def __init__(self, bundle, ledger):
        self.bundle, self.package, self.ledger = bundle, bundle.definition, ledger
        self.sources = {s.document.id: s for s in bundle.sources}

    def relation(self, phase_id):
        return "current" if phase_id == self.ledger.phase_id else "visited" if phase_id in self.ledger.entered else "unentered"

    def summary(self, collection, item):
        value = {"id": item.document.id if collection == "sources" else item.id, "material_kind": "definition_not_history"}
        if collection == "sources":
            value.update(kind=item.document.kind, chars=len(item.text), text_sha256=item.text_sha256)
        elif collection == "phases":
            value.update(title=item.title[:160], title_chars=len(item.title), stage_relation=self.relation(item.id))
        elif collection == "events":
            value.update(title=item.title[:160], title_chars=len(item.title), phase_id=item.phase_id, stage_relation=self.relation(item.phase_id),
                         has_recorded_occurrence=item.id in self.ledger.definitions_seen,
                         occurrence_status="recorded" if item.id in self.ledger.definitions_seen else "not_recorded")
            if self.ledger.scene_mode:
                value.pop("phase_id", None)
                value.pop("stage_relation", None)
        elif collection == "entities":
            value.update(name=item.name[:160], name_chars=len(item.name), entity_kind=item.kind)
        elif collection == "excerpts":
            value.update(document_id=item.document_id, locator=item.locator[:160], locator_chars=len(item.locator), chars=len(item.text))
        else:
            value.update(constraint_kind=item.kind, before_id=item.before_id, after_id=item.after_id)
        return value

    def index(self, request, text=None, document=None):
        values = self.bundle.sources if request.collection == "sources" else getattr(self.package, request.collection)
        rows = sorted((self.summary(request.collection, item) for item in values), key=lambda value: value["id"])
        if document is not None:
            if document not in self.sources or request.collection != "excerpts":
                raise ContextError("document browsing requires a bound source and the excerpt collection")
            rows = [row for row in rows if row["document_id"] == document]
        if text:
            query = text.casefold()
            rows = [row for row in rows if any(query in str(row.get(key, "")).casefold()
                    for key in ("id", "title", "name", "locator", "document_id", "before_id", "after_id"))]
        page = [row for row in rows if row["id"] > request.after_id][:request.limit+1]
        return {"collection": request.collection, "items": page[:request.limit], "total_items": len(rows),
                "next_after_id": page[request.limit-1]["id"] if len(page) > request.limit else None}

    def available_excerpts(self, document_id, text):
        source = self.sources[document_id].text
        refs = []
        for excerpt in self.package.excerpts:
            if excerpt.document_id != document_id or excerpt.text not in text:
                continue
            if source.find(excerpt.text, source.find(excerpt.text) + 1) == -1:
                refs.append(excerpt.id)
        return refs[:20]

    def definition(self, request):
        for collection in ("phases", "events", "entities", "constraints"):
            for item in getattr(self.package, collection):
                if item.id == request.definition_id:
                    value = select_field(item.model_dump(mode="json"),request.field_path)
                    if isinstance(value,str):value={"text_range":text_slice(value,request.start,request.max_chars)}
                    elif request.start != 0:raise ContextError("text cursor requires a text field")
                    return {**self.summary(collection, item), "field_path":list(request.field_path), "definition": value}
        raise ContextError("definition is absent from the bound scenario")

    def excerpt(self, request):
        excerpt = next((e for e in self.package.excerpts if e.id == request.excerpt_id), None)
        if excerpt is None:
            raise ContextError("excerpt is absent from the bound scenario")
        source = self.sources[excerpt.document_id]
        matches, cursor = [], request.after_match+1
        while len(matches) < 6:
            position = source.text.find(excerpt.text, cursor)
            if position < 0:
                break
            matches.append(position)
            cursor = position+1
        # Do not choose a surrounding occurrence when the same quote repeats.
        first = source.text.find(excerpt.text)
        ambiguous = source.text.find(excerpt.text, first+1) >= 0
        return {"material_kind": "original_quote_not_history", "excerpt_id": excerpt.id,
            "document_id": excerpt.document_id, "locator": excerpt.locator, "text_sha256": source.text_sha256,
            "quote": text_slice(excerpt.text, request.start, request.max_chars), "ambiguous_position": ambiguous,
            "candidate_starts": matches[:5], "next_after_match": matches[4] if len(matches)>5 else None,
            "position_policy": "candidates_only_no_automatic_context_choice"}

    def source_range(self, request):
        source = self.sources.get(request.document_id)
        if source is None:
            raise ContextError("source is absent from the bound scenario")
        return {"material_kind": "original_source_not_history", "document_id": request.document_id,
                "text_sha256": source.text_sha256, "range": text_slice(source.text, request.start, request.max_chars)}

    def overview(self, request):
        if request.section == "background":
            text = self.package.background
        else:
            if request.note_index >= len(self.package.keeper_notes):
                raise ContextError("keeper note is absent")
            text = self.package.keeper_notes[request.note_index]
        return {"material_kind": "scenario_guide_not_history", "section": request.section,
                "note_index": request.note_index, "total_notes": len(self.package.keeper_notes),
                "range": text_slice(text, request.start, request.max_chars)}

    def search(self, request):
        source = self.sources.get(request.document_id)
        if source is None or request.start > len(source.text):
            raise ContextError("source or search cursor is absent")
        results, cursor = [], request.start
        while len(results) <= request.limit:
            position = source.text.find(request.text, cursor)
            if position < 0:
                break
            results.append({"start": position, "end": position+len(request.text),
                            "preview": source.text[max(0,position-60):min(len(source.text),position+len(request.text)+100)]})
            cursor = position+1
        return {"material_kind": "search_matches_not_history", "document_id": request.document_id,
            "text_sha256": source.text_sha256, "matches": results[:request.limit],
            "next_start": results[request.limit-1]["start"]+1 if len(results)>request.limit else None,
            "search_semantics": "literal_case_sensitive_navigation_only"}
