"""Test-only confirmation doubles; never evidence of real user content approval."""

from hashlib import sha256
import json

from src_test.domain.scenario.models import ScenarioPackage, SourceDocument
from src_test.domain.scenario.preparation import digest
from src_test.domain.scenario.releases import ConfirmedScenario, HumanConfirmation, ReleasedSource


def confirmed_bundle(version="test-1", *, title="发布协议测试",text="调查员可以自由查访居民，收集关于失踪事件的线索。"):
    document=SourceDocument(id="source",path="source.txt",kind="synthetic")
    definition=ScenarioPackage(scenario_id="release_protocol",version=version,title=title,package_kind="synthetic_fixture",
        background="明确标注的协议数据，不是实际模组或剧情路由。",sources=(document,),
        excerpts=({"id":"quote","document_id":"source","locator":"chars 0:"+str(len(text)),"text":text},),
        entities=(),phases=({"id":"investigation","title":"调查","goal":"理解材料",
            "completion_guidance":"由导演结合实际记录判断","free_investigation":"允许合理的新办法","source_refs":["quote"]},),
        events=(),keeper_notes=("test-only-private-keeper-material",))
    file_data=json.dumps(definition.model_dump(mode="json"),ensure_ascii=False,indent=2).encode()
    text_hash=sha256(text.encode()).hexdigest()
    confirmation=HumanConfirmation(confirmation_id="test-confirmation-"+version,scenario_id=definition.scenario_id,
        version=version,package_content_sha256=digest(definition.model_dump(mode="json")),package_file_sha256=sha256(file_data).hexdigest(),
        source_files=({"id":document.id,"path":document.path,"file_sha256":text_hash,"text_sha256":text_hash},),
        scope="slice",reviewer_reference="test-only-double",confirmed_on="2026-10-31",
        evidence={"kind":"user_message","text":"test-only approval double; not actual human confirmation",
            "context":"protocol test","review_request_reference":"test-only"},human_confirmed=True)
    return ConfirmedScenario(definition=definition,confirmation=confirmation,sources=(
        ReleasedSource(document=document,text=text,file_sha256=text_hash,text_sha256=text_hash),))
