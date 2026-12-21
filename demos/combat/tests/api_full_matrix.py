"""CHG393: isolated loopback API audit. No external provider or user sessions."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from itertools import product
import argparse
import json
from pathlib import Path
import random
import socket
from threading import Thread
import time
from uuid import uuid4
from unittest.mock import patch
import sqlite3
import httpx
import uvicorn

from demos.combat.src.app import create_app, COOKIE_NAME
from demos.combat.src.contracts import VERSION, TOOLS
from demos.combat.src.runtime import Agent
from demos.combat.src import weapons
from demos.combat.tests.test_chg384_matrix import ScriptedModel, tool_call, finish_call

BASE=Path(__file__).resolve().parents[1]
ROUTES=("/api/action","/api/combat/input")
SIDES=("duel","team","squad")
ACTION="message"

def body(p,action,**data):
    return dict(command_id=uuid4().hex,expected_version=p["version"],action=action,**data)

def verify(cond,msg):
    if not cond:raise AssertionError(msg)

@contextmanager
def running(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        config=uvicorn.Config(app,access_log=False,log_level="error",lifespan="off")
        server=uvicorn.Server(config)
        thread=Thread(target=server.run,kwargs=dict(sockets=[sock]),daemon=True)
        thread.start()
        try:
            for _ in range(150):
                if server.started:break
                time.sleep(.02)
            verify(server.started,"server failed")
            yield "http://127.0.0.1:"+str(sock.getsockname()[1])
        finally:
            server.should_exit=True
            thread.join(8)
            verify(not thread.is_alive(),"server did not stop")

def public(p):
    verify(p["protocol"]==VERSION,"protocol")
    verify(not {"work","exchange","steps","flow","results","profile","events","medical_due"} & p.keys(),"private state")
    for person in p["actors"]:
        if person["id"]!="0":
            verify(not {"hp","max_hp","dex","skills","brawl","dodge","attack_skill"} & person.keys(),"private NPC")
    for roll in p["rolls"]:
        if roll.get("actor_ref")!="0":verify(roll.get("target") is None,"NPC threshold")

class Audit:
    def __init__(self):
        self.dir=BASE/"results/local"/("CHG397_tcp_"+datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")+"_"+uuid4().hex[:6])
        self.dir.mkdir(parents=True)
        self.rng=random.Random(393)
        self.calls=Counter()
        self.cases=[]
        self.dice=[]
        self.tools=set()
        self.clients=[]
        self.model=ScriptedModel([])
        self.app=self.create()
        self.combat=self.app.state.combat
        self.idx=0
        self.draws=0
        self.db=self.combat.store

    def randbelow(self,n):
        self.draws+=1
        return self.dice.pop(0)%n if self.dice else self.rng.randrange(n)

    def create(self):
        cat=weapons._catalogue()
        return create_app(self.dir/"isolation.sqlite3",catalogue=cat,randbelow=self.randbelow,
            agent_factory=lambda store:Agent(store,model=self.model,catalogue=cat))

    def client(self):
        c=httpx.Client(base_url=self.url,trust_env=False,timeout=60)
        self.clients.append(c)
        return c

    def request(self,c,path,data=None,status=200,**kwargs):
        r=c.request("GET" if data is None else "POST",path,json=data,**kwargs)
        self.calls[(path,r.status_code)]+=1
        verify(r.status_code==status,f"{path} returned {r.status_code}, expected {status}")
        if r.status_code!=200:return r
        verify(r.headers.get("cache-control")=="no-store","cache")
        if path in ("/","/assets/page.mjs"):return r
        p=r.json()
        if path!="/healthz":public(p)
        return p

    def new(self,mode="rules",scenario="duel",opening="attack",loadout="club"):
        c=self.client()
        p=self.request(c,"/api/new",dict(mode=mode,opening=opening,scenario=scenario,loadout=loadout))
        verify(p["version"]==0 and p["round"]==1 and not p["rolls"],"opening")
        verify((p["scenario"],p["mode"],p["loadout"])==(scenario,mode,loadout),"config")
        verify(len(p["actors"])==dict(duel=2,team=4,squad=6)[scenario],"actor count")
        verify(len(p["targets"])==dict(duel=1,team=2,squad=3)[scenario],"target count")
        verify(p["allowed"]==(["attack","pass"] if opening=="attack" else ["dodge","fight_back"]),"opening options")
        cookie=next(t for t in c.cookies.jar if t.name==COOKIE_NAME)
        verify(cookie.has_nonstandard_attr("HttpOnly") and cookie.get_nonstandard_attr("SameSite").lower()=="strict","cookie attributes")
        return c,p

    def state(self,c):
        return self.db.state(self.db.authenticate(c.cookies[COOKIE_NAME]))[1]

    def run_case(self,name,fn,*args):
        self.model.script=[]
        self.dice=[]
        result={"name":name}
        self.cases.append(result)
        try:
            fn(*args)
            result["passed"]=True
        except Exception as exc:
            import traceback
            result.update(passed=False,reason=str(exc)[:165],line=traceback.extract_tb(exc.__traceback__)[-2].lineno)
        print(name,result.get("reason","ok"),flush=True)
        self.save()

    def save(self):
        data={"version":VERSION,"cases":self.cases,"passed":sum(r.get("passed",False) for r in self.cases),
            "responses":{f"{p} {s}":n for (p,s),n in self.calls.items()},"scripted_model_calls":self.model.calls,
            "tools":sorted(self.tools),"rng_draws":self.draws}
        (self.dir/"summary.json").write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf8")

    def step(self,c,p,action,path=None,paused=False,replay=True,auto_continue=False,**kw):
        route=path or ("/api/"+action if action in ("confirm","modify","continue") else ROUTES[0])
        cmd=body(p,action,**kw)
        q=self.request(c,route,cmd)
        if auto_continue:
            while q["paused"]:
                trace=self.cases[-1].setdefault("continuations",[])
                trace.append([q["round"],len(q["rolls"]),self.state(c)["work"]["iteration"]])
                verify(len(trace)<=6,"no progress after six continuations")
                if cmd["action"]!="continue":
                    verify(self.request(c,route,cmd)==q,"paused replay mismatch")
                if len(trace)>1 and trace[-1]==trace[-2] and len(trace)>=4:
                    raise AssertionError("three fresh continue commands made no progress")
                route="/api/continue"
                cmd=body(q,"continue",work_ref=q["work_ref"])
                q=self.request(c,route,cmd)
        verify(q["paused"]==paused and q["version"]>p["version"],f"{action} unexpected pause/version: {q['pause_reason']}")
        if replay:
            before=(self.draws,self.model.calls)
            verify(self.request(c,route,cmd)==q,"replay drift")
            verify((self.draws,self.model.calls)==before,"replay consumed resources")
            verify(self.request(c,"/api/combat/state")==q,"drift after reread")
        return q

    def play(self,*steps):
        for item in steps:
            self.idx+=1
            cid=f"c{self.idx}"
            if item=="finish":value=finish_call(call_id=cid)
            elif item=="end":value=finish_call(end_combat=True,call_id=cid)
            elif item=="pause":value=ConnectionError("simulated interruption")
            else:
                name,args=item
                value=tool_call(name,args,cid)
            self.model.script.append(value)

    def metadata(self):
        c=self.client()
        h=self.request(c,"/healthz")
        verify(h["ready"] and h["protocol"]==VERSION and len(h["tools"])==11 and h["request_tools"]["question"]==["finish_combat_reply"],"tool inventory")
        verify("page.mjs" in self.request(c,"/").text,"page")
        verify("wait_round" in self.request(c,"/assets/page.mjs").text,"module")
        self.request(c,"/api/state",status=401)
        self.request(c,"/api/combat/state",status=401)
        self.request(c,"/api/action",dict(command_id="anonymous",action="pass",expected_version=0),401)
        self.request(c,"/api/new",{},403,headers={"Origin":"https://unrelated.invalid"})
        for bad in ({"mode":"unknown"},{"opening":"invalid"},{"scenario":"invalid"},{"loadout":"invalid"},{"extra":0}):
            self.request(c,"/api/new",bad,422)

    def openings(self,mode,scenario,opening,loadout):
        c,p=self.new(mode,scenario,opening,loadout)
        verify(p==self.request(c,"/api/state")==self.request(c,"/api/combat/state"),"aliases")
        if mode=="model":
            if opening=="attack":
                self.play(("declare_melee_attack",dict(actor_ref="0",target_ref="1",weapon_name=p["actors"][0]["weapon"])))
            self.play(("respond_to_attack",{"response":"dodge"}),"finish")
        if opening=="attack":q=self.step(c,p,"attack",ROUTES[1],target_ref="1")
        else:q=self.step(c,p,"dodge")
        verify(q["confirmation"]["kind"]=="exchange_check" and not q["rolls"],"expected a card")
        r=self.step(c,q,"modify","/api/combat/modify",confirmation_ref=q["confirmation"]["ref"])
        verify(r["allowed"]==p["allowed"] and not r["rolls"] and not r["confirmation"],"modify")

    def wrong_requests(self):
        c,p=self.new()
        for command,status in (({},422),(body(p,"unknown"),422),(body(p,"attack"),422),
                (body(p,"message",message=" "),422),(body(p,"message",message="a"*2001),422),
                (body(p,"pass",other=True),422),(body(p,"confirm"),422),(body(p,"continue"),422),
                (body(p,"continue",work_ref="old"),409),(body(p,"wait_round"),409),
                (body(p,"confirm",confirmation_ref="none"),409),(body(p,"modify"),409),
                (dict(body(p,"pass"),expected_version=90),409),
                (body(p,"message",message="看看",request_kind="question"),422)):
            self.request(c,"/api/action",command,status)
            verify(self.request(c,"/api/state")==p,"invalid request mutated state")
        for op in ("question","confirm","continue","modify"):
            for prefix in ("/api/","/api/combat/"):
                self.request(c,prefix+op,body(p,"pass"),422)
        verify(self.request(c,"/api/state")==p,"route mismatch changed state")

    def independence(self):
        a,p=self.new()
        b,q=self.new(opening="defend")
        r=self.step(a,p,"pass")
        verify(self.request(b,"/api/state")==q and r["version"]>0,"other session changed")
        self.request(b,"/api/state",status=401,headers={"Cookie":COOKIE_NAME+"=invalid"})

    def race(self,same):
        c,p=self.new()
        self.dice=[0,2,9,5,1]
        card=self.step(c,p,"attack",target_ref="1")
        a=body(card,"confirm",confirmation_ref=card["confirmation"]["ref"])
        b=a if same else body(card,"modify",confirmation_ref=card["confirmation"]["ref"])
        before=self.draws
        with ThreadPoolExecutor(2) as jobs:
            rs=list(jobs.map(lambda cmd:c.post("/api/"+cmd["action"],json=cmd),[a,b]))
        for cmd,r in zip((a,b),rs):self.calls[("/api/"+cmd["action"],r.status_code)]+=1
        verify(sorted(x.status_code for x in rs)==([200,200] if same else [200,409]),"concurrent statuses")
        saved=self.request(c,"/api/state")
        verify(all(x.json()==saved for x in rs if x.status_code==200),"concurrent result mismatch")
        verify(self.draws-before==(4 if saved["rolls"] else 0),"double roll")
        self.request(c,"/api/action",dict(a,action="pass"),409)
        verify(self.request(c,"/api/state")==saved,"command collision mutated state")

    def invalid_choice(self,opening,action,**data):
        c,p=self.new(opening=opening)
        r=c.post("/api/action",json=body(p,action,**data))
        self.calls[("/api/action",r.status_code)]+=1
        state=self.request(c,"/api/state")
        result=self.cases[-1]
        result.update(http=r.status_code,paused=state["paused"],unchanged=(state==p),
                      decision=state["decision"],rolls=len(state["rolls"]))
        if state["paused"]:
            work=self.state(c)["work"]
            result["iterations"]=work["iteration"]
            result["last_feedback"]=work["messages"][-1]["content"][:128]
        verify(400<=r.status_code<500 and state==p,"unavailable action should reject without mutation")

    def full_rules(self,scenario,seed=None):
        c,p=self.new(scenario=scenario)
        self.rng.seed(seed if seed is not None else 70+len(scenario))
        advance=self.step
        kinds=Counter()
        for i in range(100):
            if p["ended"]:break
            if p["confirmation"]:
                kinds[p["confirmation"]["kind"]]+=1
                p=advance(c,p,"confirm","/api/combat/confirm",confirmation_ref=p["confirmation"]["ref"])
            elif "fight_back" in p["allowed"]:
                p=advance(c,p,"fight_back")
            elif "attack" in p["allowed"] and p["targets"]:
                p=advance(c,p,"attack",target_ref=p["targets"][0]["ref"])
            else:break
        self.cases[-1].update(rounds=p["round"],commands=i,dice=len(p["rolls"]),cards=dict(kinds),
                             decision=p["decision"],ended=p["ended"],conflict_ended=p["conflict_ended"])
        sid=self.db.authenticate(c.cookies[COOKIE_NAME])
        with self.db.connection() as conn:
            slots=conn.execute("SELECT slot FROM evidence WHERE session=? AND slot LIKE 'tool_%_rules_%'",(sid,))
            longest=max((int(row["slot"].rsplit("_",1)[1])+1 for row in slots),default=0)
        self.cases[-1].update(max_rule_steps=longest,dying=sum(a["status"]=="dying" for a in self.state(c)["actors"].values()))
        if scenario=="squad" and seed==75:
            verify(longest>64,"the long rules path was not exercised")
        verify(p["conflict_ended"],"encounter did not end")
        verify(p["ended"] and p["rolls"] and not p["allowed"] and not p["confirmation"],"cannot reach full game end")
        self.request(c,"/api/action",body(p,"pass"),409)
        verify(self.request(c,"/api/state")==p,"ended session changed")

    def question(self):
        c,p=self.new("model")
        self.play("finish","finish")
        for prefix in ("/api/","/api/combat/"):
            prev=self.combat._combat_fingerprint(self.state(c))
            p=self.step(c,p,"message",prefix+"question",message="现在轮到谁？",request_kind="question")
            verify(prev==self.combat._combat_fingerprint(self.state(c)),"question affected game")
            verify(self.model.seen_tools[-1]==["finish_combat_reply"],"question tools")

    def paused_and_resume(self,alias):
        c,p=self.new("model")
        plan=dict(actor_ref="0",statistic="跳跃",difficulty="regular",reason="跨过水沟",
                  uses_action=False,success_description="跨过",failure_description="停下")
        self.play(("request_combat_check",plan),"pause","finish")
        q=self.step(c,p,"message",message="我要跳过去",paused=True)
        verify(q["confirmation"]["kind"]=="general_check" and not q["rolls"],"missing saved plan")
        self.request(c,"/api/continue",body(q,"continue",work_ref="expired"),409)
        self.request(c,"/api/action",body(q,"pass"),409)
        self.request(c,"/api/modify",body(q,"modify",confirmation_ref=q["confirmation"]["ref"]),409)
        verify(self.request(c,"/api/state")==q,"pause changed")
        # Recreate the app with the same isolated database and a fresh HTTP listener.
        with running(self.create()) as base:
            with httpx.Client(base_url=base,cookies=c.cookies,trust_env=False,timeout=60) as c2:
                path="/api/combat/continue" if alias else "/api/continue"
                r=self.step(c2,q,"continue",path,work_ref=q["work_ref"])
                verify(r["limits"]==q["limits"] and r["confirmation"]==q["confirmation"] and not r["rolls"],"plan drift")
                if alias:
                    self.play("finish","finish")
                    r=self.step(c2,r,"confirm",confirmation_ref=r["confirmation"]["ref"])
                    verify(len(r["rolls"])==1,"check not rolled exactly once")
                else:
                    r=self.step(c2,r,"modify",confirmation_ref=r["confirmation"]["ref"])
                    verify(not r["rolls"] and not r["confirmation"],"cancel rolled")

    def saved_dice(self):
        c,p=self.new()
        self.dice=[0,2,9,5]
        p=self.step(c,p,"attack",target_ref="1")
        ref=p["confirmation"]["ref"]
        before=self.draws
        with patch.object(self.db,"save",side_effect=sqlite3.OperationalError("isolated write failure")):
            self.request(c,"/api/confirm",body(p,"confirm",confirmation_ref=ref),503)
        q=self.request(c,"/api/state")
        verify(q["confirmation"]["roll_saved"] and not q["confirmation"]["modifiable"],"card not locked")
        self.request(c,"/api/modify",body(q,"modify",confirmation_ref=ref),409)
        saved=self.step(c,q,"confirm",confirmation_ref=ref)
        verify(self.draws-before==4 and len(saved["rolls"])==2,"reroll after recovery")
        self.request(c,"/api/modify",body(saved,"modify",confirmation_ref=saved["confirmation"]["ref"]),409)

    def batch_reentry(self):
        from src_test.domain.game.director import DirectorReply,DirectorToolCall
        def batch(*operations):
            self.model.script.append(DirectorReply(tool_calls=[
                DirectorToolCall(id=f"b{i}",name=name,arguments=args)
                for i,(name,args) in enumerate(operations)]))
        def flag(who,on):
            return ("set_combat_participation",dict(actor_ref=who,can_participate=on,reason="门的状态改变"))
        c,p=self.new("model")
        timer=dict(kind="reminder",description="门闩松动",after_rounds=3)
        batch(flag("1",False),("manage_combat_schedule",dict(operation="add",definition=timer,reason="门闩松了")))
        self.play("finish")
        q=self.step(c,p,"message",message="我关上门。")
        state=self.state(c)
        ref,=state["effects"]
        verify(q["round"]==1 and state["effects"][ref]["active"] and not state["actors"]["1"]["can_participate"],"batch add")
        batch(flag("0",False),flag("1",False))
        self.play("finish")
        q=self.step(c,q,"message",message="我也靠着门歇一歇。")
        verify(q["allowed"]==["wait_round"],"waiting")
        batch(("manage_combat_schedule",dict(operation="end",schedule_ref=ref,reason="门已打开")),
              flag("1",True),flag("0",True))
        self.play("finish")
        q=self.step(c,q,"message",message="我现在就把门打开。")
        state=self.state(c)
        verify(q["round"]==1 and q["allowed"]==["attack","pass"] and not state["effects"][ref]["active"],"free reopening changed round")
        verify(len(state["effects"])==1 and not q["rolls"] and not self.model.script,"duplicate batch")

    def timers(self):
        c,p=self.new("model")
        def flag(i,on):
            return ("set_combat_participation",dict(actor_ref=i,can_participate=on,reason="隔断状态发生了变化"))
        timer=dict(kind="reminder",description="仅导演收到的恢复事项",after_rounds=2)
        self.play(("manage_combat_schedule",dict(operation="add",definition=timer,reason="约定两轮")),
                  flag("1",False),flag("0",False),"finish")
        q=self.step(c,p,"message",message="在门边等一下")
        verify(q["allowed"]==["wait_round"] and timer["description"] not in json.dumps(q,ensure_ascii=False),"wait state")
        calls=self.model.calls
        q=self.step(c,q,"wait_round")
        verify(q["round"]==2 and self.model.calls==calls,"early trigger")
        self.play(flag("0",True),flag("1",True),"finish","finish")
        q=self.step(c,q,"wait_round")
        verify(q["round"]==3 and q["allowed"]==["attack","pass"] and not q["effects"],"wrong reentry")
        verify("[due_reminders]" in self.model.messages[calls][-1]["content"],"no reminder")
        verify(sum(n["triggered"] for n in self.state(c)["effects"].values())==1,"bad count")

    def healing(self):
        c,p=self.new("model")
        old=p["actors"][0]["hp"]
        self.play(("apply_combat_damage",dict(target_ref="0",amount={"fixed":1},reason="已经确认意外擦伤")),
                  "finish","finish")
        q=self.step(c,p,"message",message="刚才摔了一下")
        verify(q["actors"][0]["hp"]==old-1,"fixed consequence")
        self.play(("first_aid",dict(actor_ref="0",target_ref="0")),"finish")
        q=self.step(c,q,"message",message="简单处理伤口")
        verify(q["confirmation"]["kind"]=="first_aid","missing first aid")
        self.play("finish",("complete_action",{"actor_ref":"1"}),"finish")
        self.dice=[0,1]
        q=self.step(c,q,"confirm",confirmation_ref=q["confirmation"]["ref"])
        verify(q["actors"][0]["hp"]==old,"outcome")

    def maneuver(self):
        c,p=self.new("model")
        self.play(("declare_combat_maneuver",dict(actor_ref="0",target_ref="1",goal="争取先机",
                   on_success=dict(description="对方暂时失衡",consequences=[
                       dict(kind="situation",note=dict(actor_refs=["1"],text="对方暂时失衡"))]))),
                  ("respond_to_attack",{"response":"dodge"}),"finish")
        p=self.step(c,p,"message",message="让他失去平衡")
        verify(not p["rolls"] and p["confirmation"]["goal"]=="争取先机","no maneuver card")
        self.play("finish",("complete_action",{"actor_ref":"1"}),"finish")
        self.dice=[0,1,9,9]
        p=self.step(c,p,"confirm",confirmation_ref=p["confirmation"]["ref"])
        verify(len(p["rolls"])==2 and any(x["text"]=="对方暂时失衡" for x in p["situations"]),"maneuver consequence")

    def items(self):
        c,p=self.new("model")
        for kind,params in (("acquire_item",dict(name="旧手帕",weapon_type=None)),("drop_item",dict(item_name="旧手帕")),
                            ("take_item",dict(item_name="旧手帕"))):
            self.play(("manage_equipment",dict(action=dict(action_type=kind,actor_ref="0",
                                                        reason="触手可及",**params))),"finish")
            p=self.step(c,p,"message",message="处理手帕")
            verify(len(p["objects"])==1 and p["objects"][0]["holder"]==(None if kind=="drop_item" else "0"),"holder drift")

    def model_budget(self):
        from src_test.domain.game.director import DirectorReply
        c,p=self.new("model")
        self.model.script=[DirectorReply(content="正在处理。") for _ in range(48)]+[finish_call()]
        q=self.step(c,p,"message",message="我先看一下。",paused=True)
        verify(q["model_calls"]==24,"model first limit")
        first=body(q,"continue",work_ref=q["work_ref"])
        r=self.request(c,"/api/continue",first)
        verify(r["paused"] and r["model_calls"]==48,"second segment limit")
        self.request(c,"/api/continue",first,409)
        verify(self.request(c,"/api/state")==r,"replay mutated pause")
        done=self.step(c,r,"continue",work_ref=r["work_ref"])
        verify(done["model_calls"]==49 and done["limits"]==p["limits"],"third segment")
        verify(self.request(c,"/api/continue",first)==done,"receipt after completion")

    def wrong_choice_model(self):
        c,p=self.new("model")
        self.play("finish")
        before=self.model.calls
        self.request(c,"/api/action",body(p,"dodge"),409)
        data=self.request(c,"/api/state")
        self.cases[-1].update(model_calls=self.model.calls-before,version=data["version"],paused=data["paused"])
        verify(self.model.calls==before and p==data,"invalid shortcut reached director")

    def audit(self,focus=False,recovery=False):
        print(self.dir.name,flush=True)
        with running(self.app) as self.url:
            try:
                if recovery:
                    self.run_case("model_two_budget_resumes",self.model_budget)
                    self.run_case("model_invalid_choice",self.wrong_choice_model)
                    for scenario,seed in [("squad",75),("team",81)]:
                        self.run_case(f"to_end_{scenario}_{seed}",self.full_rules,scenario,seed)
                    return all(r["passed"] for r in self.cases)
                if focus:
                    for scenario,seed in [("squad",75),("squad",84),*(("team",seed) for seed in (74,75,81,84,85,93,108))]:
                        self.run_case(f"to_end_{scenario}_{seed}",self.full_rules,scenario,seed)
                    return all(r["passed"] for r in self.cases)
                for func in (self.metadata,self.wrong_requests,self.independence,self.saved_dice,self.question,
                             self.timers,self.healing,self.maneuver,self.items,self.batch_reentry):
                    self.run_case(func.__name__,func)
                for same in (True,False):
                    self.run_case("concurrent_same" if same else "concurrent_different",self.race,same)
                    self.run_case("resume_alias" if same else "resume",self.paused_and_resume,same)
                for config in product(("rules","model"),SIDES,("defend","attack"),("club","knife","axe")):
                    self.run_case("/".join(config),self.openings,*config)
                for scenario in SIDES:self.run_case("to_end_"+scenario,self.full_rules,scenario)
                for opening,action,fields in (("attack","dodge",{}),("defend","pass",{}),
                        ("attack","attack",{"target_ref":"0"}),("attack","attack",{"target_ref":"unknown"})):
                    self.run_case("invalid_"+action+fields.get("target_ref",""),lambda:self.invalid_choice(opening,action,**fields))
                with self.db.connection() as conn:
                    for row in conn.execute("SELECT value FROM evidence WHERE slot LIKE 'model_%'"):
                        for t in json.loads(row["value"]).get("tool_calls",[]):
                            self.tools.add(t["function"]["name"])
                self.save()
                print("tools",sorted(self.tools),"cases",len(self.cases),"passed",sum(t["passed"] for t in self.cases))
            finally:
                for c in self.clients:c.close()
        verify(self.tools=={t["function"]["name"] for t in TOOLS},"incomplete tool exercise")
        return all(r["passed"] for r in self.cases)

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--endings",action="store_true")
    parser.add_argument("--recovery",action="store_true")
    args=parser.parse_args()
    raise SystemExit(0 if Audit().audit(args.endings,args.recovery) else 1)
