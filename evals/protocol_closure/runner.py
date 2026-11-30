"""Same frozen semantic cases and natural inputs, both modes, no paid retries."""

from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import re

from evals.harness_comparison.runner import candidate,registry as earlier_registry,stage
from evals.progress_alignment.fixtures import authoritative,build_case
from evals.progress_alignment.runner import CallBudget,PRIVATE_ROOT,ROOT,load_registry,write_json
from evals.reply_modes.runner import MODES,ModeBudget,mode_settings
from evals.vertical_slice.runner import CapturedModel,ROLES,load_registry as journeys,run_trajectory
from src_test.domain.game.review import ReviewLimits
from src_test.domain.scenario.preparation import digest
from src_test.service.harness.semantic_reviewer import SemanticReviewer
from tests.fakes_runtime import MemoryDatabase
from tests.review_fixtures import review_context


REVIEW_LIMIT=5
JOURNEY_LIMIT=16
GLOBAL_LIMIT=104
SOURCE_FILES=(
    'evals/protocol_closure/runner.py','src_test/config/settings.py',
    'src_test/infrastructure/llm/director_model.py','src_test/domain/game/director.py',
    'src_test/domain/game/review.py','src_test/domain/game/context.py',
    'src_test/service/harness/tool_feedback.py','src_test/service/harness/context_manager.py',
    'src_test/service/harness/director_runner.py','src_test/service/harness/semantic_reviewer.py',
    'src_test/service/harness/review_context.py','src_test/service/harness/prompts/director_actions.md',
    'src_test/service/harness/prompts/semantic_review_v3.md','src_test/service/harness/narration_runner.py',
    'evals/vertical_slice/runner.py')


def registry():
    earlier=earlier_registry()
    return {'suite_version':'c013-protocol-closure-1','cases':earlier['cases'],
        'source_comparison_registry_hash':digest(earlier),'bundle_hash':earlier['bundle_hash'],
        'journey_registry_hash':digest(journeys()),'modes':MODES,'arms':['isolated_review'],
        'review_sample_call_limit':REVIEW_LIMIT,'journey_sample_call_limit':JOURNEY_LIMIT,
        'global_call_limit':GLOBAL_LIMIT,'per_mode_maximum':52,'timeout_seconds':2400,'repetitions':1,
        'actual_delivery':False,'semantic_review':'development_agent_manual_review',
        'role_configuration':'current_explicit_output_budgets_both_modes_same_requested_parameters',
        'source_sha256':{name:sha256((ROOT/name).read_bytes()).hexdigest() for name in SOURCE_FILES},
        'not_a_causal_comparison':'new_protocol_prompt_output_limit_and_natural_dice_change_together'}


def plan():
    frozen=registry()
    return {'suite_version':frozen['suite_version'],'registry_hash':digest(frozen),'modes':MODES,
        'review_samples':8,'natural_journeys':4,'global_call_limit':GLOBAL_LIMIT,
        'review_sample_call_limit':REVIEW_LIMIT,'journey_sample_call_limit':JOURNEY_LIMIT,
        'model_called':False,'database_called':False,'actual_delivery':False,'raw_reasoning_saved':False}


def review_sample(case,model):
    fixture=deepcopy(next(c for c in load_registry()['cases'] if c['id']==case['fixture']))
    database,execution,_,bundle=build_case(fixture)
    intent=candidate(case)
    if case['id']=='unverified_rule':
        with database.work() as work:check=work.checks.for_turn('room-a',execution.claim.turn_id)[0]
        intent['steps'][0]['value']['evidence']=[{'kind':'check_result','id':check.check_id}]
    record=stage(database.work,execution,intent)
    context=review_context(database.work,execution,record.staged_proposal)
    before=authoritative(database)
    reviewer=SemanticReviewer(database.work,model,limits=ReviewLimits(max_model_calls=REVIEW_LIMIT))
    result={'case_id':case['id'],'arm':'isolated_review','status':'not_started','baseline_structural_pass':True,
        'baseline_approval':False,'proposal_hash':record.staged_proposal.content_hash,'bundle_hash':bundle.bundle_hash,
        'input_case_hash':digest({'fixture':fixture,'intent_template':candidate(case)}),
        'scripted_director_reservations':record.reserved_calls,'profile':reviewer.profile.model_dump(mode='json')}
    try:
        value=reviewer.review(execution,context,record.staged_proposal)
        result.update(status='decided',verdict=value.result.verdict,evaluation=value.model_dump(mode='json'))
    except Exception as error:
        result.update(status='stopped',error_type=type(error).__name__,error_code=getattr(error,'code','sample_failed'))
    result['world_unchanged']=authoritative(database)==before
    if not result['world_unchanged']:raise AssertionError('review changed authoritative state')
    return result


def run_actual(settings,run_id,*,private_root=PRIVATE_ROOT):
    if not re.fullmatch(r'c013_[a-z0-9_]{1,55}',run_id):raise ValueError('explicit safe C-013 run ID required')
    frozen=registry();directory=Path(private_root)/run_id
    directory.parent.mkdir(parents=True,exist_ok=True);directory.mkdir(exist_ok=False)
    budget=CallBudget(GLOBAL_LIMIT,directory/'reservations.jsonl',timeout_seconds=frozen['timeout_seconds'])
    manifest={'run_id':run_id,'registry':frozen,'registry_hash':digest(frozen),'status':'running',
        'storage':'isolated_transactional_memory','actual_delivery':False,'raw_reasoning_saved':False,
        'review_samples':[],'journeys':[],'external_precharges':0,'mode_precharges':{m:0 for m in MODES}}
    def save():
        manifest['external_precharges']=budget.reserved;write_json(directory/'manifest.json',manifest)
    def config_summary(config):
        return {'model':config.model,'thinking_mode':config.thinking_mode,'max_output_tokens':config.max_output_tokens,
            'requested_temperature':config.temperature,'json_mode':config.json_mode,'timeout_seconds':config.timeout_seconds}
    manifest['role_configuration']={mode:{role:config_summary(config) for role,config in zip(ROLES,
        (mode_settings(settings,mode).director,mode_settings(settings,mode).review,
         mode_settings(settings,mode).narration,mode_settings(settings,mode).review))} for mode in MODES}
    save()
    for i,case in enumerate(frozen['cases']):
        for mode in (MODES if i%2==0 else MODES[::-1]):
            selected=mode_settings(settings,mode);sid=mode+'_'+case['id']+'_isolated_review'
            cap=ModeBudget(mode,budget,REVIEW_LIMIT)
            model=CapturedModel(selected.review,'semantic_review',sid,directory,cap)
            try:result=review_sample(case,model)
            except Exception as error:result={'case_id':case['id'],'arm':'isolated_review','status':'setup_failed','error_type':type(error).__name__}
            result.update(sample_id=sid,mode=mode,external_precharges=cap.reserved)
            write_json(directory/(sid+'_evidence.json'),result)
            manifest['review_samples'].append(result);manifest['mode_precharges'][mode]+=cap.reserved;save()
    for i,trajectory in enumerate(journeys()['trajectories'][1:]):
        for mode in (MODES if i%2==0 else MODES[::-1]):
            selected=mode_settings(settings,mode);sid=mode+'_journey_'+trajectory['id']
            cap=ModeBudget(mode,budget,JOURNEY_LIMIT);models=[]
            def builder(f,case):
                models.extend(CapturedModel(config,role,sid,directory,cap) for role,config in zip(ROLES,
                    (selected.director,selected.review,selected.narration,selected.review)))
                return tuple(models)
            result={'sample_id':sid,'mode':mode,'trajectory_id':trajectory['id']}
            try:
                database=MemoryDatabase()
                value=run_trajectory(database.work,selected,trajectory,builder,
                    save=lambda name,value:write_json(directory/(mode+'_journey_'+name+'_evidence.json'),value))
                result.update(status='observed',result=value)
            except Exception as error:result.update(status='interrupted',error_type=type(error).__name__)
            result.update(external_precharges=cap.reserved,role_calls={role:len(model.calls) for role,model in zip(ROLES,models)})
            manifest['journeys'].append(result);manifest['mode_precharges'][mode]+=cap.reserved;save()
    manifest['status']='observed';save()
    return directory,manifest
