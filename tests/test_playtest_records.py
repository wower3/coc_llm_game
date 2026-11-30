import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from scripts.playtest_records import TURN_SCHEMA, TurnRecords, flow_data, recovery_generation, render_turn_html
from evals.investigation_orders.export_flow import model_node


class PlaytestRecordsTests(unittest.TestCase):
    def test_private_recovery_generation_is_scoped_and_optional(self):
        with TemporaryDirectory() as directory:
            path=Path(directory)/"recovery.json"
            self.assertIsNone(recovery_generation(path,"room-a"))
            path.write_text(json.dumps({"session_id":"room-a","generation":"a"*32}),encoding="utf-8")
            self.assertEqual(recovery_generation(path,"room-a"),"a"*32)
            self.assertIsNone(recovery_generation(path,"room-b"))
            path.write_text(json.dumps({"session_id":"room-a","generation":"not-an-epoch"}),encoding="utf-8")
            with self.assertRaises(ValueError):recovery_generation(path,"room-a")

    def test_model_panels_preserve_order_and_separate_current_markdown_sections(self):
        front = ("<system-reminder>\n<available_skills>\n- scene-state：更新状态。\n</available_skills>\n</system-reminder>"
                 "\n\n## 主持参考（剧本资料）\n## 原文内部标题\n正文。"
                 "\n\n## 本轮可查的状态和事件\n地点 · 实体引用 location_house"
                 "\n\n## 换场使用的中文场景名\n金博尔宅、附近街区"
                 "\n\n## 本轮结束场景与连接\n当前金博尔宅，街区可步行。"
                 "\n\n## 本轮可查剧本材料\n[directions] 调查方向"
                 "\n\n## 玩家本轮原话\n我回宅子。")
        messages = [{"role": "system", "content": "# 导演\n\n1. 主持。"}, {"role": "user", "content": front},
                    {"role": "assistant", "content": None, "tool_calls": [
                        {"id": "c1", "type": "function", "function": {"name": "read_record", "arguments": "{}"}}]},
                    {"role": "tool", "tool_call_id": "c1", "content": '{"text":"完整回包"}'},
                    {"role": "user", "content": "## 独立审阅退回本轮候选\n\n请核对。"}]
        result = model_node("director", {"reservation": 1, "messages": messages, "reply": {"content": "收到"}}, False)
        parts = {part["title"]: part for part in result["panels"]}
        self.assertEqual(parts["模型输入 · 完整消息序列（5 条）"]["value"], messages)
        self.assertEqual(parts["模型输入 · 本轮可查的状态和事件"]["value"], "地点 · 实体引用 location_house")
        self.assertEqual(parts["模型输入 · 本轮可查剧本材料"]["value"], "[directions] 调查方向")
        self.assertEqual(parts["模型输入 · 换场使用的中文场景名"]["value"], "金博尔宅、附近街区")
        self.assertEqual(parts["模型输入 · 本轮结束场景与连接"]["value"], "当前金博尔宅，街区可步行。")
        self.assertIn("## 原文内部标题", parts["模型输入 · 主持参考（剧本资料）"]["value"])
        self.assertEqual(parts["模型输入 · 合成后的 user 消息"]["value"], front)
        self.assertEqual(parts["模型输入 · 系统提示"]["format"], "markdown")

    def test_review_sections_retain_markdown_and_full_original(self):
        text = ("## 已确认状态与受众已知\n当前调查员在宅内。"
                "\n\n## 玩家本轮原话\n我回宅子。"
                "\n\n## 本轮可直接引用的材料\n[Q1] 力量为 55。"
                "\n\n## 本轮位置核对\n当前公墓，拟结算后金博尔宅。"
                "\n\n## 导演拟结算步骤\nF1｜已回宅。\n场景转换：公墓 → 金博尔宅"
                "\n\n## 导演拟发正文（全文）\n你回到了**金博尔宅**。")
        result = model_node("semantic_review", {"reservation": 2,
            "messages": [{"role": "user", "content": text}], "reply": {"content": "批准"}}, False)
        parts = {part["title"]: part for part in result["panels"]}
        self.assertEqual(parts["模型输入 · 完整审阅消息"]["value"], text)
        self.assertEqual(parts["模型输入 · 本轮位置核对"]["value"], "当前公墓，拟结算后金博尔宅。")
        self.assertIn("场景转换", parts["模型输入 · 导演拟结算步骤"]["value"])
        self.assertEqual(parts["模型输入 · 导演拟发正文（全文）"]["format"], "markdown")

    def test_recorded_requests_and_reviews_are_durable_and_scoped_by_turn(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "turns.sqlite3"
            store = TurnRecords(path, ("private-key-for-test",))
            job = SimpleNamespace(session_id="room-1", turn_id="turn-1")
            call = store.start(job, "director", {"request": {"messages": [
                {"content": "private-key-for-test", "reasoning_content": "private thoughts"}]}})
            store.checkpoint(job, "before", {"state_version": 1})
            store.rate(job.session_id, job.turn_id, "owner", {"rating": "issue"})
            reopened = TurnRecords(path)
            reopened.checkpoint(job, "before", {"state_version": 2})
            reopened.checkpoint(job, "after", {"state_version": 2})
            calls, points, feedback = reopened.read(job.session_id, job.turn_id, "owner")
            self.assertEqual(calls[0]["status"], "response_not_recorded")
            self.assertEqual(calls[0]["request"]["messages"], [{"content": "[已隐藏]"}])
            self.assertEqual(points, {"before": {"state_version": 1}, "after": {"state_version": 2}})
            self.assertEqual(feedback["rating"], "issue")
            self.assertEqual(reopened.read(job.session_id, "turn-2", "owner"), ([], {}, None))
            reopened.finish(call, {"status": "returned", "reply": {"content": "收到"}})
            self.assertEqual(reopened.read(job.session_id, job.turn_id, "owner")[0][0]["reply"]["content"], "收到")

    def test_export_crosses_no_script_boundary_and_uses_actual_ack(self):
        text = "</script><script>unexpected()</script>"
        record = {"schema": TURN_SCHEMA, "instance": {"thinking_mode": "disabled", "director_semantic_version": 17},
                  "turn": {"command": {"message": text}}, "workflow_states": [], "model_calls": [],
                  "messages": [{"payload": {"text": "成功生成"}}],
                  "view": {"turn_id": "turn-1", "status": "completed", "result_state_version": 2,
                           "processing": {"publication": "queued"}}}
        self.assertEqual(flow_data(record)["cases"][0]["status"], "未签收")
        record["view"]["processing"]["publication"] = "succeeded"
        html = render_turn_html(record)
        self.assertNotIn(text, html)
        self.assertNotIn("/*__MARKDOWN_RENDERER__*/", html)
        self.assertIn("markdownit", html)
        embedded = html.split('<script type="application/json" id="data">', 1)[1].split("</script>", 1)[0]
        case = json.loads(embedded)["cases"][0]
        self.assertEqual(case["status"], "已签收")
        self.assertEqual(case["rows"][0]["nodes"][0]["subtitle"], text)
