"""Operator-only finite worker; importing or viewing a plan performs no I/O."""

import argparse
import json
from uuid import uuid4


def main(argv=None):
    parser = argparse.ArgumentParser(description="显式运行正式导演 / 叙述任务，不执行消息投递")
    parser.add_argument("--execute", action="store_true", help="实际处理任务；省略时只显示计划")
    parser.add_argument("--database", help="必须与当前配置的数据库一致")
    parser.add_argument("--max-jobs", type=int, default=1, help="本次最多处理任务数，1—100")
    args = parser.parse_args(argv)
    if not 1 <= args.max_jobs <= 100:
        parser.error("max-jobs 必须在 1—100 之间")
    if not args.execute:
        print(json.dumps({"mode":"plan", "max_jobs":args.max_jobs,
            "handlers":["director", "narration"], "publication":False}))
        return 0
    if not args.database:
        parser.error("实际执行须明确提供 --database")
    try:
        from src_test.adapter.runtime_services import assemble_harness, runtime_work_factory
        from src_test.config.settings import load_settings
        settings = load_settings()
        if settings.database.database != args.database:
            raise ValueError("database mismatch")
        required_models=[settings.director,settings.review or settings.director]
        if settings.narration_render_mode=='model_rewrite':required_models.append(settings.narration or settings.director)
        for model in required_models:
            model.require_connection()
        harness = assemble_harness(runtime_work_factory(), settings)
        executor = harness.executor(worker_id="runtime-"+uuid4().hex)
        count = 0
        try:
            for _ in range(args.max_jobs):
                if not executor.run_once():
                    break
                count += 1
        finally:
            executor.close()
        print(json.dumps({"mode":"executed", "processed":count, "publication":False}))
        return 0
    except Exception:
        print(json.dumps({"error":"worker_unavailable"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
