"""Private test-room I/O and conversion to the existing turn flow."""

from contextlib import contextmanager
from contextvars import ContextVar
import json
from pathlib import Path
import re
import sqlite3
from time import monotonic, time

from evals.investigation_orders.export_flow import SCHEMA, build_case, clean, fingerprint, flow_template
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
from src_test.service.harness.model_messages import redact_messages


TURN_SCHEMA = "coc-playtest-turn-1"
ACTIVE_JOB = ContextVar("playtest_job")
ROOM_NAMESPACES = ("world", "character", "npc", "inventory", "gameplay", "progress", "knowledge")
AUTH_TOKEN = re.compile(r"\bcoc1_[A-Za-z0-9_-]{43}\b")


def recovery_generation(path, session_id):
    """Operator-written test-room epoch; not gameplay or model context."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if (not isinstance(value, dict) or set(value) != {"session_id", "generation"}
            or not isinstance(value["generation"], str)
            or re.fullmatch(r"[a-f0-9]{32}", value["generation"]) is None):
        raise ValueError("invalid private test-room recovery marker")
    return value["generation"] if value["session_id"] == session_id else None


def packed(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


class TurnRecords:
    def __init__(self, path, secrets=()):
        self.path = path
        self.secrets = tuple(sorted({value for value in secrets if value}, key=len, reverse=True))
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS calls (
                    id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, turn_id TEXT NOT NULL,
                    role TEXT NOT NULL, request TEXT NOT NULL, response TEXT
                );
                CREATE INDEX IF NOT EXISTS calls_turn ON calls(session_id, turn_id, id);
                CREATE TABLE IF NOT EXISTS checkpoints (
                    session_id TEXT, turn_id TEXT, kind TEXT, body TEXT NOT NULL,
                    PRIMARY KEY (session_id, turn_id, kind)
                );
                CREATE TABLE IF NOT EXISTS feedback (
                    session_id TEXT, turn_id TEXT, reviewer TEXT, body TEXT NOT NULL,
                    PRIMARY KEY (session_id, turn_id, reviewer)
                );
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def sanitized(self, value):
        # The trace can contain free-form prompts, tool output and player text.
        def scrub(item):
            if isinstance(item, dict):
                return {key: scrub(val) for key, val in item.items()}
            if isinstance(item, (list, tuple)):
                return [scrub(val) for val in item]
            if isinstance(item, str):
                item = AUTH_TOKEN.sub("[已隐藏]", item)
                for value in self.secrets:
                    item = item.replace(value, "[已隐藏]")
            return item

        return clean(scrub(value))

    def start(self, job, role, request):
        with self.connect() as db:
            return db.execute("INSERT INTO calls(session_id,turn_id,role,request) VALUES (?,?,?,?)",
                (job.session_id, job.turn_id, role, packed(self.sanitized(request)))).lastrowid

    def finish(self, call_id, response):
        with self.connect() as db:
            db.execute("UPDATE calls SET response=? WHERE id=?", (packed(self.sanitized(response)), call_id))

    def checkpoint(self, job, point, state):
        body = packed(self.sanitized(state))
        with self.connect() as db:
            db.execute("INSERT INTO checkpoints VALUES (?,?,?,?) ON CONFLICT(session_id,turn_id,kind) "
                       "DO UPDATE SET body=excluded.body WHERE excluded.kind='after'",
                       (job.session_id, job.turn_id, point, body))

    def read(self, session_id, turn_id, reviewer):
        with self.connect() as db:
            calls = db.execute("SELECT id,role,request,response FROM calls WHERE session_id=? AND turn_id=? ORDER BY id",
                               (session_id, turn_id)).fetchall()
            points = db.execute("SELECT kind,body FROM checkpoints WHERE session_id=? AND turn_id=?",
                                (session_id, turn_id)).fetchall()
            feedback = db.execute("SELECT body FROM feedback WHERE session_id=? AND turn_id=? AND reviewer=?",
                                  (session_id, turn_id, reviewer)).fetchone()
        sent = [{"reservation": call_id, "role": role, **json.loads(request),
                 **(json.loads(response) if response else {"status": "response_not_recorded"})}
                for call_id, role, request, response in calls]
        return sent, {key: json.loads(body) for key, body in points}, json.loads(feedback[0]) if feedback else None

    def rate(self, session_id, turn_id, reviewer, feedback):
        value = self.sanitized({**feedback, "updated_at": int(time())})
        with self.connect() as db:
            db.execute("INSERT INTO feedback VALUES (?,?,?,?) ON CONFLICT(session_id,turn_id,reviewer) "
                       "DO UPDATE SET body=excluded.body", (session_id, turn_id, reviewer, packed(value)))
        return value


class RecordingModel(CompatibleDirectorModel):
    def __init__(self, settings, role, records):
        super().__init__(settings)
        self.role, self.records = role, records

    def respond(self, messages, tools):
        job = ACTIVE_JOB.get()
        payload = self.request_payload(redact_messages(messages), tools)
        call_id = self.records.start(job, self.role, {
            "captured_at": time(), "job_attempt": job.attempts, "request": payload,
        })
        started = monotonic()
        try:
            reply = super().respond(messages, tools)
        except Exception as error:
            self._finish(call_id, started, status="failed", error_type=type(error).__name__,
                         error_code=getattr(error, "code", "model_request_failed"),
                         error_diagnostics=getattr(error, "diagnostics", {}))
            raise
        self._finish(call_id, started, status="returned", reply=reply.model_dump(mode="json"))
        return reply

    def _finish(self, call_id, started, **outcome):
        self.records.finish(call_id, {**outcome, "elapsed_seconds": round(monotonic() - started, 3),
                                     "transport_diagnostics": self.last_transport_diagnostics})


def room_checkpoint(work, session_id):
    session = work.sessions.get(session_id)
    return {"recorded_at": time(), "state_version": session.state_version,
            "states": [row.model_dump(mode="json") for namespace in ROOM_NAMESPACES
                       for row in work.states.list(session_id, namespace, limit=1000)]}


def track_handler(handler, read_work, records):
    def tracked(execution, context):
        job = context.job
        with read_work() as work:
            turn = work.turns.get(job.session_id, job.turn_id)
            before = room_checkpoint(work, job.session_id)
        if before["state_version"] == turn.command.expected_state_version:
            records.checkpoint(job, "before", before)
        token = ACTIVE_JOB.set(job)
        try:
            return handler(execution, context)
        finally:
            ACTIVE_JOB.reset(token)
            with read_work() as work:
                turn = work.turns.get(job.session_id, job.turn_id)
                after = room_checkpoint(work, job.session_id)
            expected = turn.result_state_version
            if expected is None:
                expected = turn.command.expected_state_version
            if after["state_version"] == expected:
                records.checkpoint(job, "after", after)

    return tracked


def turn_details(work, game, turn):
    room, turn_id = turn.session_id, turn.turn_id
    view = game._view(work, turn)
    jobs = work.jobs.for_turn_all(room, turn_id)
    publication = next((job for job in jobs if job.kind == "publication"), None)
    messages = [] if publication is None else [
        work.outbox.get(room, ref) for key, ref in publication.input_refs.items() if key.startswith("message_")
    ]
    states = [row for name in ("director", "semantic-review", "turn-rolls")
              if (row := work.states.get(room, "director", f"{name}-{fingerprint(turn_id)}")) is not None]
    return {
        "turn": turn.model_dump(mode="json"), "view": view.model_dump(mode="json"),
        "jobs": [job.model_dump(mode="json") for job in jobs],
        "confirmations": [row.model_dump(mode="json") for row in work.confirmations.for_turn(room, turn_id)],
        "checks": [row.model_dump(mode="json") for row in work.checks.for_turn(room, turn_id)],
        "messages": [message.model_dump(mode="json") for message in messages if message is not None],
        "workflow_states": [state.model_dump(mode="json") for state in states],
    }


def flow_data(record):
    if record.get("schema") != TURN_SCHEMA:
        raise ValueError("unsupported playtest turn schema")
    view, mode = record["view"], record["instance"]["thinking_mode"]
    confirmed = view["processing"]["publication"] == "succeeded"
    capture = {
        "input": record["turn"]["command"], "view": view,
        "snapshot_before_ack": {"states": record["workflow_states"]},
        "approved_messages": record["messages"],
        "summary": {"status": view["status"], "test_client_consumed": confirmed,
                    "settlement_count": int(view.get("result_state_version") is not None)},
    }
    calls = [(call["role"], {**call, "messages": call["request"]["messages"],
              "tools": call["request"].get("tools", [])}) for call in record["model_calls"]]
    case = build_case(Path("本机实测"), record["instance"],
                      {"sample_id": view["turn_id"], "mode": mode}, capture, calls, 1, 0)
    case["title"] = f'{case["mode"]} · {case["status"]}'
    case["note"] = "由本回合实际记录生成。签收与暂停状态来自游戏服务。"
    return {"schema": SCHEMA, "cases": clean([case])}


def render_turn_html(record):
    """Rebuild HTML entirely from a downloaded turn JSON, without a live room."""
    text = packed(flow_data(record)).replace("<", "\\u003c")
    return flow_template().replace("/*__FLOW_DATA__*/{}", text)


def replay_viewer():
    listener = """
    window.addEventListener("message", event => {
      if (event.source === window.parent && event.origin === window.location.origin && validate(event.data)) {
        setCases(event.data);
        byId("notice").textContent = "";
        window.parent.postMessage({type: "coc-flow-rendered"}, event.origin);
      }
    });
    if (window.parent !== window) window.parent.postMessage({type: "coc-flow-ready"}, "*");"""
    template = flow_template()
    program, tag, tail = template.rpartition("</script>")
    return program + listener + tag + tail
