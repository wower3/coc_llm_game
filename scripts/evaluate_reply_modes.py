"""C-012: plan by default; explicit run tests disabled and provider-default modes."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from evals.reply_modes.runner import plan, run_actual


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute",action="store_true")
    parser.add_argument("--run-id")
    parser.add_argument("--followup-of",help="固定接口修订后的同额两组复验，仅可使用原运行剩余额度一次")
    args=parser.parse_args(argv)
    if not args.execute:
        print(json.dumps(plan(args.followup_of),ensure_ascii=False));return 0
    if not args.run_id:
        parser.error("--execute requires --run-id")
    try:
        from src_test.config.settings import load_settings
        settings=load_settings()
        for config in (settings.director,settings.review,settings.narration):
            (config or settings.director).require_connection()
        directory,result=run_actual(settings,args.run_id,followup_of=args.followup_of)
    except Exception as error:
        print(json.dumps({"status":"execution_rejected","error_type":type(error).__name__}));return 1
    print(json.dumps({"status":result["status"],"mode_precharges":result["mode_precharges"],
        "samples":[{"mode":sample["mode"],"case":sample["trajectory_id"],"status":sample["status"],
                    "step_statuses":[step["status"] for step in sample.get("result",{}).get("steps",[])]}
                   for sample in result["samples"]],"semantic_review":"pending","actual_delivery":False},ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
