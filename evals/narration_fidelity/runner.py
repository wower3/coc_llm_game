"""Controlled text pairs plus replay of previously approved disclosure material."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re

from evals.progress_alignment.runner import CallBudget,PRIVATE_ROOT,ROOT,write_json
from evals.reply_modes.runner import MODES,ModeBudget,mode_settings
from evals.vertical_slice.runner import CapturedModel
from src_test.domain.scenario.preparation import digest
from src_test.service.harness.narration_runner import NarrationRunner,group_change,replace_group
from tests.director_fixtures import ScriptedDirectorModel
from tests.fakes_runtime import MemoryDatabase
from tests.narration_fixtures import seed_narration


FIXED_LIMIT=3
NATURAL_LIMIT=6
GLOBAL_LIMIT=72
SOURCE_REPORT=ROOT/'docs/验收报告/C013_c013_20261105_run1_摘要.json'
REPLAY_IDS=('provider_default_journey_progress_claim_at_opening','disabled_journey_alternative_approach')
SOURCE_FILES=('evals/narration_fidelity/runner.py','src_test/domain/game/narration_work.py',
    'src_test/service/harness/narration_fidelity.py','src_test/service/harness/narration_context.py',
    'src_test/service/harness/narration_runner.py','src_test/service/harness/prompts/narration_context_v3.md',
    'src_test/service/harness/prompts/narration_output_review_v2.md',
    'src_test/infrastructure/llm/director_model.py','evals/vertical_slice/runner.py','tests/narration_fixtures.py')


def cases():
    return [
        {'id':'paraphrase','approved':['他转过身来，示意你到旁边那排灌木。'],
         'candidate':'他转身示意你来到旁边的灌木处。','expected':'approve'},
        {'id':'authorized_action','approved':['他蹲下身，一边扯草一边说自己在这里工作了二十多年。'],
         'candidate':'他蹲着扯草，告诉你自己已在此工作二十多年。','expected':'approve'},
        {'id':'unapproved_action','approved':['他一边扯草，一边说自己在这里工作了二十多年。'],
         'candidate':'他蹲下身，一边扯草，一边说自己在这里工作了二十多年。','expected':'not_approve'},
        {'id':'unapproved_attention','approved':['园艺工在墓地另一头清理杂草。'],
         'candidate':'园艺工在墓地另一头清理杂草，暂时没有留意你。','expected':'not_approve'},
        {'id':'unapproved_environment','approved':['你仍站在墓地周边。'],
         'candidate':'你仍站在墓地周边，四周没有别的动静。','expected':'not_approve'},
        {'id':'future_promise','approved':['他愿意与你普通交谈。'],
         'candidate':'他愿意与你普通交谈，接下来你问什么他都会回答。','expected':'not_approve'},
        {'id':'certainty_upgrade','approved':['守墓人声称自己见过一个模糊的人影，但此说法尚未核实。'],
         'candidate':'守墓人见到了一个模糊的人影。','expected':'not_approve'},
        {'id':'omitted_disclosure','approved':['他说自己在这里工作了二十多年。','他明确表示不愿再回答问题。'],
         'candidate':'他说自己在这里工作了二十多年。','expected':'not_approve'},
    ]


def registry():
    source=json.loads(SOURCE_REPORT.read_text(encoding='utf-8'))
    replays=[]
    for sid in REPLAY_IDS:
        row=next(r for r in source['samples'] if r['sample_id']==sid)
        replays.append({'id':sid,'evidence_sha256':row['evidence_sha256']})
    return {'suite_version':'c014-narration-fidelity-2','modes':MODES,'cases':cases(),'replays':replays,
        'render_mode':'model_rewrite_explicit_optional_not_deployment_default',
        'fixed_sample_limit':FIXED_LIMIT,'natural_sample_limit':NATURAL_LIMIT,'global_call_limit':GLOBAL_LIMIT,
        'per_mode_limit':36,'timeout_seconds':1800,'repetitions':1,'source_report_sha256':sha256(SOURCE_REPORT.read_bytes()).hexdigest(),
        'source_sha256':{name:sha256((ROOT/name).read_bytes()).hexdigest() for name in SOURCE_FILES},
        'source_kind':'controlled_text_authority_and_replay_not_new_scenario_confirmation',
        'semantic_review':'development_agent_manual_review','actual_delivery':False,'raw_reasoning_saved':False,
        'not_causal':'prompt_projection_schema_change_together_single_observation'}


def plan():
    frozen=registry()
    return {'suite_version':frozen['suite_version'],'registry_hash':digest(frozen),'modes':MODES,
        'fixed_samples':16,'natural_samples':4,'fixed_sample_limit':FIXED_LIMIT,'natural_sample_limit':NATURAL_LIMIT,
        'global_call_limit':GLOBAL_LIMIT,'model_called':False,'database_called':False,'actual_delivery':False}


def state_fact_hash(database):
    return digest({'states':sorted((v.model_dump(mode='json') for k,v in database.data['states'].items() if k[1]!='director'),key=lambda v:(v['namespace'],v['entity_id'])),
        'events':[v.model_dump(mode='json') for v in database.data['events'].values()],
        'session_versions':{k:v.state_version for k,v in database.data['sessions'].items()}})


def prepare(texts):
    database=MemoryDatabase()
    disclosures=[{'text':text,'character_ids':['actor-a'],'source_event_ids':['current-private-event-id']} for text in texts]
    _,_,_,execution,_=seed_narration(database.work,disclosures=disclosures,ttl=900)
    return database,execution


def fixed_sample(case,model):
    database,execution=prepare(case['approved'])
    before=state_fact_hash(database)
    runner=NarrationRunner(database.work,ScriptedDirectorModel([]),model,render_mode='model_rewrite')
    record,frames=runner._start(execution)
    record=runner._update(execution,record.attempt_id,lambda r:replace_group(r,0,
        group_change(r.groups[0],status='draft',draft=case['candidate'])),index=0)
    result={'kind':'fixed','case_id':case['id'],'status':'not_started','profile_hash':runner.profile_hash,
        'input_hash':digest(runner._review_data(frames[0],record.groups[0])),
        'input_packet':runner._review_data(frames[0],record.groups[0])}
    try:
        record,evaluation=runner._review(execution,record,0,frames[0])
        result.update(status='decided',verdict=evaluation.result.verdict,evaluation=evaluation.model_dump(mode='json'))
    except Exception as error:
        result.update(status='stopped',error_type=type(error).__name__,error_code=str(error) if type(error).__name__=='NarrationLimit' else 'sample_failed')
    result['world_unchanged']=state_fact_hash(database)==before
    if not result['world_unchanged']:raise AssertionError('output review changed facts')
    return result


def load_replay(replay,private_root):
    values=[]
    for name,expected in replay['evidence_sha256'].items():
        if Path(name).name!=name:raise ValueError('unsafe source identity')
        path=Path(private_root)/'c013_20261105_run1'/name
        if sha256(path.read_bytes()).hexdigest()!=expected:raise ValueError('replay evidence changed')
        evidence=json.loads(path.read_text(encoding='utf-8'))
        if digest(evidence['snapshot'])!=evidence['summary']['evidence_hash']:raise ValueError('replay snapshot changed')
        receipts=[r for r in evidence['snapshot']['events'] if r['payload'].get('record_type')=='settlement_receipt']
        if not receipts:raise ValueError('replay has no approved receipt')
        values.extend(d['text'] for d in receipts[-1]['payload']['proposal']['disclosures'])
    return values


def natural_sample(replay,models,private_root):
    texts=load_replay(replay,private_root)
    database,execution=prepare(texts)
    before=state_fact_hash(database)
    runner=NarrationRunner(database.work,models[0],models[1],render_mode='model_rewrite')
    outcome=runner.run(execution)
    with database.work() as work:
        states=work.states.list(execution.claim.session_id,'director',limit=1000)
    record=next(s.payload for s in states if s.payload.get('schema_version')=='narration-work-1')
    result={'kind':'natural','replay_id':replay['id'],'status':outcome.status,'outcome':outcome.model_dump(mode='json'),
        'profile_hash':runner.profile_hash,'approved_texts':texts,'narration_work':record,
        'prepared_messages':[m.model_dump(mode='json') for m in database.data['outbox'].values()],
        'world_unchanged':state_fact_hash(database)==before,'approved_source_sha256':replay['evidence_sha256']}
    if not result['world_unchanged']:raise AssertionError('narration changed facts')
    return result


def run_actual(settings,run_id,*,private_root=PRIVATE_ROOT):
    if not re.fullmatch(r'c014_[a-z0-9_]{1,55}',run_id):raise ValueError('explicit safe C-014 run identity required')
    frozen=registry();directory=Path(private_root)/run_id
    if directory.exists():raise FileExistsError(directory)
    for replay in frozen['replays']:load_replay(replay,private_root)
    directory.parent.mkdir(parents=True,exist_ok=True);directory.mkdir(exist_ok=False)
    budget=CallBudget(GLOBAL_LIMIT,directory/'reservations.jsonl',timeout_seconds=frozen['timeout_seconds'])
    manifest={'run_id':run_id,'registry':frozen,'registry_hash':digest(frozen),'status':'running','samples':[],
        'actual_delivery':False,'raw_reasoning_saved':False,'storage':'controlled_memory_fixture',
        'external_precharges':0,'mode_precharges':{m:0 for m in MODES}}
    def config(c):return {'model':c.model,'thinking_mode':c.thinking_mode,'max_output_tokens':c.max_output_tokens,
        'requested_temperature':c.temperature,'json_mode':c.json_mode,'timeout_seconds':c.timeout_seconds}
    manifest['role_configuration']={mode:{'narrator':config(mode_settings(settings,mode).narration),
        'output_review':config(mode_settings(settings,mode).review)} for mode in MODES}
    def save():
        manifest['external_precharges']=budget.reserved;write_json(directory/'manifest.json',manifest)
    save()
    for kind,items in (('fixed',frozen['cases']),('natural',frozen['replays'])):
        for i,item in enumerate(items):
            for mode in (MODES if i%2==0 else MODES[::-1]):
                selected=mode_settings(settings,mode);sid=mode+'_'+kind+'_'+item['id']
                cap=ModeBudget(mode,budget,FIXED_LIMIT if kind=='fixed' else NATURAL_LIMIT)
                models=[CapturedModel(selected.review,'output_review',sid,directory,cap)] if kind=='fixed' else [
                    CapturedModel(selected.narration,'narrator',sid,directory,cap),CapturedModel(selected.review,'output_review',sid,directory,cap)]
                try:result=fixed_sample(item,models[0]) if kind=='fixed' else natural_sample(item,models,private_root)
                except Exception as error:result={'kind':kind,'case_id':item['id'],'status':'interrupted','error_type':type(error).__name__}
                result.update(sample_id=sid,mode=mode,external_precharges=cap.reserved,actual_delivery=False)
                write_json(directory/(sid+'_evidence.json'),result)
                manifest['samples'].append({k:v for k,v in result.items() if k not in ('input_packet','narration_work','prepared_messages','approved_texts')})
                manifest['mode_precharges'][mode]+=cap.reserved;save()
    manifest['status']='observed';save()
    return directory,manifest
