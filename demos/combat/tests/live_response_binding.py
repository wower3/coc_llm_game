"""CHG391 opt-in HTTP and actual model tests with fresh, isolated sessions."""
import argparse
from hashlib import sha256
from demos.combat.tests.live_native_api import ROOT, Suite, require

BASE = ROOT / "demos/combat"
TOOL = "respond_to_attack"


def send(s, c, sid, prior, **args):
    pub, req = s.send(c, prior, **args)
    s.ready(pub)
    s.replay(c, s.case["steps"][-1]["route"], req, pub, sid)
    return pub


def check_plan(s, sid, pub, expected=None, exchange_id=None):
    state = s.state(sid)
    ex = state["exchange"]
    card = pub["confirmation"]
    require(card and card["kind"] == "exchange_check", "no exchange confirmation")
    require(len(state["steps"]) == 1 and state["steps"][0]["id"] == card["ref"], "plan mismatch")
    require(state["steps"][0]["exchange_ref"] == ex["id"], "wrong exchange")
    require(ex["response"] in ("dodge", "fight_back"), "missing response")
    if expected:
        require(ex["response"] == expected, "choice changed")
    if exchange_id:
        require(ex["id"] == exchange_id, "changed exchange")
    require(not pub["rolls"], "premature rolls")
    s.case.setdefault("bindings", []).append([ex["attacker"], ex["defender"], ex["response"]])
    return ex["id"]


def player(s):
    c, sid, start = s.new(opening="defend", loadout="club")
    original = s.state(sid)["exchange"]["id"]
    pub = send(s, c, sid, start, message="我先闪开！")
    check_plan(s, sid, pub, "dodge", original)
    previous_card = pub["confirmation"]["ref"]
    pub = send(s, c, sid, pub, action="modify", confirmation_ref=previous_card)
    require(s.state(sid)["exchange"]["response"] is None, "cancel still has a response")
    pub = send(s, c, sid, pub, action="fight_back")
    check_plan(s, sid, pub, "fight_back", original)
    require(pub["confirmation"]["ref"] != previous_card, "reused card")
    calls = s.count()
    resp = c.post("/api/confirm", json={"command_id":"old_card","action":"confirm",
        "expected_version":pub["version"],"confirmation_ref":previous_card})
    require(resp.status_code == 409 and s.count()==calls and c.get("/api/state").json()==pub, "stale card accepted")
    pub = send(s, c, sid, pub, action="confirm", confirmation_ref=pub["confirmation"]["ref"])
    require(len(pub["rolls"])>=2, "missing actual rolls")


def director(s, squad=False):
    c, sid, start = s.new(scenario="squad" if squad else "duel",loadout="club")
    target = start["targets"][-1]["ref"]
    if squad:
        s.interrupt_tool = "declare_melee_attack"
        pub, _ = s.send(c, start, action="attack", target_ref=target)
        require(pub["paused"], "expected simulated disconnect")
        snapshot = s.state(sid)["work"]["presented_decision"]
        require(snapshot["kind"]=="response" and snapshot["actor_ref"]==target, "wrong pending actor")
        pub = send(s, c, sid, pub, action="continue",work_ref=pub["work_ref"])
        check_plan(s, sid, pub, exchange_id=snapshot["ref"])
    else:
        pub = send(s, c, sid, start, action="attack",target_ref=target)
        first = check_plan(s, sid, pub)
        pub = send(s, c, sid, pub, action="modify", confirmation_ref=pub["confirmation"]["ref"])
        pub = send(s, c, sid, pub, action="attack",target_ref=target)
        require(first!=check_plan(s, sid, pub), "new declaration reused first exchange")
    require(s.state(sid)["exchange"]["defender"]==target,"response from wrong actor")


def run(s, fn):
    fn(s)
    responses = [call["arguments"] for req in s.report["provider_requests"][s.case["provider_start"]:]
                 for call in req.get("tool_calls",[]) if call["name"]==TOOL]
    require(len(responses)>=len(s.case["bindings"]), "no native response")
    require(all("respond_to" not in args for args in responses), "director supplied an exchange ID")


if __name__=="__main__":
    cases={"player":player,"director":director,"squad":lambda s: director(s,True)}
    parser=argparse.ArgumentParser()
    parser.add_argument("--budget",type=int,required=True)
    parser.add_argument("cases",nargs="+",choices=cases)
    opts=parser.parse_args()
    s=Suite(15831,opts.budget,task="CHG391",require_active_match=False)
    s.before={p.relative_to(ROOT).as_posix():sha256(p.read_bytes()).hexdigest() for loc in ("src","prompts","fixtures","package.json")
              for p in ([BASE/loc] if (BASE/loc).is_file() else (BASE/loc).rglob("*")) if p.is_file() and "__pycache__" not in p.parts}
    print(s.folder.name,flush=True)
    try:
        for key in opts.cases:
            if s.transport_errors or s.count()>=s.budget:
                break
            s.run_case(key,lambda:run(s,cases[key]))
    finally:
        s.close()
        print(s.report["summary"],s.report["usage"],"rejections",len(s.report["tool_rejections"]))
    if len(s.report["cases"])!=len(opts.cases) or s.report["summary"]["failed"]:
        raise SystemExit(1)
