"""Private, review-bound combat request in the room settlement transaction."""
import json
from uuid import uuid4

from src_test.domain.game.director import director_work_id
from src_test.domain.game.director_actions import ActionRejected
from src_test.domain.game.room_state import CharacterState
from src_test.domain.game.settlement import SettlementConflict
from .runtime_history import read_states

KEY = "room-combat"


def current_combat(work, room, *, lock=False):
    return work.states.get(room, "director", KEY, for_update=lock)


def validate_player(character):
    sheet = character.current.sheet
    values = [sheet.attributes.get(k) for k in ("strength", "constitution", "size", "dexterity")]
    values.extend(sheet.skills.get(k) for k in ("brawl", "dodge"))
    if any(not n or n > 100 for n in values) or not 0 < sheet.vitals.hit_points <= 100:
        raise ActionRejected("combat_player_card_incomplete")


def capture_context(frame, record):
    """Keep only delivered source text, never previous proposals or provider messages."""
    scene = frame.data["scenario_guide_not_history"]["current_scene"]
    originals = frame.data["original_material_not_history"]
    first = {row["excerpt_id"]: row["quote"]["text"] for row in originals}
    extra = {}
    for raw in record.tool_history:
        entry = json.loads(raw)
        response = entry["response"]
        if entry["tool"] != "read_scenario" or response.get("status") != "ok":
            continue
        result = response["result"]
        if not isinstance(result, dict) or not result.get("text"):
            continue
        ref = entry["arguments"].get("ref")
        text = result["text"]
        if ref in first and "完整原文已在本轮首包" in text:
            continue
        if text not in first.values():
            extra.setdefault(text, ref)
    return dict(location=scene["title"], location_id=scene["id"], first=first,
                extra=[{"ref": ref, "text": text} for text, ref in extra.items()],
                recent=[r["facts"] for r in frame.data["runtime_confirmed"].get("approved_turns", ())
                        if r.get("facts")][-5:])


def enqueue(work, turn, receipt):
    room = turn.session_id
    previous = current_combat(work, room, lock=True)
    if previous and previous.payload["status"] != "returned":
        raise SettlementConflict("another combat is bound to this room")
    row = work.states.get(room, "director", director_work_id(turn.turn_id), for_update=True)
    context = row and row.payload.get("combat_context")
    if not context or row.payload.get("staged_proposal") != receipt.proposal.model_dump(mode="json"):
        raise SettlementConflict("combat requires the approved director proposal")
    chars = read_states(work, room, ("character", "npc", "inventory"))
    player = next(x for x in chars if x.namespace == "character" and x.entity_id == turn.character_id)
    card = CharacterState.model_validate(player.payload)
    if card.current.location_id != context["location_id"]:
        raise SettlementConflict("combat scene changed")
    validate_player(card)
    # Freeze already-settled numbers; later reads must never re-apply the steps.
    people = [{"actor": turn.character_id, "kind": "character",
               "value": card.current.model_dump(mode="json"),
               "max_hp": card.baseline.sheet.vitals.hit_points}]
    facts = [receipt.proposal.fact_summary, *context.get("recent", [])]
    for item in chars:
        if item.namespace != "npc":
            continue
        location = item.payload.get("location_id")
        if location == card.current.location_id or (
                location is None and any(item.payload["name"] in fact for fact in facts if fact)):
            people.append({"actor": item.entity_id, "kind": "npc", "value": item.payload})
    for person in people:
        person["items"] = [item.payload["name"] for item in chars if item.namespace == "inventory"
            and item.payload["quantity"] > 0 and item.payload["holder"] == {
                "id": person["actor"], "kind": person["kind"]}]
    request = dict(id=uuid4().hex, status="pending", turn_id=turn.turn_id,
                   user_id=turn.user_id, character_id=turn.character_id,
                   state_version=receipt.state_version, receipt_id=receipt.receipt_id,
                   proposal_hash=receipt.proposal_hash, bundle_hash=receipt.bundle_hash,
                   release_id=receipt.release_id, context=context, people=people,
                   facts=receipt.proposal.fact_summary, message=turn.command.message,
                   version=0, attempts=0)
    work.states.put(room, "director", KEY, request, expected_version=previous.version if previous else None)
