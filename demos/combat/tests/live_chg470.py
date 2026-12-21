"""Only --live runs a new, isolated 0.16.2 campaign. Use the CHG463 input protocol."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import argparse

from demos.combat.tests import live_chg463 as driver
from demos.combat.tests.live_chg465 import scenario
from demos.combat.src.contracts import VERSION

ROOT=Path(__file__).resolve().parents[1]/"results/local/CHG470"

from demos.combat.tests.live_chg466 import packet as previous_packet

def packet(code):
    # Use two additional starts for mutually exclusive player responses.
    return scenario("F") if code in ("E", "F") else previous_packet(code)

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--live",action="store_true",required=True)
    parser.add_argument("--cases",default="ABCDEF")
    args=parser.parse_args()
    assert VERSION=="combat-demo-0.16.2" and set(args.cases)<=set("ABCDEF")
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
