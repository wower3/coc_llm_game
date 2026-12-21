"""One authoritative action plan, real dice and director-adjudicated consequences."""
from copy import deepcopy
import json
from pathlib import Path
import secrets
from src_test.domain.dice.adjudication import MeleeInput, PercentileRoll, resolve_melee
from src_test.domain.dice.trusted import parse_expression, roll_percentile
from .contracts import DemoError, ItemAction, VERSION
from .storage import fingerprint
from . import weapons, effects, names, opening as pre_round

BASE = Path(__file__).resolve().parents[1]
LEVELS = {"critical":"大成功", "extreme":"极难成功", "hard":"困难成功", "regular":"常规成功", "failure":"失败", "fumble":"大失败"}
STATUS = {"active":"未记录失能伤势", "unconscious":"昏迷", "dying":"濒死", "dead":"死亡"}
RULES = '按Chaosium官方wiki七版近战/伤势规则：按DEX行动；武器资料决定格斗专长，技能来自人物skills，不能把斧/剑回退为斗殴。确认卡与掷骰共用保存计划，不让模型指定目标值。攻击与闪避比成功等级，闪避平手避开；反击需更高等级，平手攻击者赢，双方失败不伤害。反击不耗主动行动，所有成功等级均只造成普通伤害。\n普通近战伤害为武器骰加适用DB。DB由STR+SIZ推导：2—64为-2，65—84为-1，85—124为0，125—164为1d4，165—204为1d6；更高档未实现则拒绝。主动极难/大成功的非穿刺武器取最大武器伤害及最大适用DB；穿刺武器另加一次武器伤害骰，DB只取最大一次。非正合计按0伤害处理，不能回血。穿刺是否适用由明确武器规则绑定，数据库penetration不是此标志。\n角色本轮已回应后，后续近战攻击者获围攻奖励骰；每轮重置。单击伤害达到最大HP一半为重伤并在仍清醒时CON检定；HP0无重伤昏迷、有重伤濒死；单击伤害达到最大HP立即死亡。濒死在下一轮末及以后轮末CON，急救成功稳定并恢复1HP。玩家技能、伤害骰、强制后续分别确认；固定数值不伪造骰点。战斗检定不可孤注一掷。环境修正按事实裁定，不按文采评分；抵消后至多2颗是当前执行范围，超出拒绝。武器直接攻击仍限已支持的普通近战；战技、环境及周期伤害使用对应入口。人物是否参战统一读can_participate，原因与恢复由导演判断。射击、投掷、完整追逐、法术及未接线特殊武器仍不能代算。\n一般技能/属性检定由导演判断必要性与适用数值，程序从人物现有skills或属性读取，当前数值范围1—100；常规需不高于全值，困难不高于一半取整，极难不高于五分之一取整，大成功达到本次要求。玩家先看确认卡，真实掷骰后按预告成败落实局面；战斗中不可孤注一掷。简单可行的行动不强加检定，已支持的战技须走对应对抗，射击等未支持流程不能借一般检定代算。每次具体检定重新明确适用修正，不沿用旧来源快照缓存。'

class Engine:
    def __init__(self, store, flow, randbelow=None, catalogue=None):
        self.store, self.flow = store, flow
        self.randbelow = randbelow or secrets.randbelow
        self.catalogue=catalogue or weapons._catalogue()

    def empty(self, mode, scenario, loadout):
        return dict(protocol=VERSION, mode=mode, scenario=scenario, loadout=loadout,
                    catalogue=self.catalogue.metadata(), history=[], rolls=[], results={}, events=[],
                    effects={}, exchange=None, resolution=None, steps=[], work=None,
                    medical_due={}, first_aid_used=[])

    def initial(self, mode, opening, scenario, loadout="club"):
        fixture="squad.json" if scenario=="squad" else "alley.json"
        s = json.loads((BASE / "fixtures" / fixture).read_text(encoding="utf-8"))
        s.update(self.empty(mode,scenario,loadout))
        if scenario == "team":
            s["title"] = "雨巷中的并肩作战"
            s["actors"]["2"] = {**deepcopy(s["actors"]["0"]), "name":"周衡", "dex":55}
            s["actors"]["2"]["skills"]["brawl"] = 55
            s["actors"]["3"] = {**deepcopy(s["actors"]["1"]), "name":"另一名拦路者", "dex":50}
            s["opening"] = "雨巷中，两名持棍者拦住你和同伴周衡。第一名已经向你举棍，尚未掷骰。你要怎样回应？"
        s["objects"] = {}
        s["weapons"] = {}
        for key, a in s["actors"].items():
            a.update(controller="player" if key == "0" else "director", revision=0)
            a['can_participate'] = a.get('can_participate', a['status']=='active')
            a["weapon_ref"] = f"weapon_{key}"
            starting = a.pop("starting_weapon")
            s["weapons"][f"weapon_{key}"] = weapons.make_item(weapons.LOADOUTS[loadout] if key == "0" else starting, key,catalogue=self.catalogue)
            s["weapons"][f"unarmed_{key}"] = weapons.make_item("unarmed", key,catalogue=self.catalogue)
        s["loadout"] = loadout
        own_weapon = weapons.describe(s["weapons"]["weapon_0"],self.catalogue)["name"]
        s["opening"] = "雨巷中，持棍者拦住你们，木棍已经挥来。你手中有" + own_weapon + "。尚未掷骰，你要怎样回应？"
        if opening == "attack":
            s["actors"]["0"]["dex"] = 70
            s["opening"] = "雨巷里，持棍者拦住去路。你先察觉到他们的动作，手中有" + own_weapon + "。轮到你选择行动。"
        if scenario=="squad":
            s["opening"]="你和周衡、沈宁在仓库外遭遇三名持棍的拦路者。你手中有"+own_weapon+"，周衡和沈宁各自握着短棍。巷边堆着货箱，仓库外散落着包装杂物。\n\n"+("轮到你选择行动，尚未掷骰。" if opening=="attack" else "第一名拦路者已向你挥棍，尚未掷骰，等待你选择如何回应。")
        s["flow"] = self.flow.initial(s["actors"])
        self._sync(s)
        if opening == "defend":
            self._declare(s, "1", "0", "weapon_1", [], "a_opening")
        s["history"].append({"role":"keeper", "text":s["opening"]})
        return s

    @staticmethod
    def decision(s):
        if s["steps"]:
            p = s["steps"][0]
            return {"kind":"confirmation", "controller":p["controller"], "ref":p["id"]}
        if s['resolution']:
            return {'kind':'resolution','controller':'director','ref':s['resolution']['id']}
        ex = s["exchange"]
        if ex and not ex["response"]:
            return {"kind":"response", "controller":s["actors"][ex["defender"]]["controller"], "ref":ex["id"], "actor_ref":ex["defender"]}
        if "gameover" in s["flow"]["ctx"]:
            return {"kind":"ended", "controller":"player", "ref":None}
        pre=s.get("prelude")
        if pre:
            if pre.get("retry"):
                return {"kind":"retry_opening","controller":"player","ref":"retry_"+pre["retry"]}
            kind="assessment" if pre["stage"]=="assess" else "opening_action"
            tool = ("assess_opening" if kind=="assessment" else
                    "declare_combat_maneuver" if pre["kind"]=="maneuver" else "declare_melee_attack")
            return {"kind":kind,"controller":"director","ref":kind+"_"+pre["actor"],
                    "actor_ref":pre["actor"],"tool":tool}
        if s['flow']['G'].get('waiting'):
            return {'kind':'waiting','controller':'player','ref':f"waiting_{s['flow']['_stateID']}"}
        who = s["flow"]["ctx"]["currentPlayer"]
        return {"kind":"action", "controller":s["actors"][who]["controller"], "actor_ref":who,
                # Synchronizing another participant changes _stateID, not this turn.
                "ref":f"choice_{s['flow']['G']['round']}_{s['flow']['ctx']['turn']}_{who}"}

    @staticmethod
    def actor(s, ref):
        if ref not in s["actors"]:
            raise DemoError("unknown_reference：行动者不存在。", 422)
        return s["actors"][ref]

    @staticmethod
    def weapon(s, who, ref):
        item = s["weapons"].get(ref)
        if not item or item["holder"] != who:
            raise DemoError("item_unavailable：所选武器不在该角色手中。", 422)
        return item

    def _weapon_binding(self, s, who, ref):
        return weapons.bind(self.actor(s, who), ref, self.weapon(s, who, ref),self.catalogue)

    def _dodge_binding(self, s, who):
        a = self.actor(s, who)
        return {**weapons.skill(a, "dodge"), "weapon_ref": None, "actor_revision": a["revision"]}

    def _verify_binding(self, s, who, binding):
        if not self.actor(s, who)['can_participate']:
            raise DemoError("stale_plan：参与者当前未参战，保留既有结果后核对计划。", 409)
        if binding.get('kind') == 'maneuver':
            current=self._maneuver_binding(s,who)
        else:
            current = self._weapon_binding(s, who, binding["weapon_ref"]) if binding["weapon_ref"] else self._dodge_binding(s, who)
        weapons.same_binding(binding, current)

    def weapon_directory(self,s):
        return {ref: weapons.describe(item,self.catalogue) for ref, item in s["weapons"].items()}

    def _active(self, s, ref):
        a, d = self.actor(s, ref), self.decision(s)
        if d["kind"] not in ("action","opening_action") or d.get("actor_ref") != ref or not a['can_participate']:
            raise DemoError("not_your_action：当前不是该角色的主动行动。", 422)
        return a

    def _circumstances(self, s, who, other, circumstances, check_kind):
        # The director supplies modifiers for this specific roll.
        values, seen = [], set()
        for raw in circumstances:
            c = raw.model_dump() if hasattr(raw, "model_dump") else dict(raw)
            key = (c["reason"], c["applies_to"])
            if key in seen:
                continue
            seen.add(key)
            c.update(acting_ref=who,
                condition_ref="condition_"+fingerprint([who, other, check_kind, key])[:16])
            values.append(c)
        return values

    def _statistic(self, s, who, key):
        actor = self.actor(s, who)
        labels = {"str":"力量", "dex":"敏捷", "con":"体质", "siz":"体型", "int":"智力",
                  "pow":"意志", "edu":"教育", "app":"外貌", "luck":"幸运"}
        value = actor.get(key) if key in labels else actor.get("skills", {}).get(key)
        if type(value) is not int or not 1 <= value <= 100:
            raise DemoError("unsupported_statistic：人物缺少该项实际数值（当前支持1—100），不能猜测或换技能。", 422)
        label = labels.get(key) or actor.get("skill_labels", {}).get(key) or weapons.LABELS.get(key, key)
        return {"statistic":key,"target":value,"skill_label":label}

    def _declare(self, s, a, d, weapon, circumstances, ref):
        attacker = self._active(s, a)
        defender = self.actor(s, d)
        binding = self._weapon_binding(s, a, weapon)
        if attacker["side"] == defender["side"] or not defender['can_participate']:
            raise DemoError("target_unavailable：目标不是可交锋的对方角色。", 422)
        cs = self._circumstances(s, a, d, circumstances, "attack_"+weapon)
        ex = {"id":ref,"kind":"melee","attacker":a,"defender":d,"attack_weapon":weapon,"attack_binding":binding,
                         "response":None,"defense_weapon":None,"circumstances":cs}
        if s.get("prelude"):
            return pre_round.stage_attempt(self,s,ex)
        s["flow"] = self.flow.move(s["flow"], a, "declare", d)
        s["exchange"]=ex
        self.event(s, ref+"_declaration", f"{attacker['name']}向{defender['name']}声明近战攻击，等待回应，尚未掷骰。")

    def _maneuver_binding(self,s,who):
        actor=self.actor(s,who)
        return {**weapons.skill(actor,'brawl'),'weapon_ref':None,'kind':'maneuver',
                'build':weapons.build(actor),'actor_revision':actor['revision']}

    def _validate_consequences(self,s,plan):
        bindings={}
        new_names=set()
        for index,part in enumerate(plan.consequences):
            if part.kind=='damage':
                self.actor(s,part.target_ref)
                if part.source_actor_ref is not None:self.actor(s,part.source_actor_ref)
                effects.damage_expression(part.amount)
            elif part.kind=='effect':effects.validate(s,part.definition)
            elif part.kind=='participation':self.actor(s,part.actor_ref)
            elif part.kind=='acquire_item':
                self.actor(s,part.actor_ref)
                self._acquisition_type(part)
                label=names.normalized(part.name)
                if label in new_names or any(
                    not obj.get("removed") and names.normalized(names.item_name(obj,self.catalogue))==label
                    for obj in (*s["objects"].values(),*s["weapons"].values())):
                    raise DemoError('duplicate_acquisition：已有同名物件请用 take_item。确为另一件时请用可辨认的不同名称。',422)
                new_names.add(label)
            elif part.kind in ('take_item','drop_weapon'):
                self.actor(s,part.actor_ref)
                if part.kind=='take_item':
                    ref=names.resolve_holder_item(s,self.catalogue,part)
                    if part.actor_ref==part.from_holder:
                        raise DemoError('already_owned：接收人已经持有该物品。',422)
                else:
                    ref=names.resolve_item(s,self.catalogue,part.actor_ref,part.weapon_name,'drop_weapon')
                if s['weapons'].get(ref,{}).get('profile_ref')=='unarmed':
                    raise DemoError('item_unavailable：徒手不能取放。',422)
                if ref in bindings.values():
                    raise DemoError('duplicate_item：同一物品在成功计划中只能变更一次归属。',422)
                bindings[index]=ref
        return bindings

    def _declare_maneuver(self,s,action,ref):
        attacker=self._active(s,action.actor_ref)
        defender=self.actor(s,action.target_ref)
        if attacker['side']==defender['side'] or not defender['can_participate']:
            raise DemoError('target_unavailable：战技目标不是当前可对抗角色。',422)
        binding=self._maneuver_binding(s,action.actor_ref)
        difference=max(0,weapons.build(defender)-binding['build'])
        if difference>=3:
            raise DemoError('maneuver_ineffective：目标体格高出三档或更多，无法完成该战技。',422)
        self._validate_consequences(s,action.on_success)
        cs=self._circumstances(s,action.actor_ref,action.target_ref,action.circumstances,'maneuver')
        ex = {'id':ref,'kind':'maneuver','attacker':action.actor_ref,'defender':action.target_ref,
            'attack_weapon':None,'attack_binding':binding,'response':None,'defense_weapon':None,
            'circumstances':cs,'build_penalty':difference,'goal':action.goal,
            'on_success':action.on_success.model_dump(mode='json')}
        if s.get("prelude"):
            return pre_round.stage_attempt(self,s,ex)
        s['flow']=self.flow.move(s['flow'],action.actor_ref,'declare',action.target_ref)
        s["exchange"]=ex
        self.event(s,ref+'_declaration',f"{attacker['name']}试图{action.goal}，等待{defender['name']}回应，尚未掷骰。")

    def _damage_step(self,s,ref,target,amount,reason,source=None):
        self.actor(s,target)
        if source is not None:self.actor(s,source)
        expression,fixed=effects.damage_expression(amount)
        return {'id':ref,'kind':'damage','actor_ref':source,'target_ref':target,'expression':expression,
            'fixed':fixed,'impale':False,'reason':reason,
            'controller':'player' if not fixed and (source=='0' or source is None and target=='0') else 'director'}

    def _review(self,s,ref,advance_actor=None,exchange=False):
        if s['resolution'] is None:
            s['resolution']={'id':'review_'+ref,'advance_actor':advance_actor,'exchange':exchange}

    def _flow_owner(self,s):
        return next(iter(s['flow']['ctx'].get('activePlayers') or {}),s['flow']['ctx']['currentPlayer'])

    def _sync(self,s,defer=False,end=False):
        if 'gameover' in s['flow']['ctx']:
            if end:raise DemoError('already_ended：当前冲突已经结束。',409)
            return
        before=s['flow']['G']['round']
        disabled=[who for who,a in s['actors'].items() if not a['can_participate']]
        s['flow']=self.flow.move(s['flow'],self._flow_owner(s),'synchronize',
            {'disabled':disabled,'defer':defer,'end':end})
        if not end:self._round_end(s,before)

    def finalize_resolution(self,s,advance=True):
        if s['steps']:
            raise DemoError('pending_confirmation：先处理本次伤害或强制后续。',422)
        resolution=s['resolution']
        if resolution is None:return
        s['resolution']=None
        if s.get("prelude") and s["prelude"]["stage"]=="outcome":
            s["exchange"]=None
            pre_round.finish(self,s)
            return
        if resolution['exchange']:
            before=s['flow']['G']['round']
            disabled=[k for k,a in s['actors'].items() if not a['can_participate']]
            s['flow']=self.flow.move(s['flow'],s['exchange']['attacker'],'settle',
                {'disabled':disabled,'advance':advance})
            s['exchange']=None
            if advance:self._round_end(s,before)
        elif resolution['advance_actor'] is not None and advance and 'gameover' not in s['flow']['ctx']:
            self._advance(s,resolution['advance_actor'])
        else:self._sync(s,defer=not advance)

    def end_combat(self,s):
        if s.get("prelude") and s["prelude"]["stage"]!="outcome":
            raise DemoError("先处理当前开场待办。",422)
        if s['steps'] or s['exchange'] and not s['resolution']:
            raise DemoError('pending_work：本次交锋或强制后续尚未处理完。',422)
        self.finalize_resolution(s,advance=False)
        self._sync(s,end=True)
        effects.close_reminders(s)

    def _participation(self,s,who,value,reason,ref):
        actor=self.actor(s,who)
        actor['can_participate']=value
        self.event(s,ref,f"{actor['name']}{'参与' if value else '暂不参与'}本场战斗。{reason}")

    def _consequences(self,s,plan,source,ref):
        from .contracts import SuccessPlan
        value=SuccessPlan.model_validate(plan)
        bindings=self._validate_consequences(s,value)
        self.event(s,ref+'_outcome',value.description)
        for index,part in enumerate(value.consequences):
            slot=ref+'_consequence_'+str(index)
            s['steps'].append({'id':slot,'kind':'consequence','controller':'director',
                'consequence':part.model_dump(mode='json'),'source_actor_ref':source,
                **({'item_ref':bindings[index]} if index in bindings else {})})

    @staticmethod
    def event(s, ref, text, rolls=None):
        s["results"][ref] = {"id":ref,"text":text,"rolls":rolls or []}
        s["events"].append(ref)
        s["rolls"].extend(rolls or [])

    def _equipment_actor(self, s, ref):
        # Apply the current actor's check outcome before the resolution advances.
        if s["resolution"] and ref == s["flow"]["ctx"]["currentPlayer"]:
            return self.actor(s, ref)
        return self._active(s, ref)

    def _acquisition_type(self,action):
        profile_ref=self.catalogue.resolve_type(action.weapon_type) if action.weapon_type else None
        if profile_ref=='unarmed':
            raise DemoError('item_unavailable：徒手不是可取得的物件。',422)
        return profile_ref

    def _acquire(self,s,action,op):
        a=self.actor(s,action.actor_ref)
        profile_ref=self._acquisition_type(action)
        ref='acquired_'+op
        if ref in s['weapons'] or ref in s['objects']:
            raise DemoError('duplicate_acquisition：本次取得已经记录，请使用已有引用。',422)
        item=(weapons.make_item(profile_ref,action.actor_ref,catalogue=self.catalogue)
              if profile_ref else {'holder':action.actor_ref,'revision':0})
        item.update(name=action.name,origin='acquired')
        s['weapons' if profile_ref else 'objects'][ref]=item
        if profile_ref:a['weapon_ref']=ref
        a['revision']+=1
        self.event(s,'r_'+op,f"{a['name']}取得{action.name}。{action.reason}")
        if profile_ref and 'setup' in s:
            choices=s['setup']['equipment_types']
            label=weapons.profile(profile_ref,self.catalogue)['name']
            if label not in choices:
                choices.append(label)
        return ref

    def _take_or_drop(self, s, action, op):
        """Move one existing instance without advancing the turn."""
        actor = self.actor(s, action.actor_ref)
        ref = action.item_ref
        item = s["objects"].get(ref) or s["weapons"].get(ref)
        if not item or item.get("removed"):
            raise DemoError("unknown_reference：请选择已登记的物品。", 422)
        if item.get("profile_ref") == "unarmed":
            raise DemoError("item_unavailable：徒手不是可取放的装备。", 422)
        old = item.get("holder")
        new = action.actor_ref if action.action_type == "take_item" else None
        if old == new:
            if new is None:
                return {"status":"unchanged", "item_ref":ref, "note":"该物品已无人持有，未消耗行动。"}
            return {"status":"already_owned", "item_ref":ref, "equipped":actor["weapon_ref"] == ref,
                    "note":"该人物已持有此物，未消耗行动。换用已持有装备请用 equip_weapon。"}
        source = self.actor(s, old) if old is not None else None
        label = names.item_name(item, self.catalogue)
        if source is not None:
            if source["weapon_ref"] == ref:
                source["weapon_ref"] = "unarmed_" + old
            source["revision"] += 1
        if new is not None:
            actor["revision"] += 1
            if old is None and ref in s["weapons"]:
                actor["weapon_ref"] = ref
        item.update(holder=new, revision=item.get("revision", 0) + 1)
        item.pop("description", None)
        if new is None:
            event = f"{label}从{source['name']}处落地。"
        elif old is None:
            event = f"{actor['name']}取起{label}。"
        else:
            event = f"{label}的持有人由{source['name']}变为{actor['name']}。"
        self.event(s, "r_" + op, event + action.reason)

    def propose(self, sid, s, action, op):
        if "gameover" in s["flow"]["ctx"]:
            raise DemoError("combat_ended：本次冲突已结束。")
        result_start=len(s["events"])
        kind = action.action_type
        if kind == "establish_detail":
            ref = "detail_"+op[-24:]
            s["objects"][ref] = {"name":action.name,"description":action.description,
                "holder":None,"revision":0,"origin":"director_detail"}
            return {"status":"resolved","object_ref":ref,"note":"仅登记普通细节，没有拾取/移动/装备效果。"}
        if s["steps"]:
            raise DemoError("pending_player_choice：当前检定须先处理。", 422)
        consequence_action = kind in ('combat_participation','combat_schedule','combat_damage',
                                      'take_item','drop_item','acquire_item','equip_weapon')
        if consequence_action and s['exchange'] and not s['resolution']:
            raise DemoError('pending_exchange：先完成当前交锋及强制后续，再落实额外后果。',422)
        if s['resolution'] and not consequence_action:
            raise DemoError('pending_resolution：先完成本次后果判断并提交当前待办，再安排下一行动。',422)
        if s.get("prelude") and not s["resolution"] and kind not in ("melee_attack","combat_maneuver"):
            raise DemoError("请先处理开场判定。",422)
        if kind == 'combat_participation':
            self._participation(s,action.actor_ref,action.can_participate,action.reason,'r_'+op)
            self._sync(s,defer=bool(s['resolution']))
        elif kind == 'combat_schedule':
            ref=action.schedule_ref or 'schedule_'+op
            effects.manage(s,action.operation,ref,action.definition,action.reason,'r_'+op)
            self.event(s,'r_'+op,{'add':'登记','update':'更新','end':'结束'}[action.operation]+'定时事项。')
        elif kind == 'combat_damage':
            plan=self._damage_step(s,'special_'+op,action.target_ref,action.amount,action.reason,action.source_actor_ref)
            self._review(s,plan['id'])
            s['steps'].append(plan)
        elif kind == "narrative_action":
            d = self.decision(s)
            if not (d["kind"] in ("action","response") and d.get("actor_ref") == action.actor_ref
                    and self.actor(s,action.actor_ref)['can_participate']):
                raise DemoError("not_your_action：当前不能替该角色执行新行动。",422)
            if d["kind"] == "response" and action.uses_action:
                raise DemoError("pending_response：须先按既有攻击选择回应，不能用主动行动跳过。",422)
            self.event(s,"r_"+op,action.description)
            if action.uses_action:
                self._advance(s,action.actor_ref)
        elif kind == "general_check":
            self._active(s, action.actor_ref)
            binding = self._statistic(s,action.actor_ref,action.statistic)
            net = sum(m.modifier.count*(1 if m.modifier.kind == "bonus_die" else -1) for m in action.modifiers)
            if abs(net)>2:
                raise DemoError("unsupported_rule：抵消后至多两颗奖罚骰，尚未掷骰。",422)
            divisor = {"regular":1,"hard":2,"extreme":5}[action.difficulty]
            s["steps"].append({"id":"general_"+op,"kind":"general_check","actor_ref":action.actor_ref,
                "controller":self.actor(s,action.actor_ref)["controller"],"binding":binding,
                **action.model_dump(exclude={"action_type"}),"target":binding["target"],
                "required_target":binding["target"]//divisor,"net":net})
        elif kind == "melee_attack":
            self._declare(s, action.actor_ref, action.target_ref, action.weapon_ref, action.circumstances, "a_"+op)
        elif kind == 'combat_maneuver':
            self._declare_maneuver(s,action,'a_'+op)
        elif kind=="yield":
            ex=s["exchange"]
            if not ex or ex["id"]!=action.respond_to or ex["response"]:
                raise DemoError("unknown_reference：回应需关联当前交锋。",422)
            self._accept_unopposed(s,ex,op)
        elif kind in ("dodge","fight_back"):
            ex = s["exchange"]
            if not ex or ex["id"] != action.respond_to or ex["response"]:
                raise DemoError("unknown_reference：回应需关联当前攻击。", 422)
            if not self.actor(s,ex['defender'])['can_participate']:
                raise DemoError('target_unavailable：该人物当前不参与交锋。',422)
            if kind == "fight_back":
                binding = self._weapon_binding(s, ex["defender"], action.weapon_ref)
                ex["defense_weapon"] = action.weapon_ref
            else:
                binding = self._dodge_binding(s, ex["defender"])
            ex["defense_binding"] = binding
            check_kind=kind if kind=="dodge" else kind+"_"+action.weapon_ref
            ex["circumstances"] += self._circumstances(s, ex["defender"], ex["attacker"], action.circumstances, check_kind)
            ex["response"] = kind
            s["flow"] = self.flow.move(s["flow"], ex["defender"], "respond", kind)
            self._checks_plan(s, op)
        elif kind == "pass":
            self._active(s, action.actor_ref)
            self.event(s, "r_"+op, f"{s['actors'][action.actor_ref]['name']}暂不主动行动。")
            self._advance(s, action.actor_ref)
        elif kind == "acquire_item":
            self._equipment_actor(s,action.actor_ref)
            ref=self._acquire(s,action,op)
        elif kind in ("take_item","drop_item"):
            unchanged = self._take_or_drop(s, action, op)
            if unchanged:
                return unchanged
            ref = action.item_ref
        elif kind == "equip_weapon":
            a=self._equipment_actor(s,action.actor_ref)
            self.weapon(s,action.actor_ref,action.weapon_ref)
            if a["weapon_ref"]==action.weapon_ref:
                raise DemoError("already_equipped：当前已在使用这件武器。",422)
            a["weapon_ref"]=action.weapon_ref
            a["revision"]+=1
            name=weapons.describe(s["weapons"][action.weapon_ref],self.catalogue)["name"]
            self.event(s,"r_"+op,f"{a['name']}改为持用{name}。")
        elif kind == "first_aid":
            a, t = self.actor(s,action.actor_ref), self.actor(s,action.target_ref)
            if not a['can_participate'] or t["status"] == "dead" or t["hp"] == t["max_hp"]:
                raise DemoError("target_unavailable：当前无法实施这次急救。", 422)
            self._active(s, action.actor_ref)
            marker = action.actor_ref+"_"+action.target_ref+"_"+t.get("last_wound_ref","initial")
            if marker in s["first_aid_used"]:
                raise DemoError("already_processed：当前伤情已尝试过这次急救。", 422)
            s["steps"].append({"id":"aid_"+op,"kind":"first_aid","actor_ref":action.actor_ref,
                "target_ref":action.target_ref,"controller":a["controller"],"target":weapons.skill(a,"first_aid")["target"],"marker":marker})
        self.drive(sid, s)
        return {"status":"awaiting_roll_confirmation" if s["steps"] else 'review_consequences' if s['resolution'] else "needs_response" if s["exchange"] else "resolved",
            **({'item_ref':ref} if kind in ('acquire_item','take_item','drop_item') else {}),
            **({'schedule_ref':ref} if kind=='combat_schedule' else {}),
            "decision":self.decision(s),"exchange_ref":s["exchange"]["id"] if s["exchange"] else None,"result_refs":s["events"][result_start:]}

    def _accept_unopposed(self,s,ex,op):
        """Yield only the current defense. The attacker's opportunity is settled once."""
        a,d=ex["attacker"],ex["defender"]
        defender=self.actor(s,d)
        if not defender["can_participate"]:
            raise DemoError("target_unavailable：该人物当前不参与交锋。",422)
        self._verify_binding(s,a,ex["attack_binding"])
        s["flow"]=self.flow.move(s["flow"],d,"respond","yield")
        ex["response"]="yield"
        self.event(s,"yield_"+op,defender["name"]+"明确不阻拦本次行动。")
        if ex["kind"]=="maneuver" and not any(
            part["kind"]=="damage" or (part["kind"]=="effect" and part["definition"]["kind"]=="ongoing_damage")
            for part in ex["on_success"]["consequences"]):
            self._consequences(s,ex["on_success"],a,"yield_"+op)
            self._settle(s)
        else:
            self._checks_plan(s,op)

    def _checks_plan(self, s, operation_ref):
        ex = s["exchange"]
        a,d = ex["attacker"],ex["defender"]
        mods,reasons = {a:0,d:0},{a:[],d:[]}
        if ex.get('build_penalty'):
            mods[a]-=ex['build_penalty']
            reasons[a].append(f"战技目标体格高出{ex['build_penalty']}档，施加相应惩罚骰")
        if ex.get("unopposed"):
            if ex["benefit"]=="bonus":
                mods[a]+=1
                reasons[a].append("未被察觉的开场行动，奖励骰1颗")
            else:
                reasons[a].append("开场裁定，除大失败外成功")
        elif s["actors"][d]["defenses"]:
            mods[a] += 1
            reasons[a].append("目标本轮已经回应过近战攻击，围攻奖励骰1颗")
        seen = set()
        for c in ex["circumstances"]:
            origin = c["acting_ref"]
            other = d if origin == a else a
            who = origin if c["applies_to"] == "acting_character_check" else other
            key = (c["condition_ref"],who)
            if key in seen:
                continue
            seen.add(key)
            mods[who] += c["modifier"]["count"]*(1 if c["modifier"]["kind"] == "bonus_die" else -1)
            reasons[who].append(c["reason"])
        if ex["response"]=="yield":
            mods.pop(d)
            reasons.pop(d)
        if any(abs(v)>2 for v in mods.values()):
            raise DemoError("unsupported_rule：执行器只支持抵消后至多两颗修正骰，尚未掷骰。",422)
        if ex.get("unopposed") or ex["response"]=="yield":
            kind="opening_check" if ex.get("unopposed") else "exchange_check"
            s["steps"].append({"id":"check_"+operation_ref,"kind":kind,"exchange_ref":ex["id"],
                "controller":s["actors"][a]["controller"],"modifiers":mods,"reasons":reasons,
                "checks":{a:deepcopy(ex["attack_binding"])}})
            return
        s["steps"].append({"id":"check_"+operation_ref,"kind":"exchange_check","exchange_ref":ex["id"],
            "controller":"player" if "0" in (a,d) else "director","modifiers":mods,"reasons":reasons,
            "checks":{a:deepcopy(ex["attack_binding"]),d:deepcopy(ex["defense_binding"])}})

    def confirmation(self,s,*,sid=None):
        if not s["steps"] or s["steps"][0]["controller"] != "player":
            return None
        p = s["steps"][0]
        card = {"ref":p["id"],"kind":p["kind"],"modifiable":p["kind"] in ("exchange_check","general_check","opening_check")}
        if sid is not None and self.store.has_evidence(sid,p["id"]):
            card.update(modifiable=False,roll_saved=True)
        if p["kind"] in ("exchange_check","opening_check"):
            own = p["checks"]["0"]
            card.update(label=own["skill_label"]+"检定",target=own["target"],skill_key=own["skill_key"],weapon_ref=own["weapon_ref"],
                bonus=max(0,p["modifiers"]["0"]),penalty=max(0,-p["modifiers"]["0"]),reasons=p["reasons"]["0"])
            if s['exchange'].get('kind')=='maneuver':
                card["goal"]=s["exchange"]["goal"]
        elif p["kind"] == "general_check":
            card.update(label=p["binding"]["skill_label"]+"检定",target=p["required_target"],base_target=p["target"],
                difficulty=p["difficulty"],statistic=p["statistic"],bonus=max(0,p["net"]),penalty=max(0,-p["net"]),
                reasons=[p["reason"],*(m["reason"] for m in p["modifiers"])],
                uses_action=p["uses_action"])
        elif p["kind"] == "damage":
            card.update(label="穿刺伤害掷骰" if p.get("impale") else "本次伤害掷骰",expression=p["expression"],
                reasons=[p.get('reason','此前命中已保存，此处只掷伤害。')])
        else:
            card.update(label={"constitution":"重伤体质检定","dying":"濒死体质检定","first_aid":"急救检定"}[p["kind"]],
                target=p["target"],bonus=0,penalty=0,reasons=[p.get("reason","对当前伤情实施急救。")])
        return card

    def confirm(self,sid,s,ref):
        if not s["steps"] or s["steps"][0]["id"] != ref or s["steps"][0]["controller"] != "player":
            raise DemoError("stale_confirmation：该确认已失效或不属于当前步骤。")
        self._execute(sid,s)
        self.drive(sid,s)

    def modify(self,sid,s):
        card = self.confirmation(s,sid=sid)
        if not card or not card["modifiable"]:
            raise DemoError("already_resolved：已发生结果保留，该步骤不能撤销。")
        if s.get("prelude"):
            step=s["steps"].pop(0)
            if step.get("opening_roller")=="target":
                s["prelude"].update(retry=step["id"],retry_plan=step)
                return "retry"
            s["exchange"]=None
            pre_round.finish(self,s)
            return "withdraw"
        if card["kind"] == "general_check":
            s["steps"] = []
            return
        ex = s["exchange"]
        active = next(iter(s["flow"]["ctx"]["activePlayers"]))
        preserve = ex["attacker"] != "0"
        s["flow"] = self.flow.move(s["flow"],active,"revise",preserve)
        s["steps"] = []
        if preserve:
            ex.update(response=None,defense_weapon=None,circumstances=[c for c in ex["circumstances"] if c["acting_ref"] != "0"])
            ex.pop("defense_binding",None)
        else:
            s["exchange"] = None

    def _percentile(self,target,net=0):
        r = roll_percentile(self.randbelow,target,bonus=max(0,net),penalty=max(0,-net))
        return {"value":r.value,"target":target,"level":r.level,"bonus":max(0,net),"penalty":max(0,-net),
                "units":r.units,"tens":list(r.tens),"candidates":list(r.candidates)}

    def drive(self,sid,s):
        while s['steps']:
            p=s['steps'][0]
            if p['kind'] in ('constitution','dying'):
                actor=self.actor(s,p['actor_ref'])
                obsolete=(p['kind']=='dying' and actor['status']!='dying') or (
                    p['kind']=='constitution' and (actor['status']!='active' or actor['hp']==0))
                if obsolete:
                    s['steps'].pop(0)
                    self.event(s,p['id'],'伤情已发生实际变化，此项体质检定已不适用，未掷骰。')
                    continue
            if p['controller']!='director':break
            self._execute(sid,s)

    @staticmethod
    def _exchange_verdict(ex, outcome):
        """Describe the resolved contest. Consequences and damage have their own events."""
        maneuver=ex["kind"]=="maneuver"
        success="战技成功" if maneuver else "攻击命中"
        miss="战技未生效" if maneuver else "攻击未命中"
        if outcome.damage_by=="attacker":
            return success+("，反击未生效。" if ex["response"]=="fight_back" else "，闪避未能阻止。")
        if outcome.damage_by=="defender":
            return miss+"，反击命中。"
        if outcome.defender_level not in ("failure","fumble"):
            return miss+"，闪避成功。"
        return "双方均未成功。"+miss+("，反击未生效。" if ex["response"]=="fight_back" else "。")

    def _execute(self,sid,s):
        p = s["steps"][0]
        kind,ref = p["kind"],p["id"]
        if kind=="opening_check":
            pre_round.execute_attempt(self,sid,s,p)
        elif kind == 'consequence':
            s['steps'].pop(0)
            part=p['consequence']
            if part['kind']=='damage':
                s['steps'].insert(0,self._damage_step(s,ref,part['target_ref'],part['amount'],
                    part['reason'],part.get('source_actor_ref')))
            elif part['kind']=='effect':
                effects.manage(s,'add','effect_'+ref,part['definition'],part['reason'],ref)
                self.event(s,ref,'战技成功后登记定时事项。')
            elif part['kind']=='participation':
                self._participation(s,part['actor_ref'],part['can_participate'],part['reason'],ref)
            elif part['kind']=='acquire_item':
                from .contracts import AcquireItemConsequence
                self._acquire(s,AcquireItemConsequence.model_validate(part),ref)
            elif part['kind']=='take_item':
                item_ref=p['item_ref']
                item=s['objects'].get(item_ref) or s['weapons'].get(item_ref)
                if not item or item.get('holder')!=part['from_holder']:
                    raise DemoError('stale_item：战技计划中的物品归属已改变。',409)
                action=ItemAction(action_type='take_item',actor_ref=part['actor_ref'],
                                  item_ref=item_ref,reason='战技成功。')
                self._take_or_drop(s,action,ref)
            elif part['kind']=='drop_weapon':
                who=part['actor_ref']
                item_ref=p['item_ref']
                item=s['weapons'][item_ref]
                if item['holder']!=who:
                    raise DemoError('stale_disarm：成功计划中的武器持有记录已改变。',409)
                item.update(holder=None,revision=item['revision']+1)
                item.pop('description',None)
                actor=s['actors'][who]
                if actor['weapon_ref']==item_ref:actor['weapon_ref']='unarmed_'+who
                actor['revision']+=1
                self.event(s,ref,f"{actor['name']}被缴下{part['weapon_name']}。"+part['reason'])
        elif kind == "general_check":
            if not self.actor(s,p["actor_ref"])['can_participate'] or self._statistic(s,p["actor_ref"],p["statistic"]) != p["binding"]:
                raise DemoError("stale_plan：人物数值或状态已改变，不能执行旧检定。",409)
            roll = self.store.once(sid,ref,p,lambda:self._percentile(p["target"],p["net"]))
            passed = roll["value"] <= p["required_target"] or roll["level"] == "critical"
            s["steps"].pop(0)
            description = p["success_description"] if passed else p["failure_description"]
            shown = {**roll,"actor_ref":p["actor_ref"],"name":self.actor(s,p["actor_ref"])["name"],
                "label":p["binding"]["skill_label"],"difficulty":p["difficulty"],"passed":passed}
            self.event(s,ref,f"{shown['name']}{shown['label']}掷出{roll['value']}，{LEVELS[roll['level']]}；"
                +("达到" if passed else "未达到")+"本次要求。"+description,[shown])
            if "opening_roller" in p:
                noticed=passed if p["opening_roller"]=="target" else not passed
                pre_round.verdict(self,s,noticed,ref+"_result")
                return
            self._review(s,ref,advance_actor=p['actor_ref'] if p['uses_action'] else None)
        elif kind=="exchange_check" and s["exchange"]["response"]=="yield":
            ex=s["exchange"]
            a,d=ex["attacker"],ex["defender"]
            binding=p["checks"][a]
            self._verify_binding(s,a,binding)
            roll=self.store.once(sid,ref,p,lambda:self._percentile(binding["target"],p["modifiers"][a]))
            won=roll["level"] not in ("failure","fumble")
            s["steps"].pop(0)
            label="战技" if ex["kind"]=="maneuver" else "攻击"
            actor=s["actors"][a]["name"]
            self.event(s,ref,f"{actor}{label}掷出{roll['value']}，对方未抵抗，"+("成功。" if won else "失败。"),
                [{**roll,"actor_ref":a,"name":actor,"label":label,"passed":won,
                  "skill_key":binding["skill_key"],"skill_label":binding["skill_label"],"weapon_ref":binding["weapon_ref"]}])
            if won and ex["kind"]=="maneuver":
                self._consequences(s,ex["on_success"],a,ref)
            elif won:
                plan=weapons.damage_plan(binding,roll["level"] in ("extreme","critical"))
                s["steps"].append(dict(id="damage_"+ref,kind="damage",actor_ref=a,target_ref=d,
                    **plan,binding=deepcopy(binding),controller="player" if a=="0" and not plan["fixed"] else "director"))
            self._settle(s)
        elif kind == "exchange_check":
            ex = s["exchange"]
            a,d = ex["attacker"],ex["defender"]
            for who in (a,d):
                self._verify_binding(s,who,p["checks"][who])
            targets = {who:p["checks"][who]["target"] for who in (a,d)}
            rolls = self.store.once(sid,ref,[p,targets],lambda:{k:self._percentile(targets[k],p["modifiers"][k]) for k in (a,d)})
            outcome = resolve_melee(MeleeInput(attacker=PercentileRoll(value=rolls[a]["value"],target=targets[a]),
                defender=PercentileRoll(value=rolls[d]["value"],target=targets[d]),response=ex["response"]))
            s["steps"].pop(0)
            s["actors"][d]["defenses"] += 1
            shown = [{**rolls[k],"actor_ref":k,"name":s["actors"][k]["name"],"skill_key":p["checks"][k]["skill_key"],
                "skill_label":p["checks"][k]["skill_label"],"weapon_ref":p["checks"][k]["weapon_ref"],
                "label":('战技' if ex.get('kind')=='maneuver' else '攻击') if k==a else "闪避" if ex["response"]=="dodge" else "反击"} for k in (a,d)]
            rolled="；".join(f"{r['name']}{r['label']}掷出{r['value']}，{LEVELS[r['level']]}" for r in shown)
            self.event(s,ref,rolled+"。程序裁定："+self._exchange_verdict(ex,outcome),shown)
            s["results"][ref]["exchange_reason"]=outcome.reason
            if ex.get('kind')=='maneuver' and outcome.damage_by=='attacker':
                self._consequences(s,ex['on_success'],a,ref)
            elif outcome.damage_by == "none":
                pass
            else:
                source,target = (a,d) if outcome.damage_by=="attacker" else (d,a)
                binding = ex["attack_binding"] if source==a else ex["defense_binding"]
                damage = weapons.damage_plan(binding,source==a and rolls[a]["level"] in ("extreme","critical"))
                s["steps"].append({"id":"damage_"+ref,"kind":"damage","actor_ref":source,"target_ref":target,
                    **damage,"binding":deepcopy(binding),"controller":"player" if source=="0" and not damage["fixed"] else "director"})
            self._settle(s)
        elif kind == "damage":
            if "binding" in p:
                self._verify_binding(s,p["actor_ref"],p["binding"])
            expression = parse_expression(p["expression"])
            def draw():
                if p["fixed"]:
                    return {"value":max(0,expression.maximum),"raw_value":expression.maximum,"groups":[],"fixed":True}
                value,groups = expression.roll(self.randbelow)
                return {"value":max(0,value),"raw_value":value,"groups":[g.model_dump(mode="json") for g in groups],"fixed":False}
            result = self.store.once(sid,ref,p,draw)
            s["steps"].pop(0)
            self._apply_damage(s,p,result)
            self._settle(s,ref)
        else:
            a = s['actors'][p['actor_ref']]
            if ((kind=='dying' and a['status']!='dying')
                    or (kind=='constitution' and (a['status']!='active' or a['hp']==0))):
                s['steps'].pop(0)
                self.event(s,ref,'伤情已发生实际变化，此项体质检定已不适用，未掷骰。')
                return
            roll = self.store.once(sid,ref,p,lambda:self._percentile(p["target"]))
            s["steps"].pop(0)
            passed = roll["level"] not in ("failure","fumble")
            if kind == "constitution" and not passed:
                a["status"] = "unconscious"
            elif kind == "dying":
                if not passed:
                    a["status"] = "dead"
                    s["medical_due"].pop(p["actor_ref"],None)
                else:
                    s["medical_due"][p["actor_ref"]] = p.get('boundary',s["flow"]["G"]["round"])+1
            elif kind == "first_aid":
                s["first_aid_used"].append(p["marker"])
                t = s["actors"][p["target_ref"]]
                if passed:
                    t["hp"] = min(t["max_hp"],t["hp"]+1)
                    if t["status"] in ("dying","unconscious"):
                        t["status"] = "active"
                    s["medical_due"].pop(p["target_ref"],None)
                self._review(s,ref,advance_actor=p['actor_ref'])
            if kind=="first_aid":
                effect=f"{t['name']}恢复1点生命值。" if passed else "本次急救未恢复生命值。"
            elif kind=="dying":
                effect="仍处于濒死状态。" if passed else "已经死亡。"
            else:
                effect="保持清醒。" if passed else "陷入昏迷。"
            self.event(s,ref,f"{a['name']}{'急救' if kind=='first_aid' else '体质'}掷出{roll['value']}，{LEVELS[roll['level']]}。"+effect,
                [{**roll,"actor_ref":p["actor_ref"],"name":a["name"],"label":"急救" if kind=="first_aid" else "体质"}])
            self._settle(s,ref)

    def _apply_damage(self,s,plan,result):
        ref=plan['id']
        target=s['actors'][plan['target_ref']]
        previous=target['status']
        damage=result['value']
        target['hp']=max(0,target['hp']-damage)
        if damage>0:target['last_wound_ref']=ref
        major=damage*2>=target['max_hp']
        target['major_wound'] |= major
        if previous=='dead' or damage>=target['max_hp']:
            target['status']='dead'
            s['medical_due'].pop(plan['target_ref'],None)
        elif target['hp']==0:
            target['status']='dying' if target['major_wound'] else 'unconscious'
            if target['status']=='dying':
                s['medical_due'].setdefault(plan['target_ref'],plan.get('boundary',s['flow']['G']['round'])+1)
        elif major and previous=='active':
            s['steps'].insert(0,{'id':'con_'+ref,'kind':'constitution','actor_ref':plan['target_ref'],
                'target':target['con'],'controller':target['controller'],'reason':'本次单击造成重伤，判断是否失去意识。'})
        source=s['actors'][plan['actor_ref']]['name'] if plan['actor_ref'] is not None else '环境或特殊原因'
        label='固定伤害' if result['fixed'] else '穿刺伤害' if plan.get('impale') else '伤害'
        self.event(s,ref,f"{source}对{target['name']}造成{damage}点伤害；{target['name']}{STATUS[target['status']]}。"
            +plan.get('reason',''),[{'actor_ref':plan['actor_ref'],'name':source,'label':label,
                'value':damage,'raw_value':result['raw_value'],'impale':plan.get('impale',False),
                'level':'damage','fixed':result['fixed'],'groups':result['groups']}])

    def _advance(self,s,who):
        before = s["flow"]["G"]["round"]
        s["flow"] = self.flow.move(s["flow"],who,"pass")
        self._round_end(s,before)

    @staticmethod
    def can_wait(s):
        # A fully suspended roster can wait for a scheduled change.
        return s["flow"]["G"]["waiting"] and any(e["active"] for e in s["effects"].values())

    def wait_round(self,sid,s):
        if self.decision(s)['kind']!='waiting' or not self.can_wait(s):
            raise DemoError('not_waiting：仅本轮无人可行动且有后续安排时可以等待一轮。')
        before=s['flow']['G']['round']
        s['flow']=self.flow.move(s['flow'],s['flow']['ctx']['currentPlayer'],'waitRound')
        self._round_end(s,before)
        self.drive(sid,s)

    def _settle(self,s,ref=None):
        if s['exchange']:
            actor=None if s["exchange"].get("unopposed") else s["exchange"]["attacker"]
            self._review(s,s['exchange']['id'],advance_actor=actor,exchange=True)
        elif ref:
            self._review(s,ref)

    def _round_end(self,s,before):
        if s["flow"]["G"]["round"] != before:
            for a in s["actors"].values():
                a["defenses"] = 0
            plans,reminders=effects.at_round_end(s,before)
            s['steps'].extend(plans)
            for who,due in list(s["medical_due"].items()):
                if before >= due and s["actors"][who]["status"] == "dying":
                    a = s["actors"][who]
                    s["steps"].append({"id":f"dying_{who}_{before}","kind":"dying","actor_ref":who,
                        "target":a["con"],"controller":a["controller"],'boundary':before,"reason":"轮末处理已记录的濒死检定。"})
            if s['steps'] or reminders:
                self._review(s,f'round_{before}')
                s['resolution']['completed_round']=before
                if reminders:
                    s['resolution']['due_reminders']=reminders
