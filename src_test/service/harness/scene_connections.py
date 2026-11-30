"""Deterministic name/edge checks. Conditions remain semantic review material."""
from src_test.domain.game.scene_connections import SceneConnections
from src_test.domain.game.room_state import CharacterState
from .scene_names import SceneNameRejected

TOPOLOGY_KEY="scene-connections"


def read_connections(work,session_id,bundle,location_ids):
    from src_test.domain.scenario.models import SceneScenarioPackage
    if isinstance(bundle.definition, SceneScenarioPackage):
        from types import SimpleNamespace
        from src_test.service.scenario_copy_service import ScenarioCopyService
        definition = ScenarioCopyService.read(work, session_id, SimpleNamespace(bundle=bundle,bundle_hash=bundle.bundle_hash))[1].decomposition
        return SceneConnections(bundle_hash=bundle.bundle_hash, connections=tuple({
            "origin": e.origin, "destination": e.destination, "condition": e.travel_requirement,
            "source_refs": e.source_refs} for e in definition.connections))
    row=work.states.get(session_id,"director",TOPOLOGY_KEY)
    if row is None:return None
    topology=SceneConnections.model_validate(row.payload)
    locations=set(location_ids)
    excerpts={e.id for e in bundle.definition.excerpts}
    if topology.bundle_hash!=bundle.bundle_hash or any(
            edge.origin not in locations or edge.destination not in locations
            or not set(edge.source_refs)<=excerpts for edge in topology.connections):
        raise SceneNameRejected("scene_connections_changed","本局场景连接配置与绑定剧本不一致，未应用位置变更，请房主检查。")
    return topology


def connection_options(topology,origin,catalog):
    return tuple((edge.destination,catalog[edge.destination][0],edge.condition)
        for edge in topology.connections if edge.origin==origin and edge.destination in catalog) if topology else ()


def validate_destination(topology,origin,target,catalog):
    if origin==target:return
    choices=connection_options(topology,origin,catalog)
    if topology is not None and any(key==target for key,_,_ in choices):return
    names="、".join(name for _,name,_ in choices) or "暂无已配置的相连场景"
    current=catalog.get(origin,("位置未确认",))[0]
    code="scene_not_connected" if topology is not None else "scene_connections_not_configured"
    raise SceneNameRejected(code,f"本次位置变更未应用，当前仍在{current}。scene_after可保持当前场景；"
        f"与当前场景直接相连的目标为：{names}。进入条件仍需依据剧本和本局事实判断。"
        "请修正结束场景，或同步修改事实与正文，不能只把已经抵达改成仍在原地来绕过错误。")


def scene_position_comparison(context,proposal,topology=None,*,plain_labels=False):
    actor=context.turn.character_id
    row=next(r for r in context.states if r.namespace=="character" and r.entity_id==actor)
    before=CharacterState.model_validate(row.payload).current.location_id
    after=before
    for step in proposal.steps:
        if step.kind=="move_character" and step.character_id==actor:after=step.to_location_id
    names={e.id:e.name for e in context.scenario.definition.entities if e.kind=="location"}
    topology = SceneConnections.model_validate(topology) if topology else None
    routes = []
    for step in proposal.steps:
        if step.kind == "move_character" and step.character_id == actor:
            edge = next((e for e in topology.connections if (e.origin,e.destination) ==
                         (step.from_location_id, step.to_location_id)), None) if topology else None
            routes.append(f"本次连接条件：{edge.condition}（原文：{'、'.join(edge.source_refs)}）" if edge
                          else "本次移动没有匹配的受信连接。")
    return before,after,(f"当前已确认场景：{names.get(before,'位置未确认')}\n"
        f"本轮拟结算后场景：{names.get(after,'位置未确认')}\n"
        f"程序位置变更：{'保持原场景' if before==after else '移动至上述结束场景'}。"
        + ("这是本版提案的实际预演位置，请与F及P的实际抵达含义对照。" if plain_labels else
         "这是本版提案的实际预演位置，请与F1及P1的实际抵达含义对照。") +
        ("\n" + "\n".join(routes) if routes else ""))
