"""Export provider schemas with the project interpreter. Check via python -m ... --check
using an interpreter with jsonschema installed. No model calls or database needed.
"""
import json,sys
from pathlib import Path
dest=Path(__file__).resolve().parents[1]/"results/local/CHG474/schemas.json"

def export():
    from demos.combat.src import contracts as c,setup,opening
    from pydantic import ValidationError
    tools={t['function']['name']:t['function']['parameters'] for t in (*c.TOOLS,*setup.TOOLS,opening.ASSESS)}
    models={**c.MODELS,"submit_combat_setup":setup.Setup,"read_combat_setup_materials":setup.Read,"assess_opening":opening.Assessment}
    tests=[]
    def case(name,valid,**args):
        try:models[name].model_validate(args)
        except ValidationError:accepted=False
        else:accepted=True
        assert accepted==valid,(name,args,valid)
        tests.append([name,args,valid])
    for field in ("situations", "situation_updates"):
        case("finish_combat_reply", False, reply="场景继续。", **{field: []})
    check_args=dict(actor_ref="0",statistic="跳跃",difficulty="regular",reason="翻越布景",
                    uses_action=True,success_description="越过布景。",failure_description="留在原地。")
    case("request_combat_check", True, **check_args)
    for field in ("success_situation", "failure_situation"):
        case("request_combat_check", False, **check_args, **{field:None})
    maneuver=dict(actor_ref="0",target_ref="1",goal="压低对方重心")
    case("declare_combat_maneuver",True,**maneuver,on_success=dict(description="对方失去平衡。"))
    case("declare_combat_maneuver",False,**maneuver,on_success=dict(description="对方失去平衡。",
        consequences=[dict(kind="situation",note=dict(text="对方站立不稳。",actor_refs=["1"]))]))
    for op in ("add","update","end"):
        for ref in (None,"initial_1"):
            for plan in (None,dict(kind="reminder",description="铃响。")):
                case("manage_combat_schedule",(op!="add")==bool(ref) and (op!="end")==bool(plan),
                    operation=op,schedule_ref=ref,reason="时间到了。",definition=plan)
    for verb in ("yield","dodge","fight_back"):
        for label in (None,"徒手"):
            case("respond_to_attack",(verb=="fight_back")==bool(label),response=verb,weapon_name=label)
    for val in ("", "  ", "行动。"):
        for refs in ([],["melee_dodge"]):
            case("finish_combat_reply",bool(val.strip())!=bool(refs),reply=val,rule_refs=refs)
    for dice in (None,"1d3"):
        for fixed in (None,0,1):
            case("apply_combat_damage",(fixed is None)!=(dice is None),
                amount=dict(dice=dice,fixed=fixed),target_ref="1",reason="摔倒。")
    for dec in ("normal","unnoticed","check"):
        for role in (None,"actor","target"):
            for stat in (None,"潜行","侦查","聆听","心理学"):
                ok=(role,stat)==(None,None) if dec!="check" else (role=="actor" and stat=="潜行" or role=="target" and stat in ("侦查","聆听","心理学"))
                case("assess_opening",ok,decision=dec,roller=role,statistic=stat,reason="确认此前情况。")
    for t in ({"kind":"acquire_item","actor_ref":"0","name":"红绸","reason":"吧台上"},
              {"kind":"take_item","actor_ref":"0","item_name":"账本","from_holder":"1"}):
        for v in (True,False):
            part=dict(t)
            if not v:del part["actor_ref"]
            case("declare_combat_maneuver",v,actor_ref="0",target_ref="1",goal="争夺物品",
                 on_success=dict(description="取得物品",consequences=[part]))
    assert set(tools)==set(models)
    for name in models:
        case(name,False,unexpected_field=True)
    dest.parent.mkdir(parents=True,exist_ok=True)
    dest.write_text(json.dumps([tools,tests],ensure_ascii=False),"utf8")

def check():
    from jsonschema import Draft202012Validator as Validator
    tools,tests=json.loads(dest.read_text("utf8"))
    for schema in tools.values():Validator.check_schema(schema)
    for name,args,valid in tests:
        validator=Validator(tools[name])
        assert validator.is_valid(args)==valid,(name,args,valid)
    print("checked schemas",len(tools),"combinations",len(tests))

if __name__=="__main__":
    check() if "--check" in sys.argv else export()
