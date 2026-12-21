"""Only --live runs a new, isolated 0.16.0 campaign. Use the CHG463 input protocol."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import argparse

from demos.combat.tests import live_chg463 as driver
from demos.combat.tests.live_chg465 import scenario
from demos.combat.src.contracts import VERSION

ROOT=Path(__file__).resolve().parents[1]/"results/local/CHG466"

def packet(code):
    if code=="A":
        return scenario("C")
    if code=="B":
        return scenario("G")
    if code=="C":
        return scenario("E")
    if code=="D":
        return scenario("D")
    if code=="L":
        return driver.setup.Story(location="旧剧院排练厅",
            scene_text="台上有两把椅子、两道布景帘和白线圈起来的表演区。裁判在台下计时。红手帕是唯一的道具。",
            people=[driver.person("林岚",80,"剧社临时代演，和对手同时开始。",skill=62),
                    driver.person("许清",60,"剧社演员，想在终场铃响时拿着手帕。会争抢、周旋、虚晃或等待时机。",["红手帕"],60)],
            facts="两人在参加一场十五轮的即兴表演赛。双方只许非伤害性的争夺、躲闪、掩护、谈判或佯动，每轮各有一次表演机会。红手帕开场在许清手里。换手或暂时停下都不结束比赛。第三轮末换成蓝光，第八轮末灯光恢复，只有第十五轮末裁判敲终场铃后才结束，届时手持红手帕的人获胜，无人持有就平局。双方始终留在表演区，彼此看得见，均已做好准备，第一轮尚未开始。",
            reply="报幕员念完了规则，台下静了。许清捏着红手帕站在白线里，冲你扬了扬眉毛。",
            player_message="我向许清点头致意，准备和她演完这出戏。")
    raise ValueError(code)

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--live",action="store_true",required=True)
    parser.add_argument("--cases",default="LABCD")
    args=parser.parse_args()
    assert VERSION=="combat-demo-0.16.0" and set(args.cases)<=set("LABCD")
    path=ROOT/datetime.now().strftime("%Y%m%d_%H%M%S")
    path.mkdir(parents=True)
    print(path.name,flush=True)
    original=driver.story
    packets={c:packet(c) for c in args.cases}
    driver.story=packets.__getitem__
    try:
        with ThreadPoolExecutor(4) as pool:
            jobs=[pool.submit(driver.run,path,c) for c in args.cases]
            for job in jobs:job.result()
    finally:
        driver.story=original
