"""Bounded topological queries; Agents decide meaning, permission and disclosure."""
from collections import deque

from src_test.domain.game.director_actions import ActionRejected
from src_test.domain.scenario.preparation import digest
from src_test.service.scenario_copy_service import ScenarioCopyService
from .scene_connections import read_connections
from .scene_names import SceneNameRejected, resolve_scene_name


def remote_directory(package, origin, adjacent, *, visited=None):
    """v34 supplies trusted visited IDs; None preserves the legacy v33 scope."""
    excluded = {origin, *adjacent}
    entities = {e.id: e for e in package.entities if e.kind == "location"}
    return [f"{entities[key].name}｜{entities[key].description[:180]}" for key, scene in package.scenes.items()
            if key not in excluded and key in entities and (visited is None or key in visited)]


def route_basis(copy, origin, character, version):
    return digest([copy.content_hash, origin, character, version])


def find_path(topology, origin, target, visited):
    queue, seen = deque([(origin,)]), {origin}
    while queue:
        path = queue.popleft()
        if path[-1] == target:
            return path
        if len(path) >= 64:
            continue
        for edge in topology.connections:
            node = edge.destination
            if edge.origin != path[-1] or node in seen or (node != target and node not in visited):
                continue
            seen.add(node)
            queue.append((*path, node))
    raise SceneNameRejected("scene_route_not_found",
        "未找到经已访问中间场景到达目标的路线；查询未改变位置。不要编造通路、许可或抵达，请按实际可行行动继续。")


def route_packet(copy, topology, path):
    scenes = copy.decomposition.scenes
    names = {e.id: e.name for e in copy.decomposition.entities if e.kind == "location"}
    segments = []
    for a, b in zip(path, path[1:]):
        edge = next(e for e in topology.connections if (e.origin, e.destination) == (a, b))
        segments.append({"from": names[a], "to": names[b],
            "exit_condition": scenes[a].exit_condition, "entry_condition": scenes[b].entry_condition,
            "travel_requirement": edge.condition})
    return {"path": [names[key] for key in path], "segments": segments}


def query_route(contexts, claim, binding, scene_name):
    from src_test.domain.game.room_state import CharacterState, WorldState
    with contexts.work_factory() as work:
        _, turn, reader, _, _, current = contexts._load(work, claim, binding)
        if reader.scene_copy is None:
            raise ActionRejected("scene_route_requires_scene_mode")
        actor = CharacterState.model_validate(work.states.get(turn.session_id, "character", turn.character_id).payload)
        origin = actor.current.location_id
        locations = WorldState.model_validate(work.states.get(turn.session_id, "world", "current").payload).location_ids
        bundle = reader.release.bundle
        target = resolve_scene_name(bundle, locations, scene_name, field="scene_name")
        topology = read_connections(work, turn.session_id, bundle, locations)
        if target == origin:
            raise SceneNameRejected("scene_route_already_here", "目标就是当前场景，无需跨场景路线。")
        visited = ScenarioCopyService.visited_ids(work, turn.session_id, reader.scene_copy)
        path = find_path(topology, origin, target, visited)
        bound = {"path": list(path), "basis": route_basis(reader.scene_copy, origin, turn.character_id, current.state_version)}
        ref = "route-" + digest([turn.turn_id, bound])[:24]
        public = {"route_ref": ref, **route_packet(reader.scene_copy, topology, path),
            "instruction": "仅为路线与当前条件，不表示已获许可或抵达。按需补读材料；提案填写route_ref，scene_after只能为实际走到的本路线地点。"}
        result = contexts._query_result(work, claim, reader, current, "scene_route", public)
        return bound, result.data


def selected_path(work, frame, record, request, reader, origin, target, topology, catalog):
    from .scene_connections import validate_destination
    ref = request.settlement.route_ref
    if not ref:
        validate_destination(topology, origin, target, catalog)
        return (origin,) if target == origin else (origin, target)
    route = record.scene_routes.get(ref)
    if route is None or route.get("basis") != route_basis(reader.scene_copy, origin, record.character_id, frame.binding.state_version):
        raise SceneNameRejected("scene_route_stale_or_not_read", "路线未在本轮查询或当前依据已改变，请重新调用find_scene_route。")
    path = tuple(route["path"])
    if not path or path[0] != origin or target not in path:
        raise ActionRejected("scene_route_destination_mismatch")
    path = path[:path.index(target) + 1]
    for a, b in zip(path, path[1:]):
        validate_destination(topology, a, b, catalog)
    visited = ScenarioCopyService.visited_ids(work, record.session_id, reader.scene_copy)
    if not set(path[1:-1]) <= visited:
        raise ActionRejected("scene_route_intermediate_not_visited")
    return path
