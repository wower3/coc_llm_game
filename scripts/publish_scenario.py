"""Build confirmed snapshots or explicitly import them into a selected database."""

import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

from src_test.config.settings import load_settings
from src_test.domain.game.access import Principal
from src_test.domain.scenario.releases import ConfirmedScenario
from src_test.infrastructure.content.confirmed_scenario import load_confirmed_scenario, save_confirmed_bundle
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.service.scenario_service import ScenarioService


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest="command",required=True)
    build=commands.add_parser("bundle")
    build.add_argument("--review-manifest",type=Path,required=True)
    build.add_argument("--confirmation",type=Path,required=True)
    build.add_argument("--source-root",type=Path,required=True)
    build.add_argument("--output",type=Path,required=True)
    publish=commands.add_parser("import")
    publish.add_argument("--bundle",type=Path,required=True)
    publish.add_argument("--database",required=True)
    publish.add_argument("--owner-user-id",required=True)
    publish.add_argument("--table-prefix",default="coc_")
    publish.add_argument("--apply",action="store_true",help="Import into DB; default only validates the bundle")
    args=parser.parse_args()
    try:
        if args.command=="bundle":
            bundle=load_confirmed_scenario(args.review_manifest,args.confirmation,source_root=args.source_root)
            save_confirmed_bundle(bundle,args.output)
        else:
            if args.bundle.stat().st_size>12000000:
                raise ValueError("confirmed bundle is too large")
            bundle=ConfirmedScenario.model_validate_json(args.bundle.read_text(encoding="utf-8-sig"))
            if args.apply:
                settings=load_settings()
                factory=mysql_connection_factory(replace(settings.database,database=args.database))
                namespace=RuntimeNamespace(args.table_prefix)
                service=ScenarioService(lambda:MySQLUnitOfWork(factory,namespace=namespace))
                result=service.import_confirmed(Principal(user_id=args.owner_user_id),bundle)
                print(result.model_dump_json())
                return 0
        print(json.dumps({"scenario_id":bundle.definition.scenario_id,"version":bundle.definition.version,
            "scope":bundle.confirmation.scope,"bundle_hash":bundle.bundle_hash,
            "confirmed":True,"database_mutated":False}))
        return 0
    except Exception as error:
        print(json.dumps({"error_type":type(error).__name__,"release_completed":False}))
        return 1


if __name__=="__main__":
    raise SystemExit(main())
