"""One director, native tools and one authoritative settlement pipeline."""
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import re
import threading
from uuid import uuid4
from pydantic import ValidationError
from src_test.config.settings import load_settings
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
from .contracts import VERSION, MAX_CALLS, MAX_OUTPUT_TOKENS, TIMEOUT_SECONDS, TOOLS, TOOL_SETS, MODELS, DemoError
from .engine import Engine, LEVELS, STATUS, RULES
from .flow import Flow
from .storage import packed, fingerprint
from . import weapons, effects, names, memory, setup, loading, opening
from .context_view import actor_view, render_context, render_feedback, model_result, model_confirmation, model_exchange
from .tool_actions import action_for

DIRECTOR_RULES = '双方都失败时，双方均未成功。仅一方成功时该方胜出。双方都成功时先比成功等级，等级高者胜。等级相同，面对闪避则闪避方胜，面对反击则主动方胜。反击胜出造成普通伤害。两种回应均不消耗主动行动。\n战技按格斗与体格规则处理。检定、伤害和伤势后续使用程序返回的实际结果。\n战斗检定不可孤注一掷。当前可执行规则由本轮能力材料和工具定义说明。'
RULE_SCOPES={"melee_dodge":"闪避判定及与反击的区别","melee_fight_back":"反击胜负、伤害与行动消耗",
             "melee_damage":"武器伤害、伤害加值及穿刺","weapon_skills":"武器对应的技能专长与执行范围"}

BASE = Path(__file__).resolve().parents[1]

# Only an explicit standalone announcement is checked. Conditional plans, quotes
# and indirect mentions of rounds remain the director's decision.
_ROUND_REPORT = re.compile(
    r"(?m)^[ \t#*]*第[ \t]*(?P<number>[0-9]{1,6}|[一二三四五六七八九十])[ \t]*轮"
    r"[ \t]*(?:(?:已经|已)(?:过去|结束|过完|收场)|过去|过完|收场|结束(?=了|[* \t]*(?:[。！!.]|$)))(?:了)?[* \t]*(?=[，。！!,.]|$)"
)

def check_round_report(state,text):
    current=0 if state.get("prelude") else state["flow"]["G"]["round"]
    for m in _ROUND_REPORT.finditer(text):
        value=m.group("number")
        if value.isdigit():
            claimed=int(value)
        else:
            claimed="一二三四五六七八九十".index(value)+1
        if claimed>=current:
            raise DemoError(f"round_mismatch：当前轮号 {current}，尚未完成。按最新待办处理行动，未推进时不要宣告轮末。",422)

class Agent:
    def __init__(self, store, settings=None, model=None,catalogue=None):
        self.store = store
        self.catalogue=catalogue or weapons._catalogue()
        settings = settings or load_settings().director
        self.available = bool(settings.api_key and settings.base_url) or model is not None
        self.model = model or CompatibleDirectorModel(replace(settings, timeout_seconds=TIMEOUT_SECONDS,
            max_output_tokens=MAX_OUTPUT_TOKENS, json_mode=False))
        common=(BASE / "prompts/common.md").read_text(encoding="utf-8")
        self.prompts={kind:common+"\n\n"+(BASE / "prompts" / name).read_text(encoding="utf-8")
                      for kind,name in (("action","director.md"),("question","question.md"))}
        self.prompt=self.prompts["action"]
        self.profile = fingerprint([VERSION, TOOL_SETS, setup.TOOLS, setup.TEMPLATES, opening.ASSESS, (BASE/"prompts/loader.md").read_text(encoding="utf8"), self.prompts, getattr(self.model,"configuration_hash",type(self.model).__name__),
            {"max_calls":MAX_CALLS,"max_output_tokens":MAX_OUTPUT_TOKENS,"timeout":TIMEOUT_SECONDS},
            [(BASE / "src" / name).read_text(encoding="utf-8") for name in
                ("engine.py","runtime.py","memory.py","storage.py","contracts.py","weapons.py","effects.py","context_view.py","names.py","tool_actions.py","flow.py","flow.cjs","app.py","setup.py","loading.py","opening.py")],
            {p.name:p.read_text(encoding='utf-8') for p in sorted((BASE/'fixtures').glob('*.json'))},
            self.catalogue.revision,self.catalogue.sha256])

    def respond(self, sid, work):
        # Iterations identify durable operations across budget segments. A new
        # segment grants calls, not permission to replace an unapplied reply.
        slot = f"model_{work['id']}_{work['iteration']}"
        shape = fingerprint([work["messages"], self.profile])
        with self.store.connection() as db:
            row = db.execute("SELECT shape,value FROM evidence WHERE session=? AND slot=?",(sid,slot)).fetchone()
        if row:
            if row["shape"] != fingerprint(shape):
                raise DemoError("已保存模型回复与当前配置不一致。")
            return json.loads(row["value"])
        if work["request_kind"]=="setup":
            tools=tuple(t for t in setup.TOOLS if work["unread_materials"]
                        or t["function"]["name"]=="submit_combat_setup")
        elif (work["request_kind"]=="action" and work.get("presented_decision",{}).get("tool")
              and work["iteration"]!="summary"):
            required=work["presented_decision"]["tool"]
            tools=tuple(t for t in (*TOOLS,opening.ASSESS) if t["function"]["name"]==required)
        else:
            tools=TOOL_SETS[work["request_kind"]]
        request = self.model.request_payload(work["messages"],tools) if hasattr(self.model,"request_payload") else {"messages":work["messages"],"tools":tools}
        # Private evidence only: no headers, API key or endpoint credentials.
        self.store.once(sid,"request_"+work["id"]+"_"+str(work["iteration"]),shape,lambda:request)
        call = self.store.start_call(sid,work)
        try:
            result = self.model.respond(work["messages"], tools)
        except Exception:
            self.store.end_call(call)
            raise DemoError("模型请求暂未完成，已保存当前进度，可以继续处理。",503) from None
        self.store.end_call(call,result)
        value = {"role":"assistant","content":result.content or "", "tool_calls":[
            {"id":c.id,"type":"function","function":{"name":c.name,"arguments":packed(c.arguments)}} for c in result.tool_calls]}
        if result.reasoning_content:
            value["reasoning_content"] = result.reasoning_content
        return self.store.once(sid,slot,shape,lambda:value)

class Combat:
    def __init__(self,store,flow=None,agent=None,randbelow=None,catalogue=None):
        self.store, self.flow = store, flow or Flow()
        self.catalogue=catalogue or getattr(agent,'catalogue',None) or weapons._catalogue()
        self.agent = agent or Agent(store,catalogue=self.catalogue)
        if getattr(self.agent,'catalogue',self.catalogue).sha256!=self.catalogue.sha256:
            raise DemoError('导演与规则执行器武器资料不一致。',503)
        self.engine = Engine(store,self.flow,randbelow,catalogue=self.catalogue)
        self.lock = threading.RLock()

    def new(self,mode,opening,scenario="duel",loadout="club"):
        if mode=="model" and not self.agent.available:
            raise DemoError("模型连接未配置，可以使用规则演练。",503)
        if scenario=="warehouse":
            story,plan=setup.warehouse(opening)
            return loading.create(self,story,mode,plan)
        if opening=="normal":
            raise DemoError("请为常规案例选择预设开场。",422)
        state = self.engine.initial(mode,opening,scenario,loadout)
        state["profile"] = self.agent.profile
        return self.store.create(state)

    @staticmethod
    def _roll_public(r):
        keep = ("actor_ref","name","label","value","bonus","penalty","units","tens","candidates","fixed","groups","raw_value","skill_key","skill_label","weapon_ref","impale","difficulty","passed")
        item = {k:r[k] for k in keep if k in r}
        item["level"] = LEVELS.get(r.get("level"),"伤害")
        item["target"] = r.get("target") if r["actor_ref"]=="0" else None
        return item

    def _public_actors(self,state):
        actors = []
        for who,a in state["actors"].items():
            item = {"id":who,"name":a["name"],"side":a["side"],"status":STATUS[a["status"]],
                'can_participate':a['can_participate'],
                "weapon":weapons.describe(state["weapons"][a["weapon_ref"]],self.catalogue)["name"],
                "condition":"重伤" if a["major_wound"] else "受伤" if a["hp"]<a["max_hp"] else "未受伤"}
            if who=="0":
                item.update({k:a[k] for k in ("hp","max_hp","dex")})
                item.update(brawl=a["skills"].get("brawl"),dodge=a["skills"].get("dodge"))
                try:
                    binding=self.engine._weapon_binding(state,who,a["weapon_ref"])
                    item["attack_skill"]={k:binding[k] for k in ("skill_key","skill_label","target")}
                except DemoError:
                    item["attack_skill"]=None
            actors.append(item)
        return actors

    @staticmethod
    def _public_objects(state):
        return [{"ref":k,"name":o["name"],"description":o.get("description",""),"holder":o.get("holder")} for k,o in state["objects"].items() if not o.get("removed")]

    def _public_equipment(self,state):
        return [{"ref":ref,"name":weapons.describe(item,self.catalogue)["name"],"holder":item.get("holder"),
                 "equipped":state["actors"]["0"]["weapon_ref"]==ref}
                for ref,item in state["weapons"].items() if item.get("holder") in (None,"0")]

    @staticmethod
    def _targets(state):
        return [{"ref":k,"name":a["name"]} for k,a in state["actors"].items()
                if a["side"]!=state["actors"]["0"]["side"] and a["can_participate"]]

    @classmethod
    def _player_choices(cls,d,state):
        if d["controller"]!="player":
            return []
        if d["kind"]=="retry_opening":
            return ["retry_opening"]
        if d["kind"]=="waiting" and Engine.can_wait(state):
            return ["wait_round"]
        if d["kind"]=="action":
            return ["attack","pass"] if cls._targets(state) else ["pass"]
        return ["dodge","fight_back"] if d["kind"]=="response" else []

    def _validate_shortcut(self,s,command):
        if command.action not in ("attack","pass","dodge","fight_back","wait_round"):
            return
        if command.action not in self._player_choices(self.engine.decision(s),s):
            raise DemoError("当前不能使用这个快捷行动，请按当前可选项操作。")
        if command.action=="attack":
            if not any(t["ref"]==command.target_ref for t in self._targets(s)):
                raise DemoError("请选择当前可选的对方角色。",422)
        elif command.target_ref is not None:
            raise DemoError("该快捷行动无需指定目标。",422)

    def public(self,sid,version=None,state=None):
        if state is None:
            version,state = self.store.state(sid)
        if state.get("protocol") != VERSION:
            raise DemoError("这是旧版实验数据，请开始新的演练；旧记录仍保留。")
        if state.get('profile')!=self.agent.profile:
            raise DemoError('本演练与当前资料或执行配置不同，保留旧记录并开始新演练。')
        if "loading" in state:
            return loading.public(self,sid,version,state)
        d = self.engine.decision(state)
        actors=self._public_actors(state)
        allowed = self._player_choices(d,state)
        work = state["work"]
        decisions = {"retry_opening":"察觉检定已撤回，等待重新确认","response":"对方声明攻击：请选择回应", "confirmation":"请确认当前掷骰步骤", "action":"轮到你选择行动",
            "ended":"本次冲突已结束", 'waiting':'当前无人继续行动，请说明接下来的打算',
            'resolution':'主持正在处理本次结果与后续局面'}
        label = decisions[d['kind']] if d['controller']=='player' or d['kind']=='resolution' else '主持正在处理NPC行动'
        ongoing=effects.active(state)
        if d["kind"]=="ended":
            dying=[a["name"] for a in state["actors"].values() if a["status"]=="dying"]
            if dying:
                label+="。仍处于濒死状态的角色有"+"、".join(dying)
            if ongoing:
                label+="。现场仍有持续危险"
        confirmation=self.engine.confirmation(state,sid=sid)
        if confirmation and confirmation.get("roll_saved"):
            label="骰点已保存，请继续结算。"
        elif d["controller"]=="player" and confirmation and confirmation["kind"]=="damage":
            label="伤害来源已确定，请确认本次伤害骰。"
        return {"protocol":VERSION,"version":version,"title":state["title"],"location":state["location"],"scenario":state["scenario"],
            "mode":state["mode"],"loadout":state["loadout"],"round":0 if state.get("prelude") else state["flow"]["G"]["round"],"actors":actors,"allowed":allowed,"decision":label,
            "pending_ref":d["ref"],"ended":d["kind"]=="ended","conflict_ended":"gameover" in state["flow"]["ctx"],
            "history":state["history"],"rolls":[self._roll_public(r) for r in state["rolls"]],
            "confirmation":confirmation,"model_calls":self.store.calls(sid),"segment_limit":MAX_CALLS,
            "limits":{"max_output_tokens":MAX_OUTPUT_TOKENS,"timeout_seconds":TIMEOUT_SECONDS,"calls_per_segment":MAX_CALLS},
            "paused":bool(work),"work_ref":work["id"] if work else None,
            "active_request_kind":work["request_kind"] if work else None,
            "can_question":state["mode"]=="model" and d["controller"]=="player" and not work,
            "pause_reason":(work.get("pause_reason") or "上次处理尚未完成，可接续原工作。") if work else None,
            "targets":self._targets(state),
            "objects":self._public_objects(state),"equipment":self._public_equipment(state),
            'effects':ongoing}

    @staticmethod
    def _combat_fingerprint(s):
        return fingerprint({k:v for k,v in s.items() if k not in ("history","director_memory","work")})

    def _check_question(self,s,w):
        if w["request_kind"]=="question" and self._combat_fingerprint(s)!=w["question_state_hash"]:
            raise DemoError("询问期间战斗状态发生了变化，已停止当前答复。",503)

    def context(self,s,work,*,sid=None):
        start=work["result_event_start"]
        if type(start) is not int or not 0<=start<=len(s["events"]):
            raise DemoError("本次操作的结果边界无效，保留记录后核对。",503)
        shared={"protocol":VERSION,"request_kind":work["request_kind"],"rules":DIRECTOR_RULES,
            "round":0 if s.get("prelude") else s["flow"]["G"]["round"],
            "player_request":work["player_request"],"pending_decision":self.engine.decision(s),
            "rule_explanations":{ref:{"title":item["title"],"scope":RULE_SCOPES[ref]}
                                 for ref,item in weapons.RULE_EXPLANATIONS.items()},"history":s["history"][-16:]}
        if work["request_kind"]=="question":
            self._check_question(s,work)
            ex=s["exchange"]
            visible_exchange=({"id":ex["id"],"attacker_ref":ex["attacker"],"defender_ref":ex["defender"],
                               "response":ex["response"],**({'goal':ex['goal']} if ex.get('goal') else {})} if ex else None)
            return {**shared,"public_state":{"title":s["title"],"location":s["location"],"round":0 if s.get("prelude") else s["flow"]["G"]["round"],
                "allowed":self._player_choices(self.engine.decision(s),s),
                "equipment":actor_view(s,self.catalogue)["0"]["equipment"],'effects':effects.active(s),
                "actors":self._public_actors(s),"objects":[{"name":o["name"],"holder":o.get("holder")} for o in s["objects"].values() if not o.get("removed")],"exchange":visible_exchange,
                "confirmation":model_confirmation(s,self.engine,self.catalogue,sid=sid),"rolls":[model_result(self._roll_public(r),s,self.catalogue) for r in s["rolls"][-24:]],
                "exchange_results":[s["results"][ref]["text"] for ref in s["events"][-24:]
                                    if "exchange_reason" in s["results"][ref]],
                "conflict_ended":"gameover" in s["flow"]["ctx"]},
                "action_capabilities":{"supported":["普通近战攻击","闪避","反击","战技及成功后果","放弃当前主动行动（pass）","按场景判断并获取普通物件/武器","取放已记录物件","切换已持有武器","场景内自由行动","一般技能/属性检定","急救","特殊伤害","周期伤害","参战状态调整与冲突结束"],
                    "unsupported":["射击","投掷","完整追逐","法术","完整治疗与装备体系"],
                    "scope":"allowed仅列快捷选项。场景内位置、可及性及脱离由导演判断；实际行动承接当前待办和程序返回的规则结果。"},
                "player_attributes":{**{label:s["actors"]["0"][k] for k,label in names.ATTRIBUTES.items() if k in s["actors"]["0"]},
                    "技能":{label:s["actors"]["0"]["skills"][k] for k,label in names.skill_labels(s).items() if k in s["actors"]["0"]["skills"]}},
                "player_weapons":[{f:d[f] for f in ("name","skill_label","damage") if f in d}
                    for item in s["weapons"].values() if item.get("holder")=="0"
                    for d in (weapons.describe(item,self.catalogue),)]}
        unheld=list(names.item_labels(s,self.catalogue,ground=True).values())
        resolution=deepcopy(s['resolution'])
        due=resolution.pop("due_reminders",[]) if resolution else []
        if resolution and resolution.get("exchange") and not s["steps"]:
            resolution["scope"]=("轮前行动已经结算，保留全部正式行动机会。只同步后果并提交正文。"
                if s.get("prelude") else "只处理刚结束的交锋。下一位尚未行动，保留刚生效的局面，等实际行动发生后再更新。")
        directory=names.catalogue(s)
        missing=names.missing(s)
        types=[item["name"] for item in self.catalogue.supported_types()]
        if "setup" in s:
            cfg=s["setup"]
            types=cfg["equipment_types"]
            directory["skills"]=cfg["skills"]
            allowed=set(directory["skills"]+directory["attributes"]+directory["other_checks"])
            missing=[{"actor_refs":g["actor_refs"],"names":[k for k in g["names"] if k in allowed]}
                     for g in missing if allowed.intersection(g["names"])]
            shared["scene_setup"]={k:cfg[k] for k in ("scene","keeper_notes","goals","initial_facts","initial_request","prior_notice")}
            shared["opening_task"]={k:v for k,v in s.get("prelude",{}).items() if k!="retry_plan"} or None
            shared["story_items"]=[{"name":item["name"],"owner":item["holder"]}
                for item in s["objects"].values() if item.get("origin")=="story"]
        return {**shared,
            "weapon_types":types,
            "check_names":directory,"missing_check_data":missing,"player_action_used":work["player_action_used"],
            "pending_decision":self.engine.decision(s),"actors":actor_view(s,self.catalogue),
            **({"unheld_equipment":unheld} if unheld else {}),
            "exchange":model_exchange(s),
            "confirmation":model_confirmation(s,self.engine,self.catalogue),
            'active_schedules':effects.director_view(s),'resolution':resolution,
            **({"due_reminders":due} if due and not s["steps"] else {}),
            "previous_results":[model_result(s["results"][r],s,self.catalogue) for r in s["events"][max(0,start-24):start]],
            "current_command_results":[model_result(s["results"][r],s,self.catalogue) for r in s["events"][start:]]}

    def _present_context(self,state,work,*,sid=None):
        # Save the decision with the messages. Resume must not rebind a saved reply.
        context=self.context(state,work,sid=sid)
        if "due_reminders" in context:
            # The first delivery travels with the saved message history through resume.
            boundary=context["resolution"]["completed_round"]
            if work.get("delivered_boundary")==boundary:
                del context["due_reminders"]
            else:
                work["delivered_boundary"]=boundary
        work["presented_decision"]=deepcopy(context["pending_decision"])
        return context

    def _check_presented_decision(self,state,work):
        if "loading" in state and work["request_kind"]=="setup":
            return
        current=self.engine.decision(state)
        if work.get("presented_decision")!=current:
            raise DemoError("stale_decision：当前待办与已提供的主持材料不一致，已停止提交。",503)
        return current

    def _work(self,state,command,*,result_event_start=None,sid=None):
        d = self.engine.decision(state)
        label = {"attack":"我攻击指定目标。","pass":"我暂不主动攻击。","dodge":"我选择闪避。","fight_back":"我选择反击。","wait_round":"我等待一轮。"}
        request = command.model_dump()
        request["message"] = command.message or label.get(command.action,"根据已发生结果继续主持。")
        w = {"id":uuid4().hex,"receipt_ids":[command.command_id],"segment":0,"iteration":0,"status":"running",
            "request_kind":command.request_kind if command.action=="message" else "action",
            "profile":self.agent.profile,"player_request":request,"player_action_used":False,
            "result_event_start":len(state["events"]) if result_event_start is None else result_event_start,
            "allowed_pc_ref":d["ref"] if command.action not in ("confirm","continue","wait_round") and d["controller"]=="player" and d["kind"] in ("action","response","waiting") else None}
        if w["request_kind"]=="question":
            w["allowed_pc_ref"]=None
            w["question_state_hash"]=self._combat_fingerprint(state)
        view = self._present_context(state,w,sid=sid)
        prompt = self.agent.prompts[w["request_kind"]]
        if state["mode"] == "model" and w["request_kind"] == "action":
            memory.begin(state, w, view, prompt)
        else:
            w["messages"] = [{"role":"system","content":prompt},
                             {"role":"user","content":render_context(view)}]
        return w

    def _complete(self,sid,version,s,ids,*,cancel_ref=None):
        if s["work"]:self._check_question(s,s["work"])
        if s["work"] and "turn_starts" in s["work"]:
            w = s["work"]
            memory.finish(s, w, self.context(s,w,sid=sid), self.store.last_input_tokens(sid,w["id"]))
        s["work"] = None
        response = self.public(sid,version+1,s)
        self.store.save(sid,version,s,complete=(ids,response),cancel_ref=cancel_ref)
        return response

    def submit(self,sid,command):
        with self.lock:
            cached = self.store.receipt(sid,command)
            if cached is not None:
                # Only a still-current card can have newly committed dice at the same version.
                card=cached.get("confirmation")
                if card and not card.get("roll_saved") and self.store.has_evidence(sid,card["ref"]):
                    current,state=self.store.state(sid)
                    if current==cached["version"]:
                        return self.public(sid,current,state)
                return cached
            version,s = self.store.state(sid)
            if s.get("protocol")!=VERSION or s.get("profile")!=self.agent.profile:
                raise DemoError("本演练与当前执行配置不一致，请保留记录并开始新演练。")
            work = s["work"]
            if work:
                if command.action=="continue":
                    if command.expected_version!=version or command.work_ref!=work["id"]:
                        raise DemoError("继续请求不对应当前暂停工作。")
                    self._check_presented_decision(s,work)
                    self.store.begin(sid,command)
                    work["receipt_ids"].append(command.command_id)
                    work.update(segment=work["segment"]+1,status="running",pause_reason=None)
                    version=self.store.save(sid,version,s)
                elif command.command_id not in work["receipt_ids"]:
                    raise DemoError("原处理尚未结束，请先继续原工作。")
                elif work["status"]=="paused":
                    return self.public(sid,version,s)
                return self._run(sid,version,s)
            if command.expected_version!=version:
                raise DemoError("状态已经变化，请重新读取。")
            if command.action=="continue":
                raise DemoError("当前没有暂停的处理段。")
            self._validate_shortcut(s,command)
            s=deepcopy(s)
            self.store.begin(sid,command)
            before=len(s["events"])
            cancel_ref=None
            if command.action=="retry_opening":
                if self.engine.decision(s)["kind"]!="retry_opening":
                    raise DemoError("没有待恢复的开场检定。",422)
                pre=s["prelude"]
                plan=pre.pop("retry_plan")
                pre.pop("retry")
                plan["id"]="notice_"+uuid4().hex
                s["steps"].append(plan)
                return self._complete(sid,version,s,[command.command_id])
            if command.action in ("confirm","wait_round"):
                if command.action=="wait_round":
                    self.engine.wait_round(sid,s)
                    s["history"].append({"role":"player","text":"我等待一轮。"})
                else:
                    self.engine.confirm(sid,s,command.confirmation_ref)
                # Straight mechanical followups do not require another model call.
                if self.engine.decision(s)["controller"]=="player":
                    text="\n\n".join(s["results"][r]["text"] for r in s["events"][before:])
                    if text:
                        s["history"].append({"role":"keeper","text":text})
                    return self._complete(sid,version,s,[command.command_id])
            elif command.action=="modify":
                general = bool(s["steps"] and s["steps"][0]["kind"]=="general_check")
                response=s["exchange"].get("response") if s["exchange"] else None
                cancel_ref=self.engine.decision(s)["ref"]
                if command.confirmation_ref is not None and command.confirmation_ref!=cancel_ref:
                    raise DemoError("stale_confirmation：该确认已失效。")
                changed=self.engine.modify(sid,s)
                if changed:
                    text=("已撤回察觉检定。原事件保留，可重新确认。" if changed=="retry"
                          else "已撤回未掷骰的开场行动。")
                    s["history"].append({"role":"keeper","text":text})
                    if self.engine.decision(s)["controller"]=="player":
                        return self._complete(sid,version,s,[command.command_id],cancel_ref=cancel_ref)
                if not changed and not command.message.strip():
                    if general:
                        text="已撤回刚才的行动检定方案，现在可以重新选择行动。"
                    elif self.engine.decision(s)["kind"]=="response":
                        response_name={"dodge":"闪避","fight_back":"反击"}.get(response,"回应")
                        text=f"已撤回你的{response_name}方案，请重新选择如何回应这次攻击。"
                    else:
                        text="已撤回刚才的攻击方案，现在可以重新选择行动。"
                    s["history"].append({"role":"keeper","text":text})
                    return self._complete(sid,version,s,[command.command_id],cancel_ref=cancel_ref)
            else:
                d=self.engine.decision(s)
                question=command.request_kind=="question"
                if question and s["mode"]!="model":
                    raise DemoError("规则演练不处理自然语言问答，请切换模型主持。",422)
                if d["controller"]!="player" or (not question and d["kind"] in ("confirmation","ended","retry_opening")):
                    raise DemoError("请先处理当前待办；修改请使用返回修改。")
                if command.action=="message" and s["mode"]=="rules":
                    raise DemoError("规则演练请使用快捷按钮，或切换模型主持。",422)
            if command.action not in ("confirm","modify","wait_round"):
                label=command.message or {"attack":"我攻击指定目标。","pass":"我暂不主动攻击。","dodge":"我选择闪避。","fight_back":"我选择反击。"}[command.action]
                s["history"].append({"role":"player","text":label,"request_kind":command.request_kind})
            # Include results already produced by this command's confirmation.
            # Persist once; continue/restart must retain the same boundary.
            s["work"]=self._work(s,command,result_event_start=before,sid=sid)
            version=self.store.save(sid,version,s,cancel_ref=cancel_ref)
            return self._run(sid,version,s)

    def _authorize(self,s,w,action):
        if w["request_kind"]=="question":
            raise DemoError("read_only_question：询问主持只能答复，不能执行战斗操作。",422)
        if action.action_type in ("establish_detail","combat_participation","combat_schedule","combat_damage"):
            return False
        if action.action_type in ("take_item","drop_item"):
            return False
        if action.action_type in ("dodge","fight_back","yield"):
            if not s["exchange"]:
                raise DemoError("unknown_reference：当前没有需要回应的攻击。",422)
            who=s["exchange"]["defender"]
        else:
            who=action.actor_ref
        actor=self.engine.actor(s,who)
        if actor["controller"]=="player":
            equipment=action.action_type in ("acquire_item","equip_weapon")
            if equipment and s["resolution"]:
                return False
            d=self.engine.decision(s)
            if w["player_action_used"] or d["ref"]!=w["allowed_pc_ref"]:
                raise DemoError("pending_player_choice：新的玩家决策必须交回玩家。",422)
            shortcut=w["player_request"]["action"]
            mapped={"attack":"melee_attack","pass":"pass","dodge":"dodge","fight_back":"fight_back"}
            if shortcut in mapped and action.action_type!=mapped[shortcut]:
                raise DemoError("player_choice_mismatch：必须承接玩家实际按钮选择。",422)
            if shortcut=="attack" and action.target_ref!=w["player_request"]["target_ref"]:
                raise DemoError("player_choice_mismatch：不能替换玩家选定的目标。",422)
            return not equipment
        return False

    def _tool(self,sid,s,w,name,args,op):
        self._check_question(s,w)
        if w.get("finished"):
            raise DemoError("pending_player_choice：本段答复已经提交，等待新的玩家请求。",422)
        if w["request_kind"]=="question" and name!="finish_combat_reply":
            raise DemoError("read_only_question：本次仅允许finish_combat_reply，不改变战斗状态。",422)
        if name=="assess_opening":
            self._check_presented_decision(s,w)
            opening.assess(self.engine,sid,s,opening.Assessment.model_validate(args),op)
            # Waiting for a player roll is already a complete handoff. Another
            # narration here could reveal the hidden attempt before the roll.
            if self.engine.decision(s)["kind"]=="confirmation":
                w["finished"]=True
            return {"status":"assessed","current":self._present_context(s,w,sid=sid)},False
        if name not in MODELS:
            raise DemoError("unknown_tool：请使用当前挂载工具；普通叙述通过finish_combat_reply提交。",422)
        parsed=MODELS[name].model_validate(args)
        if w["request_kind"]=="question" and parsed.end_combat:
            raise DemoError("read_only_question：询问只保存答复，不能改变局面或结束战斗。",422)
        if name!="finish_combat_reply":
            response_decision=None
            if name=="respond_to_attack":
                self._check_presented_decision(s,w)
                response_decision=w["presented_decision"]
            action=action_for(name,parsed,s,self.catalogue,response_decision=response_decision)
            if s.get("prelude") and not s["resolution"]:
                if self.engine.decision(s)["kind"]!="opening_action" or name not in ("declare_melee_attack","declare_combat_maneuver"):
                    raise DemoError("仅可处理当前开场待办。",422)
                used=action.actor_ref=="0"
            else:
                used=self._authorize(s,w,action)
            result=self.engine.propose(sid,s,action,op)
            if "setup" in s:
                cfg=s["setup"]
                if name=="request_combat_check":
                    label=names.skill_labels(s).get(action.statistic)
                    if label and label not in cfg["skills"]:
                        cfg["skills"].append(label)
            w["player_action_used"] |= used
            view=model_result(result,s,self.catalogue)
            if action.action_type=="combat_schedule" and action.operation=="add" and action.definition.kind=="reminder":
                view["note"]="已登记未来提醒。若某人现在只能等待外部变化，先用 set_combat_participation 暂停其行动与回应，再交回玩家。"
            return {**view,"current":self._present_context(s,w,sid=sid)},False
        d=self._check_presented_decision(s,w)
        if d['controller']!='player' and d['kind']!='resolution' and not parsed.end_combat:
            raise DemoError("pending_work：请先处理NPC工作再提交正文。",422)
        for who,a in s["actors"].items():
            if who!="0" and re.search(re.escape(a["name"])+r"[^。\n]{0,35}(?:剩余\s*HP|HP\s*[:：=]|技能值\s*[:：=]|生命值\s*[:：=])\s*\d",parsed.reply,re.I):
                raise DemoError("private_information：正文不能直接公开敌方技能值或HP。",422)
            if who!="0" and re.search(re.escape(a["name"])+r"[^。\n]{0,60}(?:(?:还剩|剩余|最大)\s*\d+\s*(?:点)?\s*(?:HP|生命值|血量)|(?:斗殴|格斗[^，。\n]{0,8}|技能值|生命值|血量)(?:技能)?\s*(?:是|为|[:：=])\s*\d+)",parsed.reply,re.I):
                raise DemoError("private_information：正文不能直接公开敌方技能值或HP。",422)
        refs=list(dict.fromkeys(parsed.rule_refs))
        if w["request_kind"]=="action" and d["kind"]!="resolution" and not parsed.end_combat:
            check_round_report(s,parsed.reply)
        if w['request_kind']=='action' and parsed.end_combat:
            self.engine.end_combat(s)
            d=self.engine.decision(s)
        elif w['request_kind']=='action' and d['kind']=='resolution':
            self.engine.finalize_resolution(s)
            self.engine.drive(sid,s)
            return {'status':'continue','note':'本次后果判断已完成，刚才的正文尚未发给玩家。请承接新待办继续主持，最终正文先简述本次实际结果，再交回选择。',
                'current':self._present_context(s,w,sid=sid)},False
        text="\n\n".join("**"+weapons.RULE_EXPLANATIONS[ref]["title"]+"**\n\n"+weapons.RULE_EXPLANATIONS[ref]["text"] for ref in refs) if refs else parsed.reply
        s["history"].append({"role":"keeper","text":text,"request_kind":w["request_kind"],**({"rule_refs":refs} if refs else {})})
        w["finished"]=True
        if w["request_kind"]=="action":w["player_action_used"]=True
        return {"status":"saved","pending_ref":d["ref"],"rule_refs":refs},True

    def _rules_call(self,s,w):
        d=self.engine.decision(s)
        args=None
        if d["controller"]=="director":
            if d["kind"]=="assessment":
                actor=s["prelude"]["actor"]=="0"
                return "assess_opening",{"decision":"check","roller":"actor" if actor else "target",
                    "statistic":"潜行" if actor else "侦查","reason":"判定对方是否察觉这次突然的争夺。"}
            if d["kind"]=="opening_action":
                pre=s["prelude"]
                return "declare_combat_maneuver",{"actor_ref":pre["actor"],"target_ref":pre["target"],
                    "goal":pre["action"],"on_success":{"description":"取得账本。","consequences":[
                        {"kind":"take_item","actor_ref":pre["actor"],"from_holder":pre["target"],"item_name":"账本"}]}}
            if d['kind']=='resolution':
                inactive=next((who for who,a in s['actors'].items() if a['can_participate'] and a['status']!='active'),None)
                if inactive is not None:
                    return 'set_combat_participation',{'actor_ref':inactive,'can_participate':False,
                        'reason':'规则演练主持按已经记录的伤势判断其暂不参战。'}
            elif d["kind"]=="response":
                args={"action_type":"dodge"}
            elif d["kind"]=="action":
                who=d["actor_ref"]
                target=next((k for k,a in s["actors"].items() if a["side"]!=s["actors"][who]["side"] and a['can_participate']),None)
                if target is not None:
                    args={"action_type":"melee_attack","actor_ref":who,"target_ref":target,"weapon_ref":s["actors"][who]["weapon_ref"]}
        elif not w["player_action_used"] and w["allowed_pc_ref"]==d["ref"]:
            choice=w["player_request"]["action"]
            if choice=="attack":
                args={"action_type":"melee_attack","actor_ref":"0","target_ref":w["player_request"]["target_ref"],"weapon_ref":s["actors"]["0"]["weapon_ref"]}
            elif choice in ("dodge","fight_back"):
                args={"action_type":choice}
                if choice=="fight_back":
                    args["weapon_ref"]=s["actors"]["0"]["weapon_ref"]
            elif choice=="pass":
                args={"action_type":"pass","actor_ref":"0"}
        if args:
            kind=args.pop("action_type")
            if kind=="melee_attack":
                ref=args.pop("weapon_ref")
                args["weapon_name"]=names.item_labels(s,self.catalogue,args["actor_ref"])[ref]
                return "declare_melee_attack",args
            if kind in ("dodge","fight_back"):
                if "weapon_ref" in args:
                    args["weapon_name"]=names.item_labels(s,self.catalogue,s["exchange"]["defender"])[args.pop("weapon_ref")]
                return "respond_to_attack",{"response":kind,**args}
            return "complete_action",args
        results=self.context(s,w)["current_command_results"]
        fallback={"confirmation":"检定计划已准备，请确认当前步骤。",
                  "response":"请选择如何回应这次攻击：闪避或反击。"}
        text="\n\n".join(r["text"] for r in results) or fallback.get(d["kind"],"请根据当前局面作出选择。")
        sides={a['side'] for a in s['actors'].values() if a['can_participate']}
        ending=d['kind']=='waiting' or (d['kind'] in ('resolution','action') and len(sides)<=1)
        return "finish_combat_reply",{"reply":text,'end_combat':ending}

    def _apply_reply(self,sid,state,assistant):
        """Apply one ordered reply. The caller saves it as one resumable step."""
        calls=assistant.get("tool_calls") or []
        work=state["work"]
        if len({c["id"] for c in calls})!=len(calls):
            # Ambiguous ids cannot be paired with tool results on the provider wire.
            work["messages"].append({"role":"user","content":"本次工具调用编号重复，均未执行。请使用不同的调用编号重新提交。"})
            return state
        work["messages"].append(assistant)
        if not calls:
            instruction=("本次是只读询问，请仅通过finish_combat_reply回答，保留战斗状态。" if work["request_kind"]=="question"
                         else "请使用已挂载工具继续；面向玩家的正文通过finish_combat_reply提交。")
            work["messages"].append({"role":"user","content":instruction})
            return state

        # Tools run on independent candidates. The original state is the exact
        # baseline the director saw, including when a saved reply is resumed.
        original=state
        initial=work["presented_decision"]
        step=f"{work['id']}_{work['iteration']}"
        stop=None
        feedback=[]
        for index,c in enumerate(calls):
            name=c["function"]["name"]
            before=state["work"]["presented_decision"]
            # Several eligibility edits may temporarily reselect the actor. No
            # action may use a new decision the director has not actually seen.
            if not stop and before!=initial and name not in ("set_combat_participation","manage_combat_schedule"):
                stop="当前行动机会已变化，请先查看最新待办。"
            if stop:
                result={"status":"skipped","reason":stop}
            else:
                try:
                    if name=="finish_combat_reply" and index!=len(calls)-1:
                        raise DemoError("正文必须在最后提交。",422)
                    args=json.loads(c["function"]["arguments"])
                    candidate=deepcopy(state)
                    result,_=self._tool(sid,candidate,candidate["work"],name,args,f"{step}_{index}")
                    changed=candidate["work"]["presented_decision"]!=before
                    if len(candidate["rolls"])!=len(state["rolls"]) or (changed and name!="set_combat_participation"):
                        stop="已产生新的结果或待办，请根据实际结果继续主持。"
                    state=candidate
                except ValidationError as exc:
                    result={"status":"rejected","errors":[{"path":list(e["loc"]),"reason":e["msg"]} for e in exc.errors(include_input=False)]}
                except (ValueError,DemoError) as exc:
                    if isinstance(exc,DemoError) and exc.status>=500:
                        raise
                    result={"status":"rejected","reason":exc.message if isinstance(exc,DemoError) else "参数必须符合该工具的JSON对象定义。"}
                if result.get("status")=="rejected":
                    if state["mode"]=="rules":
                        raise DemoError("规则演练无法继续推进。"+(result.get("reason") or "规则动作参数不符合要求。"),503)
                    stop="前一项被退回，本项未执行。请核对前面的结果后再决定。"
            self.store.once(sid,f"tool_{step}_{c['id']}",c["function"],lambda result=result:result)
            feedback.append(result)

        # Keep full evidence internally. Compare only snapshots actually sent.
        latest=next((r for r in reversed(feedback) if "current" in r),None)
        previous=self.context(original,work,sid=sid) if latest is not None else None
        for call,result in zip(calls,feedback):
            if result is not latest and "due_reminders" not in result.get("current",{}):
                result.pop("current",None)
            state["work"]["messages"].append({"role":"tool","tool_call_id":call["id"],"content":render_feedback(result,previous=previous)})
            if "current" in result:
                previous=result["current"]
        return state

    def _run(self,sid,version,s):
        while True:
            w=s["work"]
            if w["profile"]!=self.agent.profile:
                raise DemoError("原处理配置已变更，保留记录后开始新演练。")
            self._check_presented_decision(s,w)
            try:
                if "loading" in s:
                    candidate=deepcopy(s)
                    loaded=loading.step(self,sid,candidate)
                    if loaded is not None:
                        response=loading.ready(self,sid,candidate,loaded,version)
                        if response is not None:return response
                        candidate=loaded
                    version=self.store.save(sid,version,candidate)
                    s=candidate
                    continue
                if "summary_cut" in w:
                    memory.summarize(self.agent, sid, w, self.context(s,w,sid=sid), s["opening"])
                    version = self.store.save(sid,version,s)
                    continue
                if s["mode"]=="rules":
                    name,args=self._rules_call(s,w)
                    call={"id":f"rules_{w['iteration']}","type":"function","function":{"name":name,"arguments":packed(args)}}
                    assistant={"role":"assistant","content":"","tool_calls":[call]}
                else:
                    assistant=self.agent.respond(sid,w)
                s=self._apply_reply(sid,deepcopy(s),assistant)
                ww=s["work"]
                ww["iteration"]+=1
                if ww.get("finished"):
                    return self._complete(sid,version,s,ww["receipt_ids"])
                version=self.store.save(sid,version,s)
            except DemoError as error:
                w=s["work"]
                w.update(status="paused",pause_reason=error.message)
                self.store.save(sid,version,s)
                return self.public(sid)
