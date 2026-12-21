"""Scene preparation keeps complete bodies via source lines, not model excerpts."""
import unittest
from src_test.domain.game.access import Account,Principal
from src_test.domain.scenario.preparation import SceneChunkAnalysis,SceneStructure,InvalidPreparationOutput
from src_test.service.content_service import ContentService
from tests.fakes_runtime import MemoryDatabase
from tests.preparation_fixtures import profile,request


class ScenePreparationTests(unittest.TestCase):
    def prepare(self, first="第一行原文。"):
        self.db=MemoryDatabase();self.owner=Principal(user_id="scene-prep-owner")
        with self.db.work() as work:
            work.accounts.add(Account(user_id=self.owner.user_id,login="scene-prep-owner",password_hash="test-only"));work.commit()
        self.service=ContentService(self.db.work,profile(scene_mode=True))
        self.text=first+"\n第二行原文。\n完整末行原文。\n"
        self.view=self.service.create(self.owner,request(text=self.text))
        claim=self.service.claim(self.view.task_id,worker_id="scene-prep")
        self.service.record(claim,SceneChunkAnalysis(summary="完整材料的场景观察。",findings=[{
            "kind":"entity","statement":"一个可调查地点。","quote":first,"basis":"inferred"}]))
        self.claim=self.service.claim(self.view.task_id,worker_id="scene-prep")
        self.context=self.service.context(self.claim)

    def structure(self,last=3):
        ref=self.context["excerpts"][0]["id"]
        return SceneStructure(background="Synthetic scene preparation.",entities=[{
            "id":"place","kind":"location","name":"地点","description":"可调查地点。","source_refs":[ref]}],
            scenes={"place":{"title":"地点","first":["body"],"directory":[],"entry_condition":"无条件进入","exit_condition":"无条件离开"}},
            materials={"body":{"title":"完整正文","description":"逐行保留原文。","ranges":[{"document_id":"source_1","first_line":1,"last_line":last}]}})

    def test_entire_material_is_copied_from_exact_source_lines_without_phase(self):
        self.prepare();self.assertEqual(len(self.context["source_lines"][0]["lines"]),3)
        self.service.record(self.claim,self.structure())
        draft=self.service.draft(self.owner,self.view.task_id)
        self.assertFalse(draft.human_confirmed)
        self.assertNotIn("phases",draft.package.model_dump())
        refs=draft.package.materials["body"].refs
        text="\n\n".join(e.text for e in draft.package.excerpts if e.id in refs)
        self.assertEqual(text,self.text.strip())

    def test_only_explicit_npc_fields_are_kept_in_draft(self):
        self.prepare(first="守卫生命10，闪避42。")
        data = self.structure().model_dump(mode="json")
        data["entities"].append(dict(id="guard", name="守卫", kind="character", description="值守",
            source_refs=[self.context["excerpts"][0]["id"]],npc_stats={"hp":10,"skills":{"dodge":42}}))
        self.service.record(self.claim, SceneStructure.model_validate(data))
        draft = self.service.draft(self.owner, self.view.task_id)
        self.assertFalse(draft.human_confirmed)
        self.assertEqual(draft.package.entities[-1].model_dump()["npc_stats"], {"hp":10,"skills":{"dodge":42}})

    def test_out_of_source_material_lines_cannot_be_published_as_original(self):
        self.prepare()
        with self.assertRaises(InvalidPreparationOutput):self.service.record(self.claim,self.structure(last=99))

    def test_preparation_model_sends_current_schema_and_refuses_old_tasks(self):
        import json
        from types import SimpleNamespace
        from src_test.config.settings import ModelSettings
        from src_test.infrastructure.llm.preparation_model import PreparationModel
        from src_test.service.content_service import PreparationExecutor
        class Client:
            messages=[]
            def invoke(inner,messages):
                inner.messages.append(messages)
                return SimpleNamespace(content=json.dumps({"summary":"Synthetic extraction.","findings":[],"open_questions":[]}))
        client=Client();model=PreparationModel(ModelSettings("test","not-used","https://example.invalid",0.2,30),scene_mode=True,client=client)
        self.prepare()
        from src_test.domain.scenario.preparation import digest
        mismatched = model.profile.model_copy(update={'prompt_hash': digest('discarded-preparation-method')})
        # No historical method implementation is needed to verify refusal.
        for index,selected in enumerate((model.profile, mismatched)):
            service=ContentService(self.db.work,selected)
            view=service.create(self.owner,request('native-old-profile-'+str(index),text='Synthetic original.'))
            if selected != model.profile:
                calls = len(client.messages)
                self.assertFalse(PreparationExecutor(service,model).run_once(task_id=view.task_id))
                self.assertEqual(len(client.messages), calls)
                self.assertEqual(service.get(self.owner,view.task_id).error_code, 'profile_changed')
                continue
            self.assertTrue(PreparationExecutor(service,model).run_once(task_id=view.task_id))
            self.assertEqual(service.get(self.owner,view.task_id).completed_chunks,1)
            schema=json.loads(client.messages[-1][0].content.split('JSON Schema:\n')[1])
            finding=schema['$defs']['SceneFinding' if selected.scene_mode else 'Finding']
            self.assertEqual('phase' in finding['properties']['kind']['enum'],not selected.scene_mode)

    def test_current_scene_tasks_finish_with_current_extract_and_assemble_prompts(self):
        import json
        from types import SimpleNamespace
        from src_test.config.settings import ModelSettings
        from src_test.infrastructure.llm.preparation_model import PreparationModel,PROMPT_ROOT
        from src_test.service.content_service import PreparationExecutor
        self.prepare()
        text='屋主欢迎调查员调查书房。\n找到日记需要一次侦查检定。'
        class Client:
            def __init__(inner):inner.messages=[]
            def invoke(inner,messages):
                inner.messages.append(messages)
                payload=json.loads(messages[1].content)
                if 'chunk' in payload:
                    data={'summary':'屋主已允许调查书房。','findings':[{'kind':'entity',
                        'statement':'书房可正常调查；查找日记仍须检定。','quote':text.splitlines()[0],'basis':'explicit'}]}
                else:
                    context=payload['materials'];ref=context['excerpts'][0]['id']
                    data={'background':'Synthetic preparation with source-established permission.',
                        'entities':[{'id':'place','kind':'location','name':'书房','description':'屋主允许调查。','source_refs':[ref]}],
                        'scenes':{'place':{'title':'书房','first':['body'],'directory':[],
                            'entry_condition':'无条件进入','exit_condition':'无条件离开'}},
                        'materials':{'body':{'title':'完整书房材料','description':'包括许可及检定前提。',
                            'ranges':[{'document_id':context['source_lines'][0]['document_id'],'first_line':1,'last_line':2}]}}}
                return SimpleNamespace(content=json.dumps(data,ensure_ascii=False))
        client=Client();model=PreparationModel(ModelSettings('test','not-used','https://example.invalid',0.2,30),
            scene_mode=True,client=client)
        for index,selected in enumerate((model.profile,)):
            service=ContentService(self.db.work,selected)
            view=service.create(self.owner,request('permission-profile-'+str(index),text=text))
            executor=PreparationExecutor(service,model)
            self.assertTrue(executor.run_once(task_id=view.task_id))
            self.assertTrue(executor.run_once(task_id=view.task_id))
            current=service.get(self.owner,view.task_id)
            self.assertEqual(current.status,'awaiting_review',current.model_dump())
            draft=service.draft(self.owner,view.task_id)
            self.assertFalse(draft.human_confirmed)
            self.assertEqual(draft.package.scenes['place'].entry_condition,'无条件进入')
            self.assertEqual(draft.package.excerpts[-1].text,text)
            for messages,stage in zip(client.messages[-2:],('extract','assemble')):
                expected=(PROMPT_ROOT/('preparation_scene_'+stage+'.md')).read_text(encoding='utf-8')
                self.assertEqual(messages[0].content.split('\nJSON Schema:\n')[0],expected)

    def test_new_package_authoring_publish_and_fork_preserve_native_fields(self):
        from src_test.domain.scenario.authoring import PreparationDraftRequest,EditDraftRequest,ConfirmDraftRequest,PublishDraftRequest,ForkDraftRequest
        from src_test.domain.scenario.releases import ScenarioRelease
        from src_test.service.authoring_service import AuthoringService
        from tests.authoring_fixtures import mutation
        self.prepare();self.service.record(self.claim,self.structure())
        service=AuthoringService(self.db.work)
        view=service.create(self.owner,PreparationDraftRequest(source_kind='preparation',request_id='native-copy',
            preparation_task_id=self.view.task_id,preparation_draft_hash=self.service.get(self.owner,self.view.task_id).draft_hash))
        package=service.get(self.owner,view.draft_id).material.draft.package.model_dump(mode='json')
        package['scenes']['place']['exit_condition']='需已获准离开。'
        view=service.edit(self.owner,view.draft_id,EditDraftRequest(**mutation(view,'native-edit',package=package)))
        view=service.confirm(self.owner,view.draft_id,ConfirmDraftRequest(**mutation(view,'native-confirm',scope='slice',review_statement='Synthetic protocol approval only.')))
        view=service.publish(self.owner,view.draft_id,PublishDraftRequest(**mutation(view,'native-publish',confirmation_id=view.confirmation_id)))
        with self.db.work() as work:
            release=work.releases.by_id(view.release_id)
            restored=ScenarioRelease.model_validate_json(release.model_dump_json())
            self.assertEqual(restored.bundle.definition.schema_version,'2.0')
            self.assertEqual(restored.bundle.definition.scenes['place'].exit_condition,'需已获准离开。')
        fork=service.fork(self.owner,view.draft_id,ForkDraftRequest(**mutation(view,'native-fork',new_version='scene-derived-2')))
        detail=service.get(self.owner,fork.draft_id)
        self.assertIsNone(detail.confirmation)
        self.assertEqual(detail.material.draft.package.materials['body'].refs,restored.bundle.definition.materials['body'].refs)
