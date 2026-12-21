"""Player paragraph repair runs before review, never on other turn fields."""
import json
import unittest

from src_test.service.feed_service import FeedService
from src_test.service.harness.reply_text import normalize_player_reply
from src_test.service.harness.short_tools import SubmitRoutedSceneSettlement
from src_test.service.job_service import JobExecution, JobService, job_id
from tests import test_ending_flag as opening
from tests.test_director_actions import call


class PlayerParagraphs(unittest.TestCase):
    def test_double_escaped_paragraphs_and_dialogue(self):
        for raw, expected in (
            (r'你走近。\n\n\"怎么了？\"他问。', '你走近。\n\n"怎么了？"他问。'),
            (r'你停手。\r\n\r\n**“老罗，是我！”**\n\n他点点头。', '你停手。\n\n**“老罗，是我！”**\n\n他点点头。'),
            ("第一句。\n\n第二句。\\n\\n第三句。", "第一句。\n\n第二句。\n\n第三句。"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_player_reply(raw), expected)
                self.assertEqual(normalize_player_reply(expected), expected)

    def test_ambiguous_escapes_left_alone(self):
        for text in (
            "一行。\n\n另一行。",
            r'刻痕是“\n\n”。',
            r'写着 \n\n 两个字符。',
            r'门边\n脚印',
            r'原文\\n\\n继续。',
            r'他写下了\"线索。\"',
            r'目录 C:\n\notes.txt 和 \\server\n\notes。',
            r'文件 ..\n\notes，内容是 \u4e2d。',
        ):
            with self.subTest(text=text):
                self.assertEqual(normalize_player_reply(text), text)

    def test_repair_only_outside_code_paths_and_links(self):
        for content in (
            r'`说明\n\n下一行`', r'``一段`\n\n代码``', r'```python' + '\n' + r'print("甲\n\n乙")' + '\n```',
            '~~~\n' + r'A\n\nB' + '\n~~~', r'C:\n\notes.txt', r'\\host\n\names', r'[文件](https://host/a\n\nb)',
            r'`\"代码！\"`', r'```未关闭\n\n代码',
        ):
            with self.subTest(content=content):
                self.assertEqual(normalize_player_reply(r'入口。\n\n' + content), "入口。\n\n" + content)

    def test_only_reply_is_normalized(self):
        text = r'甲。\n\n乙。'
        proposal = SubmitRoutedSceneSettlement.model_validate({
            'settlement': {'scene_after': '甲地', 'facts': text}, 'reply': text, 'evidence': ['quote']})
        self.assertEqual(proposal.settlement.facts, text)
        self.assertEqual(proposal.reply, '甲。\n\n乙。')


class ReviewedParagraphs(unittest.TestCase):
    setUp = opening.DeclaredEnding.setUp
    version = opening.DeclaredEnding.version
    harness = opening.DeclaredEnding.harness

    def test_revision_receipt_and_published_message_use_the_same_repaired_text(self):
        def submit(raw, key):
            return call("propose_turn", {"settlement": {"facts": "调查员打听去向。", "scene_after": "甲地"},
                                        "reply": raw, "evidence": ["quote"]}, key)
        runtime, _, reviewer = self.harness([submit(r"你打听去向。\n\n无人回应。", "try1"),
                                              submit(r"你问起去向。\n\n屋里一时安静下来。", "try2")])
        reviewer.replies.insert(0, {"content": json.dumps({"verdict": "revise", "feedback": "请修订措辞。"})})
        execution = opening.execution(self.f, "打听去向。", self.version())
        outcome = runtime.reviewed_director.run(execution)
        self.assertEqual(outcome.status, "completed")
        expected = "你问起去向。\n\n屋里一时安静下来。"
        self.assertIn("你打听去向。\n\n无人回应。", reviewer.requests[0][-2]["content"])
        self.assertIn(expected, reviewer.requests[1][-2]["content"])
        with self.db.work() as work:
            receipt, = [row.payload for row in work.events.recent(self.f.room, limit=50)
                        if row.payload.get("record_type") == "settlement_receipt"]
            self.assertEqual(receipt["proposal"]["disclosures"][0]["text"], expected)
        jobs = JobService(self.db.work)
        claim = jobs.claim(self.f.room, job_id(self.f.room, execution.claim.turn_id, "narration"),
                           worker_id="paragraph-test")
        self.assertEqual(runtime.narrator.run(JobExecution(jobs, claim)).status, "completed")
        item, = FeedService(self.db.work).page(self.f.player, self.f.room).items
        self.assertEqual(item.payload.text, expected)
