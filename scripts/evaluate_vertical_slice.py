"""C-009 plan by default; actual configured model calls require an explicit run."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from evals.vertical_slice.runner import plan, run_actual


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute",action="store_true")
    parser.add_argument("--run-id")
    args = parser.parse_args(argv)
    if not args.execute:
        print(json.dumps(plan(),ensure_ascii=False))
        return 0
    if not args.run_id:
        parser.error("--execute requires --run-id")
    try:
        from src_test.config.settings import load_settings
        settings = load_settings()
        for config in (settings.director,settings.review,settings.narration):
            (config or settings.director).require_connection()
        directory,manifest = run_actual(settings,args.run_id)
    except Exception as error:
        print(json.dumps({"status":"execution_rejected","error_type":type(error).__name__}))
        return 1
    print(json.dumps({"status":manifest["status"],"external_precharges":manifest["external_precharges"],
        "trajectories":manifest["trajectories"],"semantic_review":"pending","actual_delivery":False},ensure_ascii=False))
    return 0 if manifest["status"]=="observed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
