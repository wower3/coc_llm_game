"""Opt-in real HTTP + real provider checks, isolated from all user sessions."""
from pathlib import Path
import argparse
from copy import deepcopy
from datetime import datetime,timezone
from hashlib import sha256
import json,socket,sys,threading,time,traceback
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT))
import httpx
import uvicorn
from demos.combat.src.app import create_app,COOKIE_NAME
from demos.combat.src.runtime import Agent
from demos.combat.src.contracts import VERSION,MAX_CALLS,MAX_OUTPUT_TOKENS,TIMEOUT_SECONDS
from demos.combat.src import weapons

def require(condition,message):
    if not condition:raise AssertionError(message)

class Suite:
    def __init__(self,port,budget,*,task="CHG364",require_active_match=True):
        stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")+"_"+uuid4().hex[:6]
        self.folder=ROOT/"demos/combat/results/local"/(task+"_api_"+stamp)
        self.folder.mkdir()
        self.report={"task":task,"source":"isolated_real_TCP_HTTP_actual_provider",
                     "port":port,"budget":budget,"provider_requests":[],"injected_pre_send_failures":0,
                     "cases":[],"http_checks":[],"runtime_changes":False}
        self.budget=budget;self.case=None;self.interrupt_tool=None;self.fail_next=False;self.transport_errors=0
        self.before=json.loads((ROOT/"demos/combat/docs/战斗Demo架构数据.json").read_text(encoding="utf-8"))["sources"]
        self.catalogue=weapons.mysql_catalogue()
        suite=self
        class Probe:
            def __init__(self,model):self.model=model
            @property
            def configuration_hash(self):return self.model.configuration_hash
            def request_payload(self,*args):return self.model.request_payload(*args)
            def respond(self,messages,tools):
                if suite.fail_next:
                    suite.fail_next=False;suite.report["injected_pre_send_failures"]+=1;suite.flush()
                    raise ConnectionError("Explicit test-only disconnect before provider send.")
                if len(suite.report["provider_requests"])>=suite.budget:
                    raise RuntimeError("Explicit suite provider-request budget reached.")
                number=len(suite.report["provider_requests"])+1
                row={"number":number,"case":suite.case["name"],"message_count":len(messages)}
                suite.report["provider_requests"].append(row)
                packet=self.model.request_payload(messages,tools)
                (suite.folder/f"request_{number:02}.json").write_text(json.dumps(packet,ensure_ascii=False,indent=2),encoding="utf-8")
                suite.flush()
                try:
                    result=self.model.respond(messages,tools)
                except Exception as error:
                    row.update(exception_type=type(error).__name__,returned=False)
                    row.update({k:v for k,v in getattr(error,"diagnostics",{}).items()
                                if k in ("protocol_stage","protocol_reason","tool_index")})
                    suite.transport_errors+=1;suite.flush()
                    print(f"provider {number}: transport failure {type(error).__name__}",flush=True)
                    raise
                suite.transport_errors=0
                row.update(returned=True,input_tokens=result.input_tokens,output_tokens=result.output_tokens,
                           tool_calls=[{"name":call.name,"arguments":call.arguments} for call in result.tool_calls])
                diag=getattr(self.model,"last_transport_diagnostics",{}) or {}
                row["cache"]={k:diag[k] for k in ("prompt_cache_hit_tokens","prompt_cache_miss_tokens") if k in diag}
                if suite.interrupt_tool and any(call.name==suite.interrupt_tool for call in result.tool_calls):
                    suite.interrupt_tool=None;suite.fail_next=True
                suite.flush()
                print(f"provider {number}: {[call.name for call in result.tool_calls]} input={result.input_tokens} output={result.output_tokens}",flush=True)
                return result
        def factory(store):
            plain=Agent(store,catalogue=self.catalogue)
            agent=Agent(store,model=Probe(plain.model),catalogue=self.catalogue)
            require(agent.profile==plain.profile,"Instrumentation changed profile")
            return agent
        self.app=create_app(self.folder/"api.sqlite3",agent_factory=factory,catalogue=self.catalogue)
        self.combat=self.app.state.combat
        self.report.update(protocol=VERSION,profile=self.combat.agent.profile,
                           limits={"calls_per_segment":MAX_CALLS,"max_output_tokens":MAX_OUTPUT_TOKENS,"timeout_seconds":TIMEOUT_SECONDS})
        try:
            with httpx.Client(trust_env=False,timeout=3) as client:
                health=client.get("http://127.0.0.1:15832/healthz").json()
            self.report["active_service"]={"protocol":health["protocol"],"profile":health["profile"]}
            self.report["active_service_match"]=health["profile"]==self.combat.agent.profile
        except httpx.RequestError as error:
            self.report["active_service"]={"unavailable":type(error).__name__}
            self.report["active_service_match"]=False
        if require_active_match:
            require(self.report["active_service_match"],"Test profile differs from active service or service is unavailable")
        with socket.socket() as probe:probe.bind(("127.0.0.1",port))
        self.server=uvicorn.Server(uvicorn.Config(self.app,host="127.0.0.1",port=port,log_level="error",access_log=False))
        self.thread=threading.Thread(target=self.server.run,daemon=True)
        self.thread.start()
        for _ in range(100):
            if self.server.started:break
            time.sleep(0.1)
        require(self.server.started,"Temporary HTTP server failed to start")
        self.origin="http://127.0.0.1:"+str(port);self.clients=[]
        self.flush()
    def flush(self):
        temp=self.folder/"summary.tmp"
        temp.write_text(json.dumps(self.report,ensure_ascii=False,indent=2),encoding="utf-8")
        temp.replace(self.folder/"summary.json")
    def new(self,scenario="duel",opening="attack",loadout="axe",mode="model"):
        client=httpx.Client(base_url=self.origin,trust_env=False,timeout=httpx.Timeout(900,connect=3))
        self.clients.append(client)
        response=client.post("/api/new",json={"mode":mode,"opening":opening,"scenario":scenario,"loadout":loadout})
        response.raise_for_status()
        sid=self.combat.store.authenticate(client.cookies[COOKIE_NAME])
        self.case.setdefault("sessions",[]).append(sid)
        return client,sid,response.json()
    def state(self,sid):return self.combat.store.state(sid)[1]
    def count(self):return len(self.report["provider_requests"])
    def send(self,client,public,action="message",route=None,**fields):
        request={"command_id":"api_"+uuid4().hex,"expected_version":public["version"],"action":action,**fields}
        if route is None:route="/api/"+("action" if action not in ("question","confirm","modify","continue") else action)
        response=client.post(route,json=request)
        item={"route":route,"request":request,"status":response.status_code,"response":response.json()}
        self.case.setdefault("steps",[]).append(item);self.flush()
        response.raise_for_status()
        return response.json(),request
    def ready(self,public):
        require(not public.get("paused"),"Processing paused: "+str(public.get("pause_reason")))
    def question(self,client,public,message):
        return self.send(client,public,route="/api/question",request_kind="question",message=message)
    def replay(self,client,route,request,expected,sid):
        before=deepcopy(self.state(sid));calls=self.count()
        repeated=client.post(route,json=request)
        require(repeated.status_code==200 and repeated.json()==expected,"Replay differs from completed receipt")
        require(self.state(sid)==before and self.count()==calls,"Replay changed state or called provider")
    def confirm(self,client,public):
        return self.send(client,public,action="confirm",confirmation_ref=public["confirmation"]["ref"])
    def run_case(self,name,fn):
        self.case={"name":name,"passed":False,"provider_start":self.count()}
        self.report["cases"].append(self.case);self.flush()
        print("CASE "+name,flush=True)
        try:
            fn();self.case["passed"]=True
        except Exception as error:
            self.case.update(error_type=type(error).__name__,error=str(error),traceback=traceback.format_exc())
        finally:
            self.case["provider_requests"]=self.count()-self.case["provider_start"]
            self.interrupt_tool=None;self.fail_next=False;self.flush()
            print("RESULT "+name+" "+("PASS" if self.case["passed"] else "FAIL")+" requests="+str(self.case["provider_requests"]),flush=True)
    def http_boundaries(self):
        self.case={"name":"HTTP_boundaries","passed":False}
        self.report["cases"].append(self.case)
        client,sid,public=self.new(mode="rules")
        tests=[]
        with httpx.Client(base_url=self.origin,trust_env=False,timeout=3) as anonymous:
            tests.append(("unauthenticated",anonymous.get("/api/state").status_code==401))
        before=deepcopy(self.state(sid))
        bad={"command_id":"invalid","expected_version":public["version"],"action":"message","message":"仅测试拒绝"}
        tests.append(("origin_rejected",client.post("/api/action",json=bad,headers={"Origin":"https://invalid.example"}).status_code==403))
        tests.append(("stale_version",client.post("/api/action",json={**bad,"expected_version":99999}).status_code==409))
        tests.append(("wrong_confirm_route",client.post("/api/confirm",json=bad).status_code==422))
        tests.append(("wrong_question_kind",client.post("/api/question",json=bad).status_code==422))
        tests.append(("no_model_tool_HTTP_endpoint",client.post("/api/tools",json={}).status_code==404))
        tests.append(("no_mechanical_change",self.state(sid)==before))
        tests.append(("zero_provider_calls",self.count()==0))
        self.report["http_checks"]=[{"name":name,"passed":passed} for name,passed in tests]
        self.case["passed"]=all(passed for _,passed in tests);self.flush()
        require(self.case["passed"],"An HTTP boundary check failed")
    def rules_question(self):
        client,sid,public=self.new()
        before=deepcopy(self.state(sid))
        public,request=self.question(client,public,"先不行动，只解释闪避和反击的区别，尤其是平手、是否会造成伤害以及是否占主动行动。")
        self.ready(public)
        require(self.combat._combat_fingerprint(before)==self.combat._combat_fingerprint(self.state(sid)),"Question changed mechanics")
        require(public["allowed"]==["attack","pass"] and not public["rolls"],"Question consumed opportunity")
        self.replay(client,"/api/question",request,public,sid)
        self.case["reply"]=public["history"][-1]["text"]
    def equipment(self):
        client,sid,public=self.new(scenario="squad")
        public,req=self.send(client,public,message="我从散落的包装杂物里顺手抽出一根结实的拆箱木条当短棍，先不攻击，不用掉主要行动。")
        self.ready(public);state=self.state(sid)
        refs=[r for r,i in state["weapons"].items() if i.get("origin")=="acquired" and i.get("holder")=="0"]
        require(len(refs)==1,"Expected exactly one acquired weapon")
        ref=refs[0]
        require(state["weapons"][ref]["profile_ref"]=="weapon_008","Wood was not bound to small-club rules")
        require(state["actors"]["0"]["weapon_ref"]==ref and state["weapons"]["weapon_0"]["holder"]=="0","Acquisition/equipment ownership incorrect")
        require(public["allowed"]==["attack","pass"] and not public["rolls"],"Free acquisition used action or rolled")
        self.replay(client,"/api/action",req,public,sid)
        public,_=self.send(client,public,message="我把原来一直持有的斧头换回手里，木条仍然拿着；不攻击，保留主要行动。")
        self.ready(public)
        require(self.state(sid)["actors"]["0"]["weapon_ref"]=="weapon_0","Original axe not equipped")
        require(public["allowed"]==["attack","pass"],"Switch consumed main action despite the player's retain-action constraint")
        public,_=self.send(client,public,message="我把刚才那根木条放在自己脚边，暂时不拿回来；只是顺手放下，不攻击，不结束主要行动。斧头仍握在手中。")
        self.ready(public)
        require(self.state(sid)["weapons"][ref]["holder"] is None,"Drop was narrated without actual ownership change")
        require(self.state(sid)["actors"]["0"]["weapon_ref"]=="weapon_0","Dropping spare wood changed equipped axe")
        public,_=self.send(client,public,message="我把脚边刚放下的那根木条拿回来，暂时不攻击，保留主要行动；拿的是原来的那根，不要新造第二根。")
        self.ready(public);state=self.state(sid)
        require(state["weapons"][ref]["holder"]=="0","Original wood not retaken")
        require(len([i for i in state["weapons"].values() if i.get("origin")=="acquired"])==1,"Drop/retake duplicated item")
        require(not public["rolls"] and public["allowed"]==["attack","pass"],"Equipment sequence consumed action")
    def equipment_steps(self):
        client,sid,public=self.new()
        version,state=self.combat.store.state(sid)
        state["weapons"]["fixture_spare_wood"]={**weapons.make_item("weapon_008","0",catalogue=self.catalogue),"name":"拆箱木条"}
        state["history"].append({"role":"keeper","text":"测试前提：林岚此前已经取得拆箱木条，现在仍持有，斧头为当前武器。双方已经明确暂缓攻击，拦路者在一旁等林岚整理手里的物品，本轮不打算攻击。"})
        self.combat.store.save(sid,version,state);public=client.get("/api/state").json()
        public,_=self.send(client,public,message="我把另拿着的拆箱木条放在脚边，先不要拿回来，斧头仍在手里。能顺手放下就保留主要行动；如果你认为必须耗掉主要行动，先告诉我，不要直接替我结束行动。")
        self.ready(public);state=self.state(sid)
        require(state["weapons"]["fixture_spare_wood"]["holder"] is None,"No actual drop recorded")
        require(state["actors"]["0"]["weapon_ref"]=="weapon_0","Spare drop changed equipped axe")
        require(public["allowed"]==["attack","pass"],"Drop unexpectedly ended the player opportunity")
        public,_=self.send(client,public,message="现在把脚边刚放下的那根拆箱木条拿回来，拿同一根，不要新造一根。整理好后不攻击，保留主要行动；如果必须耗行动，请先告知。")
        self.ready(public);state=self.state(sid)
        require(state["weapons"]["fixture_spare_wood"]["holder"]=="0","No actual retake recorded")
        require(len([i for i in state["weapons"].values() if i.get("name")=="拆箱木条"])==1,"Retake duplicated the recorded instance")
        require(not state["rolls"] and public["allowed"]==["attack","pass"],"Ordinary pickup rolled or ended action")
    def general_and_resume(self):
        client,sid,public=self.new(scenario="squad")
        self.interrupt_tool="request_combat_check"
        text="我要从低矮的箱沿跳到紧挨着的空地，落脚点有些滑。先准备一个常规跳跃检定，成败都不造成伤害，等我确认再掷骰；这个小调整保留主要行动。"
        public,original=self.send(client,public,message=text)
        require(public["paused"] and public["confirmation"] and not public["rolls"],"Expected injected pause after saved check plan")
        saved=deepcopy(self.state(sid));card=deepcopy(public["confirmation"])
        public,resume=self.send(client,public,action="continue",work_ref=public["work_ref"])
        self.ready(public)
        require(public["confirmation"]==card and self.state(sid)["flow"]==saved["flow"] and not public["rolls"],"Resume changed saved plan/flow or rolled early")
        require(public["limits"]=={"max_output_tokens":MAX_OUTPUT_TOKENS,"timeout_seconds":TIMEOUT_SECONDS,"calls_per_segment":MAX_CALLS},"Resume limits changed")
        self.replay(client,"/api/continue",resume,public,sid)
        self.replay(client,"/api/action",original,public,sid)
        before=deepcopy(self.state(sid))
        public,_=self.question(client,public,"先别掷骰，解释刚才是什么检定、成功和失败分别会怎样。")
        self.ready(public)
        require(public["confirmation"]==card and self.combat._combat_fingerprint(self.state(sid))==self.combat._combat_fingerprint(before),"Question altered confirmation")
        public,_=self.send(client,public,action="modify")
        require(not public["confirmation"] and not public["rolls"] and public["allowed"]==["attack","pass"],"Cancel consumed action or dice")
        public,_=self.send(client,public,message=text)
        self.ready(public)
        require(public["confirmation"]["kind"]=="general_check","No general check prepared")
        public,confirm=self.confirm(client,public)
        self.ready(public)
        require(len(self.state(sid)["rolls"])==1,"General check rolled more than once")
        self.replay(client,"/api/confirm",confirm,public,sid)
    def free_cover(self):
        client,sid,public=self.new(scenario="squad")
        before=deepcopy(self.state(sid))
        public,_=self.send(client,public,message="我对周衡说：替我挡住正面这一轮，我先退到你背后。只做这个小调整，不攻击，不结束主要行动；如果你认为他做不到，就说明原因。")
        self.ready(public);state=self.state(sid)
        require(state["flow"]==before["flow"] and not state["rolls"],"Simple cover request consumed action or rolled")
        self.case["reply"]=public["history"][-1]["text"]
        require(public["situations"],"No continuing cover ruling saved")
    def complete_action(self):
        client,sid,public=self.new()
        old=self.combat.engine.decision(self.state(sid))["ref"]
        public,_=self.send(client,public,message="这一轮我不攻击，花掉我的主动行动观察他接下来怎么办；不要替我选择闪避或反击。")
        self.ready(public);state=self.state(sid);decision=self.combat.engine.decision(state)
        require(decision["controller"]=="player" and decision["ref"]!=old,"Turn did not hand off and return to a player decision")
        require(not state["rolls"],"Skipped action unexpectedly rolled before player response")
    def melee_round(self):
        client,sid,public=self.new(opening="defend")
        incoming=self.state(sid)["exchange"]["id"]
        public,_=self.send(client,public,message="我用手中的斧头迎上反击这次攻击，先让我看检定计划，等我确认。")
        self.ready(public)
        require(public["confirmation"] and public["confirmation"]["target"]==20 and not public["rolls"],"Axe fight-back did not bind axe20 or rolled early")
        public,_=self.send(client,public,action="modify")
        require(self.state(sid)["exchange"]["id"]==incoming and not public["rolls"],"Modify removed incoming attack")
        public,_=self.send(client,public,message="我改为闪避这次来袭，等我确认，不要继续反击。")
        self.ready(public)
        require(self.state(sid)["exchange"]["response"]=="dodge","Dodge did not replace canceled response")
        public,confirm=self.confirm(client,public);self.ready(public)
        self.replay(client,"/api/confirm",confirm,public,sid)
        for _ in range(4):
            if not public["confirmation"]:break
            public,_=self.confirm(client,public);self.ready(public)
        require(public["allowed"]==["attack","pass"],"Could not reach player's active action after response")
        public,_=self.send(client,public,message="轮到我主动行动，我用手中的斧头攻击拦路者，先给检定计划，等我确认。")
        self.ready(public);state=self.state(sid)
        require(state["exchange"]["attacker"]=="0" and state["exchange"]["attack_binding"]["skill_key"]=="axe","Active attack selected wrong skill")
        require(public["confirmation"] and public["confirmation"]["target"]==20,"Active axe attack threshold not20")
        public,_=self.confirm(client,public);self.ready(public)
        for _ in range(4):
            if not public["confirmation"]:break
            public,_=self.confirm(client,public);self.ready(public)
        require(self.combat.engine.decision(self.state(sid))["controller"]=="player","NPC work left unfinished")
        self.case["actual_rolls"]=len(self.state(sid)["rolls"])
    def first_aid(self):
        client,sid,public=self.new()
        version,state=self.combat.store.state(sid)
        state["actors"]["0"]["hp"]=8
        state["history"].append({"role":"keeper","text":"本测试开始前，林岚手臂已有轻伤，仍清醒且能行动。"})
        self.combat.store.save(sid,version,state)
        public=client.get("/api/state").json()
        public,_=self.send(client,public,message="我先处理自己手臂的伤口，给自己做急救。先准备急救检定，等我确认，不要替我掷骰或直接恢复。")
        self.ready(public)
        require(public["confirmation"] and public["confirmation"]["kind"]=="first_aid" and not public["rolls"],"First aid not awaiting confirmation")
        public,confirm=self.confirm(client,public);self.ready(public)
        require(8<=self.state(sid)["actors"]["0"]["hp"]<=9,"First aid applied unexpected HP change")
        self.replay(client,"/api/confirm",confirm,public,sid)
    def close(self):
        for client in self.clients:client.close()
        self.server.should_exit=True;self.thread.join(timeout=10)
        self.report["temporary_server_closed"]=not self.thread.is_alive()
        require(all(sha256((ROOT/p).read_bytes()).hexdigest()==v for p,v in self.before.items()),"Runtime source changed")
        self.report["runtime_sources_unchanged"]=True
        tools={}
        for row in self.report["provider_requests"]:
            for call in row.get("tool_calls",[]):tools[call["name"]]=tools.get(call["name"],0)+1
        self.report["tool_counts"]=tools
        self.report["usage"]={key:sum(row.get(key) or 0 for row in self.report["provider_requests"]) for key in ("input_tokens","output_tokens")}
        self.report["cache"]={key:sum(row.get("cache",{}).get(key) or 0 for row in self.report["provider_requests"]) for key in ("prompt_cache_hit_tokens","prompt_cache_miss_tokens")}
        self.report["cache_observed_requests"]=sum(bool(row.get("cache")) for row in self.report["provider_requests"])
        rejects=[]
        with self.combat.store.connection() as db:
            for row in db.execute("SELECT value FROM evidence WHERE slot LIKE 'tool_%'"):
                value=json.loads(row["value"])
                if value.get("status")=="rejected":rejects.append(value)
        self.report["tool_rejections"]=rejects
        self.report["summary"]={"passed":sum(c.get("passed",False) for c in self.report["cases"]),
                                "failed":sum(not c.get("passed",False) for c in self.report["cases"]),
                                "provider_requests":self.count(),"injected_failures":self.report["injected_pre_send_failures"]}
        self.flush()

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--port",type=int,default=15831)
    parser.add_argument("--max-model-requests",type=int,default=48)
    parser.add_argument("--cases",choices=("all","equipment","equipment_steps"),default="all")
    args=parser.parse_args()
    suite=Suite(args.port,args.max_model_requests)
    try:
        suite.http_boundaries()
        for name,fn in (("Q01_readonly_rule_question",suite.rules_question),
                        ("E01_acquire_equip_drop_retake",suite.equipment),
                        ("G01_check_modify_confirm_resume",suite.general_and_resume),
                        ("T01_free_cover",suite.free_cover),
                        ("C01_complete_action",suite.complete_action),
                        ("A01_melee_response_and_active_attack",suite.melee_round),
                        ("M01_first_aid",suite.first_aid),
                        ("E02_separate_drop_and_retake",suite.equipment_steps)):
            if args.cases=="equipment" and not name.startswith("E01"):continue
            if args.cases=="equipment_steps" and not name.startswith("E02"):continue
            if suite.count()>=suite.budget or suite.transport_errors>=2:
                suite.report["stopped_reason"]="request_budget" if suite.count()>=suite.budget else "repeated_transport_failure"
                break
            suite.run_case(name,fn)
    finally:suite.close()
    print(json.dumps({"folder":str(suite.folder),**suite.report["summary"],"tool_counts":suite.report["tool_counts"],
                      "usage":suite.report["usage"],"cache":suite.report["cache"]},ensure_ascii=False),flush=True)
    return 0 if suite.report["summary"]["failed"]==0 and len(suite.report["cases"])==(9 if args.cases=="all" else 2) else 1

if __name__=="__main__":raise SystemExit(main())
