"""Small storage/protocol materials, not a scenario routing or similarity library."""

from src_test.domain.scenario.preparation import ChunkAnalysis, PreparationProfile, PreparationRequest, ScenarioStructure


def profile(**values):
    return PreparationProfile(model="test-model", configuration_hash="a" * 64, prompt_hash="b" * 64,
        chunk_chars=256, overlap_chars=20, **values)


def request(key="request-1", text="调查员可以在村里自由寻找失踪者的线索。村民提供的消息可能不完整。"):
    return PreparationRequest(request_id=key, scenario_id="preparation_protocol", version="0.1.0-draft.1",
        title="明确标注的准备协议测试", sources=({"id": "source_1", "path": "sources/protocol.txt",
            "kind": "synthetic", "text": text},))


class FakePreparationModel:
    def __init__(self, profile, *, before_call=lambda: None):
        self.profile, self.before_call, self.calls = profile, before_call, []

    def extract(self, task, chunk):
        self.before_call()
        self.calls.append((task.task_id, chunk.index))
        return ChunkAnalysis(summary="片段提出了开放调查的材料。", findings=({"kind": "phase",
            "statement": "保留阶段内自由调查。", "quote": chunk.text.strip()[:80], "basis": "inferred"},),
            open_questions=("片段未给出完整结局，需要人检查范围。",))

    def assemble(self, task, context):
        self.before_call()
        self.calls.append((task.task_id, "draft"))
        reference = context["excerpts"][0]["id"]
        return ScenarioStructure(background="仅用于检验准备流程的材料。", phases=({"id": "investigation",
            "title": "调查", "goal": "了解已提供的材料", "completion_guidance": "交由导演结合真实记录判断",
            "free_investigation": "阶段内可自行决定调查办法", "source_refs": [reference]},),
            review_issues=({"severity": "question", "statement": "需要人工检查拆解范围。", "source_refs": [reference]},))
