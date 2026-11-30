"""Explicit operator CLI: import, bounded model steps, status and exclusive export."""

import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src_test.config.settings import load_settings
from src_test.domain.game.access import Principal
from src_test.infrastructure.content.preparation_files import export_prepared_draft, load_preparation_request
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.infrastructure.llm.preparation_model import PreparationModel
from src_test.service.content_service import ContentService, PreparationExecutor


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True)
    parser.add_argument("--table-prefix", default="coc_")
    parser.add_argument("--owner-user-id", required=True, help="Trusted operator entry; HTTP uses authenticated identity")
    action = parser.add_subparsers(dest="action", required=True)
    create = action.add_parser("import")
    create.add_argument("--manifest", type=Path, required=True)
    create.add_argument("--source-root", type=Path, required=True)
    for name in ("status", "step", "export"):
        command = action.add_parser(name)
        command.add_argument("--task-id", required=True)
        if name == "step":
            command.add_argument("--max-steps", type=int, default=1)
        if name == "export":
            command.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "step" and not 1 <= args.max_steps <= 100:
            raise ValueError("invalid step budget")
        settings = load_settings()
        model = PreparationModel(settings.preparation or settings.director, max_calls=settings.preparation_max_calls, scene_mode=True)
        factory = mysql_connection_factory(replace(settings.database, database=args.database))
        namespace = RuntimeNamespace(args.table_prefix)
        def work():
            return MySQLUnitOfWork(factory, namespace=namespace)
        service = ContentService(work, model.profile)
        actor = Principal(user_id=args.owner_user_id)
        if args.action == "import":
            result = service.create(actor, load_preparation_request(args.manifest, source_root=args.source_root))
        else:
            result = service.get(actor, args.task_id)  # Check ownership before any model work.
            if args.action == "step":
                executor = PreparationExecutor(service, model)
                for _ in range(args.max_steps):
                    if not executor.run_once(task_id=args.task_id):
                        break
                result = service.get(actor, args.task_id)
            if args.action == "export":
                export_prepared_draft(service.draft(actor, args.task_id), service.sources(actor, args.task_id), directory=args.directory)
        print(result.model_dump_json())
        return 0
    except Exception as error:
        # No credentials, model responses, local paths or source material in CLI errors.
        print(json.dumps({"error_type": type(error).__name__, "preparation_completed": False}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
