"""Explicit bounded A-006 model evaluation; default only lists the plan."""

import argparse
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

from evals.progress_alignment.runner import load_registry,run_evaluation
from src_test.config.settings import load_settings


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute",action="store_true")
    parser.add_argument("--run-id")
    parser.add_argument("--case",action="append",dest="case_ids")
    parser.add_argument("--workers",type=int,default=3)
    args=parser.parse_args(argv)
    if not args.execute:
        registry=load_registry()
        print(json.dumps({"suite_version":registry["suite_version"],"case_ids":[c["id"] for c in registry["cases"]],
            "repetitions":registry["repetitions"],"global_call_limit":registry["global_call_limit"],"model_called":False}))
        return 0
    if not args.run_id:parser.error("--execute requires an explicit --run-id")
    settings=load_settings().director
    settings.require_connection()
    try:
        directory,manifest=run_evaluation(settings,args.run_id,selected_ids=args.case_ids,workers=args.workers)
    except (ValueError,FileExistsError):
        print(json.dumps({"status":"configuration_or_existing_run_rejected","model_called":False}))
        return 2
    print(json.dumps({"status":manifest["status"],"samples":len(manifest["results"]),
        "actual_model_precharges":manifest["actual_model_precharges"],"private_directory":str(directory),
        "semantic_review":"pending"}))
    return 0


if __name__=="__main__":raise SystemExit(main())
