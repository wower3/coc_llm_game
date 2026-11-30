"""Compare same-version public-check recovery on real DeepSeek requests."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from evals.progress_alignment.runner import CallBudget, PRIVATE_ROOT, write_json
from evals.reply_modes.runner import MODES, ModeBudget
from src_test.config.settings import load_settings
from src_test.domain.scenario.preparation import digest
from src_test.service.harness.input_sections import CHECKS_HEADING
from tests.fakes_runtime import MemoryDatabase

from .runner import evaluation_mode_settings, run_journey
from .tool_cache import MeteredModel


ARMS = ("rebuild", "reuse")
ACTION = "我留在墓地入口，想仔细查看附近地面有什么痕迹。请先向我确认一次普通侦查明骰，等我同意后才掷。本轮只做这一次检定。"
GUIDE = ("这组程序验收针对一次普通侦查明骰。玩家明确要求时调用 check 向玩家确认，随后依据实际结果回应，"
         "用 propose_turn 提交已发生的规则结果与正文。")
RESULT_ACTION = ("我仍留在墓地入口。先请我确认一次普通侦查明骰。本轮只告诉我实际骰点和成败，"
                 "我先不移动，也先不根据骰点继续调查。")
RESULT_GUIDE = ("用 check 发起普通侦查明骰。确认后只报告实际骰点与成败，不推断地面痕迹。"
                "在 propose_turn 中为检定写一条 rule_result，evidence 用回包里的 check_id，正文可只报告同一个结果。")
LOOKUP_GUIDE = ("补查前先明确哪项事实会改变本轮裁定。首包或已读材料能回答时直接使用。"
                "find_scenario 的目录模式按标题和索引定位，字面查原文时给 document 和 text。"
                "目录找不到具体细节时，可读已定位的相关摘录；原文仍无依据时，在已知范围内承接行动，并保留不确定性。")
SAMPLE_LIMIT = 10
READ_TOOLS = frozenset({
    "find_scenario", "read_scenario", "runtime_history", "runtime_knowledge", "read_record", "skill",
    "read_skill_reference", "scenario_index", "scenario_definition", "scenario_overview", "scenario_excerpt",
    "source_range", "source_search", "runtime_record", "run_script",
})


class MeasuredReads(MeteredModel):
    """Count exact repeated read requests while keeping argument values out of the report."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seen_queries = set()
        self.reads = Counter()
        self.repeat_reads = Counter()

    def respond(self, messages, tools):
        reply = super().respond(messages, tools)
        for call in reply.tool_calls:
            if call.name in READ_TOOLS:
                self.reads[call.name] += 1
                key = (call.name, digest(call.arguments))
                if key in self.seen_queries:
                    self.repeat_reads[call.name] += 1
                self.seen_queries.add(key)
        return reply


class MeasuredDirector(MeasuredReads):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.last_asked = None
        self.confirmation_requests = []

    def respond(self, messages, tools):
        pending = self.last_asked
        self.last_asked = None
        prior_call_count = len(self.calls)
        try:
            reply = super().respond(messages, tools)
            self.last_asked = next((call.id for call in reply.tool_calls if call.name == "check"), None)
            return reply
        finally:
            if pending is not None and len(self.calls) > prior_call_count:
                last = messages[-1]
                if last["role"] == "tool" and last.get("tool_call_id") == pending:
                    result = json.loads(last["content"]).get("result", {})
                    if "check_id" in result or result.get("status") == "cancelled":
                        self.confirmation_requests.append(self.calls[-1]["reservation"])
                elif len(messages) >= 2:
                    content = messages[1]["content"]
                    if (re.search(r'"current_calculations_pending_settlement":\[\{', content)
                            or f"\n{CHECKS_HEADING}\n[check-" in content):
                        self.confirmation_requests.append(self.calls[-1]["reservation"])


def observe(settings, label, arm, budget, *, result_only, director_version, lookup_guide=False, native_prompt=False,
            capture_directory=None):
    guide = "" if native_prompt else RESULT_GUIDE if result_only else GUIDE
    if lookup_guide:
        guide += "\n" + LOOKUP_GUIDE
    director = MeasuredDirector(settings.director, label + "_director", budget, isolate=True,
                                guide=guide, capture_path=capture_directory / f"{label}_director.json"
                                if capture_directory is not None else None)
    reviewer = MeasuredReads(settings.review, label + "_review", budget, isolate=True,
                             capture_path=capture_directory / f"{label}_review.json"
                             if capture_directory is not None else None)
    db = MemoryDatabase()
    result = {"arm": arm, "status": "interrupted", "calls_by_role": {
        "director": director.calls, "review": reviewer.calls}}
    public_rolls = {}

    def count_rolls(_name, row):
        if "view" in row:
            public_rolls["count"] = len(row["view"].get("public_rolls", ()))

    try:
        result["journey"] = run_journey(db.work, settings, {"id": "cache_confirmation", "actions": ["inspect"]},
            lambda *_: (director, reviewer, reviewer, reviewer), director_semantic_version=director_version,
            capture_timings=True, confirmation_decision="confirm", confirmation_limit=1, save=count_rolls,
            action_messages={"inspect": RESULT_ACTION if result_only else ACTION},
            reuse_confirmation_prefix=(arm == "reuse"))
        result["status"] = "observed"
    except Exception as error:
        result["error_type"] = type(error).__name__
    finally:
        runs = [row.payload for row in db.data["states"].values() if row.namespace == "director"]
        result["public_roll_count"] = public_rolls.get("count")
        result["resume_trace"] = [trace["code"] for run in runs for trace in run.get("trace", ())
                                  if trace["kind"] == "confirmation_resume"]
        result["confirmation_request_reservations"] = director.confirmation_requests
        result["terminal_codes"] = sorted({run["error_code"] for run in runs if run.get("error_code")})
        result["last_revision_categories"] = sorted({issue["category"] for run in runs
            for issue in (run.get("review_feedback") or {}).get("issues", ())})
        result["reads"] = {"director": dict(director.reads), "review": dict(reviewer.reads)}
        result["repeat_reads"] = {"director": dict(director.repeat_reads), "review": dict(reviewer.repeat_reads)}
        review_work = [run for run in runs if run.get("schema_version") == "semantic-review-1"]
        result["reviews"] = [{"verdict": row["result"]["verdict"],
                              "issue_categories": sorted({issue["category"] for issue in row["result"]["issues"]})}
                             for run in review_work for row in run["results"]]
        director.client.close()
        reviewer.client.close()
    return result


def run_comparison(settings, run_id, *, private_root=PRIVATE_ROOT, result_only=False, director_version=12,
                   lookup_guide=False, native_prompt=False, capture=False):
    if not re.fullmatch(r"d006_confirmation_cache_[a-z0-9_]{1,48}", run_id):
        raise ValueError("use an explicit d006_confirmation_cache_ run ID")
    configurations = {mode: evaluation_mode_settings(settings, mode) for mode in MODES}
    for config in configurations.values():
        for model in (config.director, config.review):
            model.require_connection()
            url = urlsplit(model.base_url)
            if (model.model != "deepseek-flash" or url.scheme != "https" or url.netloc != "api.deepseek.com"
                    or url.path not in ("", "/", "/v1", "/v1/")):
                raise ValueError("this comparison requires official DeepSeek Flash Chat Completions")
    directory = Path(private_root) / run_id
    directory.mkdir(parents=True, exist_ok=False)
    capture_directory = directory / "interactions" if capture else None
    if capture_directory is not None:
        capture_directory.mkdir()
    arms = ("reuse",) if lookup_guide or native_prompt else ARMS
    budget = CallBudget(len(MODES) * len(arms) * SAMPLE_LIMIT,
                        directory / "reservations.jsonl", timeout_seconds=900)

    def run_mode(mode):
        rows = []
        for arm in (arms[::-1] if mode == "disabled" else arms):
            label = mode + "_" + arm
            row = observe(configurations[mode], label, arm, ModeBudget(label, budget, SAMPLE_LIMIT),
                          result_only=result_only, director_version=director_version, lookup_guide=lookup_guide,
                          native_prompt=native_prompt, capture_directory=capture_directory)
            rows.append({"mode": mode, **row})
            write_json(directory / f"{label}.json", rows[-1])
        return rows

    with ThreadPoolExecutor(max_workers=len(MODES)) as workers:
        samples = [row for group in workers.map(run_mode, MODES) for row in group]
    result = {"status": "observed", "director_version": director_version, "result_only": result_only,
              "lookup_guide": lookup_guide, "native_prompt": native_prompt, "private_capture": capture,
              "request_limit": budget.limit,
              "external_precharges": budget.reserved, "samples": samples}
    write_json(directory / "summary.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--run-id")
    parser.add_argument("--director-version", type=int, choices=(12, 13, 14, 15, 16, 17), default=12)
    parser.add_argument("--result-only", action="store_true", help="report the check result without new scene facts")
    parser.add_argument("--lookup-guide", action="store_true",
                        help="evaluate shorter, evidence-directed lookup with prefix reuse")
    parser.add_argument("--native-prompt", action="store_true",
                        help="test one reuse run per mode with the assembled prompt and no evaluation guide")
    parser.add_argument("--capture", action="store_true", help="save private request and response evidence under .local")
    args = parser.parse_args()
    if args.lookup_guide and (args.director_version != 13 or args.result_only):
        parser.error("--lookup-guide requires the v13 observation case")
    if args.lookup_guide and args.native_prompt:
        parser.error("--lookup-guide and --native-prompt are mutually exclusive")
    if not args.execute:
        print(json.dumps({"modes": MODES, "arms": ("reuse",) if args.lookup_guide or args.native_prompt else ARMS,
                          "per_arm_request_limit": SAMPLE_LIMIT,
                          "director_version": args.director_version}))
        return
    if not args.run_id:
        parser.error("--execute requires --run-id")
    result = run_comparison(load_settings(), args.run_id, result_only=args.result_only,
                            director_version=args.director_version, lookup_guide=args.lookup_guide,
                            native_prompt=args.native_prompt, capture=args.capture)
    print(json.dumps({key: result[key] for key in ("status", "external_precharges")}))


if __name__ == "__main__":
    main()
