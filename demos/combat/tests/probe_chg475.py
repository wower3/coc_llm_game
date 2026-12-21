"""Offline CHG474 fixture check. No live model, game room or changes to the source DB."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from demos.combat.src import setup
from demos.combat.src.engine import Engine
from demos.combat.src.flow import Flow
from demos.combat.src.storage import Store
from demos.combat.tests.live_chg474 import scene


def check(run):
    with closing(sqlite3.connect((run / "trace.db").resolve().as_uri() + "?mode=ro", uri=True)) as db:
        (row,) = db.execute("SELECT payload FROM sessions").fetchall()
    saved = json.loads(row[0])
    assert Engine.decision(saved)["kind"] == "ended" and not saved["work"]
    assert not saved["medical_due"] and not saved["exchange"]
    assert not any(v["active"] for v in saved["effects"].values())
    assert saved["location"] == "剧院侧台" and not saved["objects"]
    assert all(w["profile_ref"] == "unarmed" for w in saved["weapons"].values())

    # This fixture has six unique names. Production needs upstream identity bindings.
    roster = scene().people
    last = {a["name"]: a for a in saved["actors"].values()}
    assert len(last) == len(roster) == 6 and set(last) == {p.name for p in roster}
    assert [(p.name,p.hp,last[p.name]["hp"]) for p in roster if p.hp != last[p.name]["hp"]] == [("阿洛",16,13)]
    # Model a new, explicitly selected exercise. No prior attacks, orders or clocks carry over.
    people = []
    participants = []
    for p in roster[:1] + roster[2:] + roster[1:2]:
        actor = last[p.name]
        fields = {k:actor[k] for k in ("hp","max_hp","status","major_wound")}
        people.append(setup.Person.model_validate({**p.model_dump(), **fields}))
        participants.append(setup.Participant(name=p.name,side=actor["side"]))
    packet = setup.Story(location=saved["location"],scene_text="两队回到剧院侧台。",
        facts="上一场演练已经收工。双方休息后约好重新演练，期间没有治疗。",
        reply="两队在侧台重新站好。",player_message="我准备好再来一场。",people=people)
    plan = setup.Setup(scene=packet.scene_text,participants=participants,skills=[],equipment_types=[])
    with TemporaryDirectory() as temp:
        engine = Engine(Store(Path(temp)/"probe.db"),Flow())
        for seed in ("first", "repeat"):
            new = setup.build(engine,packet,plan,"rules",seed)
            assert new["flow"]["G"]["round"] == 1
            assert not any(new[k] for k in ("rolls","effects","work","steps","exchange","resolution","events"))
            assert new["history"] == [{"role":"keeper","text":packet.reply}]
            assert new["actors"]["3"]["name"] != saved["actors"]["3"]["name"]
            for actor in new["actors"].values():
                old = last[actor["name"]]
                assert all(actor[k] == old[k] for k in
                           ("hp","max_hp","status","major_wound","str","dex","con","siz","skills"))
    print("Two independent setups with reordered participants passed. Six cards preserved, HP 13/16.")


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("run",type=Path)
    check(parser.parse_args().run)
