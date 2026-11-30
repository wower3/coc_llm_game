"""Bind short references to authorized memory sources for one Director execution."""

from src_test.domain.game.director_actions import ActionRejected
from src_test.service.harness.material_view import CATEGORIES


def project_source_page(data, refs, sources, *, describe_audience=None):
    items = []
    for row in data["items"]:
        source = row["reference"]
        key = (source["kind"], source["id"], source["content_hash"])
        if key not in refs:
            ref = f"m{len(refs) + 1}"
            refs[key] = ref
            sources[ref] = source
        audience = row["character_ids"]
        scope = "仅主持" if audience is None else f"获知角色 {'、'.join(audience)}"
        if describe_audience is not None:
            scope = describe_audience(audience)
        items.append({"ref": refs[key], "text": f"{CATEGORIES[row['category']]}｜{scope}｜{row['text']}"})
    return {"items": items, **({"next_cursor": data["next_cursor"]} if data["next_cursor"] else {})}


def bind_sources(items, sources):
    for item in items:
        if any(ref not in sources for ref in item["sources"]):
            raise ActionRejected("memory_source_ref_not_provided")
        item["sources"] = [sources[ref] for ref in item["sources"]]
