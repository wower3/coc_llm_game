"""D-006 lists the frozen plan by default; execution is explicitly bounded."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from evals.investigation_orders.runner import plan, run_actual


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute',action='store_true')
    parser.add_argument('--run-id')
    parser.add_argument('--followup-of', help='previous run whose reservations still count toward this suite')
    parser.add_argument('--additional-pair', action='store_true',
        help='use the next separately registered paired budget, retaining historical reservations')
    args=parser.parse_args(argv)
    if not args.execute:
        print(json.dumps(plan(),ensure_ascii=False));return 0
    if not args.run_id:
        parser.error('--execute requires --run-id')
    try:
        from src_test.config.settings import load_settings
        settings=load_settings()
        for config in (settings.director,settings.review,settings.narration):
            config.require_connection()
        _,result=run_actual(settings,args.run_id,followup_of=args.followup_of,additional_pair=args.additional_pair)
    except Exception as error:
        print(json.dumps({'status':'execution_rejected','error_type':type(error).__name__}));return 1
    print(json.dumps({'status':result['status'],'external_precharges':result['external_precharges'],
        'mode_precharges':result['mode_precharges'],'samples':len(result['samples']),
        'semantic_review':'pending','actual_human_or_browser_delivery':False}))
    return 0


if __name__=='__main__':raise SystemExit(main())
