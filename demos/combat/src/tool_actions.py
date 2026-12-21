"""Native tools adapt to one action/settlement pipeline."""
from .contracts import DemoError, Propose
from . import names

def action_for(name, parsed, state, catalogue, *, response_decision=None):
    base=parsed.model_dump()
    if name=="request_combat_check":
        base.update(action_type="general_check",
                    statistic=names.statistic(state,parsed.actor_ref,parsed.statistic))
    elif name=="declare_melee_attack":
        base.pop("weapon_name")
        base.update(action_type="melee_attack",weapon_ref=names.resolve_item(
            state,catalogue,parsed.actor_ref,parsed.weapon_name,"attack"))
    elif name=="respond_to_attack":
        # Bind only the exchange presented to this director, never a later one.
        ex=state.get("exchange")
        if not response_decision or response_decision["kind"]!="response":
            raise DemoError("no_pending_response：当前没有待回应的交锋，请按最新待办继续。",422)
        if (not ex or ex["response"] is not None or ex["id"]!=response_decision["ref"]
                or ex["defender"]!=response_decision["actor_ref"]):
            raise DemoError("stale_decision：交锋或回应者已变化，已停止提交。",503)
        base.pop("response");base.pop("weapon_name")
        base.update(action_type=parsed.response,respond_to=response_decision["ref"])
        if parsed.response=="yield":
            base.pop("circumstances")
        if parsed.response=="fight_back":
            base["weapon_ref"]=names.resolve_item(state,catalogue,ex["defender"],parsed.weapon_name,"fight_back")
    elif name=="manage_equipment":
        base=parsed.action.model_dump()
        if "item_name" in base:
            base["item_ref"] = names.resolve_holder_item(state, catalogue, parsed.action)
            base.pop("item_name")
            base.pop("from_holder")
        elif "weapon_name" in base:
            base["weapon_ref"]=names.resolve_item(state,catalogue,base["actor_ref"],base.pop("weapon_name"),"equip_weapon")
    elif name=="first_aid":
        base["action_type"]="first_aid"
    elif name in ("declare_combat_maneuver","apply_combat_damage","manage_combat_schedule","set_combat_participation"):
        base['action_type']={"declare_combat_maneuver":"combat_maneuver", "apply_combat_damage":"combat_damage",
            "manage_combat_schedule":"combat_schedule", "set_combat_participation":"combat_participation"}[name]
    elif name=="complete_action":
        description=base.pop("description")
        if description is None:base["action_type"]="pass"
        else:base.update(action_type="narrative_action",description=description,uses_action=True)
    else:return None
    return Propose.model_validate({"action":base}).action
