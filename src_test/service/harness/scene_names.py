"""Version-bound scene naming, never narrative routing or condition evaluation."""
from unicodedata import normalize

from src_test.domain.game.director_actions import ActionRejected


class SceneNameRejected(ActionRejected):
    def __init__(self, code, instruction):
        super().__init__(code)
        self.instruction = instruction


def scene_name_catalog(bundle, location_ids):
    registered = set(location_ids)
    scenes = getattr(bundle, "scenes", {})
    catalog = {}
    for entity in bundle.definition.entities:
        if entity.kind != "location" or entity.id not in registered:
            continue
        aliases = {entity.name}
        # The room-material builder stores its author-facing short title here.
        title = getattr(scenes.get(entity.id), "guidance", "")
        if title and len(title) <= 100 and "\n" not in title and "\r" not in title:
            aliases.add(title)
        catalog[entity.id] = (entity.name, frozenset(normalize("NFC", s).strip() for s in aliases))
    return catalog


def available_scene_names(bundle, location_ids, location, phase):
    catalog = scene_name_catalog(bundle, location_ids)
    if hasattr(bundle, "lookup_directory") and location in bundle.scenes:
        refs = set(bundle.scenes[location].first_refs)
        refs.update(ref for material in bundle.lookup_directory(location, phase).values() for ref in material.refs)
        catalog = {key: value for key, value in catalog.items()
                   if key in bundle.scenes and set(bundle.scenes[key].first_refs) <= refs}
    return tuple(dict.fromkeys(value[0] for value in catalog.values()))


def resolve_scene_name(bundle, location_ids, name, *, candidates=(), field="move_to"):
    catalog = scene_name_catalog(bundle, location_ids)
    value = normalize("NFC", name).strip()
    matches = [key for key, (_, aliases) in catalog.items() if value in aliases]
    if len(matches) == 1:
        return matches[0]
    reason = "该场景名称不唯一" if matches else "没有找到这个已登记的场景名称"
    options = "、".join(candidates or dict.fromkeys(item[0] for item in catalog.values())) or "暂无可识别的场景名称"
    raise SceneNameRejected("scene_name_ambiguous" if matches else "scene_name_not_found",
        f"本次换场未应用，当前位置未改变。{reason}。{field}请填写完整中文场景名，不填写材料编号或内部ID。"
        f"本轮目录涉及的场景名称：{options}。列名不表示已满足进入条件；按剧本和本局事实判断。"
        "请修正后重新提交；若正文仍叙述实际抵达，不要仅删掉换场。")
