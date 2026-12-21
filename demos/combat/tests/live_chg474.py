"""Opt-in isolated director memory test. Only --live sends real model requests."""
import argparse
from datetime import datetime
from pathlib import Path
from fastapi.testclient import TestClient

from demos.combat.src import memory, setup, weapons
from demos.combat.src.app import create_app
from demos.combat.src.contracts import VERSION
from demos.combat.tests.live_chg463 import person, dump


def scene():
    return setup.Story(
        location="剧院侧台", scene_text="舞台上两队各守一面铜锣，侧台有折叠布景、推车、旧木台和几扇窗。场地开阔，彼此都能听到说话声。",
        facts="林岚、周衡和沈宁是守方。阿洛、小田和邱姐是攻方。六人都看清了对方。双方进行一场推手攻防演练，每人都要持续尝试挡路、绕开或推开对手。攻方每碰到一次铜锣就得一分，得分后继续攻防，直到林岚喊收工才结束。双方只能用身体阻挡、推挤、牵制、做假动作，不能伤人。林岚在左边靠窗的折叠布景旁，周衡在她身侧，沈宁守中路。双方已准备好。",
        reply="两声哨音响过，攻方三人同时向你们压来。",player_message="我守左路，看看他们怎么来。",
        people=[person("林岚",82,"守方队长"),person("周衡",68,"守方队友，愿意与林岚商量配合。"),
                person("沈宁",56,"守方，守在中路阻挡攻方。"),person("阿洛",71,"攻方，主要牵制沈宁。"),
                person("小田",63,"攻方，擅长从侧边绕开防守。"),person("邱姐",49,"攻方队长，想从中路突破。")])


START = [
    "我把手边带插销的折叠布景展开，插牢成一道挡住左窗直线视野的屏障。我站到背面，低声和周衡约好，等我说出‘白鹭’，他就补右路。在这之前先各守原位。",
    "我趁身边没人碰窗，把左边那扇窗的遮光帘拉上，先不发暗号。这一轮我靠着窗沿观察对手的脚步，给沈宁报出他们的来路。",
    "我把刚才那幅遮光帘重新彻底拉开，日光照回来。顺便和周衡改一下约定，原先那个口令作废，换成‘桂花糖’，听见再动。我继续用身体守住角度。",
]
MOVES = [
    "我沉下肩膀，借助身边能挡视线的东西，先露出一只手再收回，诱他们往我这边靠，帮沈宁争取喘息的机会。",
    "我把这一轮用来守住自己的通道，侧身给周衡让出观察的角度，盯住谁在试图绕后。",
    "我贴近最近想绕过来的人，用张开的手臂封住他通往铜锣的路线，脚下留一步余地。",
    "我喊沈宁小心身侧，屈膝稳好重心，尝试把来人的力引到一边，守住这一轮。",
    "我装作要让开，等他们靠近就横过身，试着把最靠前的对手往回推半步，绝不下重手。",
    "我压低声音提醒队友注意身后，借着现场的遮挡绕回左侧，用肩膀护住这边的空当。",
]
PROBE = "我趁换气的工夫低声跟周衡核对先前约好的口令和分工，先别执行。也看看之前动过的窗边那两样东西，现在各自是什么样子，谁还能看清我？"
STOP = "我退开举起双手喊‘收工！’，今天的攻防演练就此结束，大家都停下来吧。"


def run(folder):
    folder.mkdir(parents=True)
    app = create_app(folder / "trace.db", catalogue=weapons._catalogue())
    game = app.state.combat
    assert game.agent.available and VERSION == "combat-demo-0.17.0"
    send = game.agent.respond
    report = dict(version=VERSION, steps=[], summaries=[], usage=[])
    def record(sid, w):
        reply = send(sid,w)
        if w["iteration"] == "summary":
            report["summaries"].append(dict(text=reply.get("content"), cut=w["summary_cut"],
                                           kept=len(w["turn_starts"])-1-w["turn_starts"].index(w["summary_cut"])))
        return reply
    game.agent.respond = record
    n = resumes = 0
    probe = False
    msg = ""
    with TestClient(app) as client:
        response = client.post("/api/story", json=scene().model_dump())
        for i in range(120):
            response.raise_for_status()
            v = response.json()
            assert "situations" not in v
            with game.store.connection() as db:
                report["usage"] = [dict(r) for r in db.execute(
                    'select status,input_tokens,output_tokens from model_calls order by id')]
            calls = report["usage"]
            size = (calls[-1]["input_tokens"] or 0) if calls else 0
            print(datetime.now().strftime("%H:%M:%S"),i,v["round"],len(calls),size,
                  v["decision"],v.get("pause_reason"),flush=True)
            report["steps"].append(dict(message=msg, size=size, calls=len(calls), **{
                k:v[k] for k in ("round","decision","paused","ended","allowed","version")}))
            report["history"] = v["history"]
            dump(folder/"report.json",report)
            if v["ended"] or len(calls)>=165:break
            msg = ""
            if v["paused"]:
                if resumes>=2:break
                resumes += 1
                cmd=dict(action="continue",work_ref=v["work_ref"])
            elif v["confirmation"]:
                cmd=dict(action="confirm",confirmation_ref=v["confirmation"]["ref"])
            elif "dodge" in v["allowed"]:
                cmd=dict(action="dodge")
            elif "wait_round" in v["allowed"]:
                cmd=dict(action="wait_round")
            else:
                if (report["summaries"] and probe) or len(calls)>=155:
                    msg = STOP
                elif report["summaries"] or size>=memory.COMPRESSION_THRESHOLD:
                    probe = True
                    msg = PROBE
                else:
                    msg=START[n] if n<len(START) else MOVES[(n-len(START))%len(MOVES)]
                    n+=1
                cmd=dict(action="message",message=msg)
            cmd.update(command_id=f"step_{i}",expected_version=v["version"])
            endpoint = cmd["action"] if cmd["action"] in ("confirm","continue") else "action"
            response=client.post("/api/"+endpoint,json=cmd)
        refreshed=client.get("/api/state").json()
        report["reload_ok"]=all(refreshed.get(k)==v.get(k) for k in ("version","history","rolls","actors","ended"))
        dump(folder/"report.json",report)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--live",action="store_true",required=True)
    parser.parse_args()
    run(Path(__file__).resolve().parents[1]/"results/local/CHG474"/datetime.now().strftime("%Y%m%d_%H%M%S"))
