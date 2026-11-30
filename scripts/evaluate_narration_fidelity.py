"""C-014: plan by default; explicitly bounded text-faithfulness evaluation."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from evals.narration_fidelity.runner import plan,run_actual


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute',action='store_true');parser.add_argument('--run-id')
    args=parser.parse_args(argv)
    if not args.execute:print(json.dumps(plan(),ensure_ascii=False));return 0
    if not args.run_id:parser.error('--execute requires --run-id')
    try:
        from src_test.config.settings import load_settings
        settings=load_settings()
        for c in (settings.narration,settings.review):(c or settings.director).require_connection()
        _,result=run_actual(settings,args.run_id)
    except Exception as error:print(json.dumps({'status':'rejected','error_type':type(error).__name__}));return 1
    print(json.dumps({'status':result['status'],'external_precharges':result['external_precharges'],
        'mode_precharges':result['mode_precharges'],'semantic_review':'pending','actual_delivery':False}));return 0


if __name__=='__main__':raise SystemExit(main())
