"""Compare DeepSeek's cache with fixed and growing v10 tool declarations."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from evals.progress_alignment.runner import CallBudget, PRIVATE_ROOT, write_json
from evals.reply_modes.runner import MODES, ModeBudget
from src_test.config.settings import load_settings
from src_test.domain.scenario.preparation import digest
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
from src_test.service.harness.director_runner import DirectorRunner, encoded
from src_test.service.harness.model_messages import assistant_message, redact_messages
from src_test.service.harness.short_tools import LoadPackagedSkill, specs
from src_test.service.harness.skill_packages import atomic_skill_packages, load_skill_packages
from tests.fakes_runtime import MemoryDatabase

from .export_tool_catalog import SKILL_FILE, director_scope
from .runner import evaluation_mode_settings, run_journey


ARMS = ("fixed", "dynamic")
USAGE = ("prompt_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens", "completion_tokens")
WAIT_ACTION = "我在墓地入口原地等五分钟，看看守墓人会不会经过。等待的五分钟请计入本轮，然后告诉我从入口看到了什么。"
GUIDED_WAIT_ACTION = "我在墓地入口原地等五分钟。只记录这五分钟经过，我先不观察四周、不移动，也不与人交谈。"
GUIDE = ("本组验收明确要求处理真实经过的时间。记录等待时，先加载 scene-state，"
         "即使首包列出高级工具，也等 Skill 返回后再调用。用已读入场摘录支持原地等待的事实，"
         "把该事实和 prepare_time_advance 的返回引用放在同一提案。依据不足再查。")


class MeteredModel:
    """Use the production adapter with metrics and optional private evidence."""

    def __init__(self, settings, sample, budget, *, fixed_tools=None, isolate=False, guide="", capture_path=None):
        self.client = httpx.Client(timeout=settings.timeout_seconds, follow_redirects=False,
                                   event_hooks={"response": [self._measure]})
        self.delegate = CompatibleDirectorModel(settings, client=self.client)
        self.model, self.timeout_seconds = self.delegate.model, self.delegate.timeout_seconds
        self.configuration_hash = digest([self.delegate.configuration_hash, fixed_tools])
        self.sample, self.budget, self.fixed_tools = sample, budget, fixed_tools
        self.calls = []
        self.received = {}
        self.marker = "实验标记 " + uuid4().hex + "\n" if isolate else ""
        self.guide = guide
        self.capture_path = capture_path
        self.captures = []

    def _measure(self, response):
        self.received = {"http_status": response.status_code}
        if not response.is_success:
            return
        try:
            payload = response.read()
            usage = json.loads(payload).get("usage") or {}
            self.received.update({key: usage[key] for key in USAGE if type(usage.get(key)) is int})
        except (ValueError, AttributeError, httpx.HTTPError):
            return  # The production adapter handles protocol and transport errors.

    def respond(self, messages, tools):
        wire_tools = self.fixed_tools if self.fixed_tools is not None else tools
        if self.marker or self.guide:
            messages = [{**messages[0], "content": self.marker + messages[0]["content"] + "\n" + self.guide}, *messages[1:]]
        row = {"reservation": self.budget.reserve(self.sample, messages, wire_tools),
               "tools_hash": digest(wire_tools), "tool_count": len(wire_tools), "status": "reserved"}
        capture = None
        if self.capture_path is not None:
            capture = {"metrics": row, "messages": redact_messages(messages), "tools": wire_tools}
            self.captures.append(capture)
            write_json(self.capture_path, self.captures)
        rejections = []
        for message in reversed(messages):
            if message["role"] != "tool":
                break
            result = json.loads(message["content"])
            code = result.get("code") or result.get("status")
            if result.get("status") != "ok" and isinstance(code, str) and re.fullmatch(r"[a-z0-9_]{1,80}", code):
                rejections.append(code)
        if rejections:
            row["prior_tool_rejections"] = rejections[::-1]
        self.calls.append(row)
        self.received = {}
        started = monotonic()
        try:
            reply = self.delegate.respond(messages, wire_tools)
            active = {tool["name"] for tool in tools}
            row.update(status="returned", reasoning_tokens=reply.reasoning_tokens,
                       called_tools=[call.name for call in reply.tool_calls],
                       unavailable_calls=sum(call.name not in active for call in reply.tool_calls))
            if capture is not None:
                capture["reply"] = reply.model_dump(mode="json", exclude={"reasoning_content"})
            return reply
        except Exception as error:
            row.update(status="failed", error_type=type(error).__name__, error_code=getattr(error, "code", None))
            raise
        finally:
            row.update(self.received, elapsed_seconds=round(monotonic() - started, 3),
                       transport=self.delegate.last_transport_diagnostics)
            if capture is not None:
                write_json(self.capture_path, self.captures)


def model_scope():
    packages = atomic_skill_packages(load_skill_packages())
    return director_scope(SKILL_FILE.read_text(encoding="utf-8"), packages, atomic=True)


def probe_sample(settings, sample, arm, budget):
    scope = model_scope()
    first_tools = specs(scope.active)
    skill = scope.load(LoadPackagedSkill(name="scene-state"))
    next_tools = specs(scope.active)
    model = MeteredModel(settings.director, sample, budget)
    runner = DirectorRunner(None, model, semantic_view=True, semantic_version=10, enable_progress_skill=True)
    # A new early marker isolates the arms and repeats from one another, including old eval traffic.
    messages = [{"role": "system", "content": "实验标记 " + uuid4().hex + "\n" + runner.prompt},
                {"role": "user", "content": "同一回合的协议测试。调查员在入口等了五分钟。实际经过的时间将由事件 e1 支持。"
                 "先单独调用 load_skill，name 为 scene-state。收到 Skill 后只调用 prepare_time_advance，"
                 "使用 minutes=5 和 evidence=[\"e1\"]。"}]
    result = {"arm": arm, "status": "interrupted", "calls": model.calls}
    try:
        seed = model.respond(messages, next_tools if arm == "fixed" else first_tools)
        if len(seed.tool_calls) != 1 or seed.tool_calls[0].name != "load_skill":
            result["status"] = "unexpected_seed_tool"
            return result
        tool_call = seed.tool_calls[0]
        messages.extend((assistant_message(seed), {"role": "tool", "tool_call_id": tool_call.id,
            "content": encoded({"status": "ok", "result": skill})}))
        continued = model.respond(messages, next_tools)
        result["status"] = ("expected_tool" if len(continued.tool_calls) == 1
            and continued.tool_calls[0].name == "prepare_time_advance"
            and continued.tool_calls[0].arguments == {"minutes": 5, "evidence": ["e1"]} else "unexpected_followup")
    except Exception as error:
        result["error_type"] = type(error).__name__
    finally:
        model.client.close()
    return result


def journey_sample(settings, sample, arm, budget, *, guided=False):
    scope = model_scope()
    for name in sorted(scope.available):
        scope.load(LoadPackagedSkill(name=scope.packages[name]["name"]))
    tools = specs(scope.active) if arm == "fixed" else None
    models = {
        "director": MeteredModel(settings.director, sample + "_director", budget, fixed_tools=tools,
                                 isolate=True, guide=GUIDE if guided else ""),
        "review": MeteredModel(settings.review, sample + "_review", budget, isolate=True),
    }
    result = {"arm": arm, "status": "interrupted", "calls_by_role": {key: model.calls for key, model in models.items()}}
    db = MemoryDatabase()
    case = {"id": "cache_wait_five_minutes", "actions": ["wait"]}
    try:
        result["journey"] = run_journey(db.work, settings, case,
            lambda *_: (models["director"], models["review"], models["review"], models["review"]),
            director_semantic_version=10, capture_timings=True, confirmation_decision="cancel", confirmation_limit=4,
            action_messages={"wait": GUIDED_WAIT_ACTION if guided else WAIT_ACTION})
        states = (row for row in db.data["states"].values() if row.namespace == "world" and row.entity_id == "current")
        result["elapsed_game_minutes"] = next((row.payload["elapsed_minutes"] for row in states), None)
        result["terminal_codes"] = sorted({code for row in db.data["states"].values() if row.namespace == "director"
            if isinstance(code := row.payload.get("error_code"), str) and re.fullmatch(r"[a-z0-9_]{1,80}", code)})
        result["status"] = "observed"
    except Exception as error:
        result["error_type"] = type(error).__name__
    finally:
        for model in models.values():
            model.client.close()
    return result


def request_limit(journey, sample_limit):
    requests_per_arm = sample_limit if journey else 2 * 2  # Two repeats of the two-request probe.
    return len(MODES) * len(ARMS) * requests_per_arm


def run_comparison(settings, run_id, *, private_root=PRIVATE_ROOT, journey=False, guided=False, sample_limit=12):
    if not re.fullmatch(r"d006_tool_cache_[a-z0-9_]{1,48}", run_id):
        raise ValueError("use an explicit d006_tool_cache_ run ID")
    configurations = {mode: evaluation_mode_settings(settings, mode) for mode in MODES}
    for config in configurations.values():
        for model in (config.director, config.review) if journey else (config.director,):
            model.require_connection()
            url = urlsplit(model.base_url)
            if (model.model != "deepseek-flash" or url.scheme != "https" or url.netloc != "api.deepseek.com"
                    or url.path not in ("", "/", "/v1", "/v1/")):
                raise ValueError("this probe requires the official DeepSeek Flash Chat Completions endpoint")
    directory = Path(private_root) / run_id
    directory.mkdir(parents=True, exist_ok=False)
    budget = CallBudget(request_limit(journey, sample_limit), directory / "reservations.jsonl", timeout_seconds=900)

    def run_mode(mode):
        samples = []
        order = ((ARMS[::-1] if mode == "disabled" else ARMS),) if journey else (ARMS, ARMS[::-1])
        for repeat, arms in enumerate(order, start=1):
            for arm in arms:
                sample = f"{mode}_{repeat}_{arm}"
                per_sample = ModeBudget(sample, budget, sample_limit if journey else 2)
                if journey:
                    row = journey_sample(configurations[mode], sample, arm, per_sample, guided=guided)
                else:
                    row = probe_sample(configurations[mode], sample, arm, per_sample)
                samples.append({"mode": mode, "repeat": repeat, **row})
                write_json(directory / f"{sample}.json", samples[-1])
        return samples

    with ThreadPoolExecutor(max_workers=len(MODES)) as executor:
        samples = [row for group in executor.map(run_mode, MODES) for row in group]
    result = {"status": "observed", "model": "deepseek-flash", "journey": journey, "guided": guided,
              "request_limit": budget.limit,
              "external_precharges": budget.reserved, "samples": samples}
    write_json(directory / "summary.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--run-id")
    parser.add_argument("--journey", action="store_true", help="run a real v10 turn instead of a two-request probe")
    parser.add_argument("--guided", action="store_true", help="add a shared procedure to the journey comparison")
    parser.add_argument("--sample-limit", type=int, choices=range(4, 13), default=12)
    args = parser.parse_args()
    if args.guided and not args.journey:
        parser.error("--guided requires --journey")
    if not args.execute:
        print(json.dumps({"modes": MODES, "arms": ARMS, "repeats": 1 if args.journey else 2,
                          "request_limit": request_limit(args.journey, args.sample_limit)}))
        return 0
    if not args.run_id:
        parser.error("--execute requires --run-id")
    result = run_comparison(load_settings(), args.run_id, journey=args.journey, guided=args.guided,
                            sample_limit=args.sample_limit)
    print(json.dumps({key: result[key] for key in ("status", "external_precharges")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
