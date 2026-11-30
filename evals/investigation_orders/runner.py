"""Evaluation only: cases/rubrics never become runtime plot routing or context."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import re
from time import monotonic

from fastapi.testclient import TestClient

from evals.progress_alignment.runner import CallBudget, PRIVATE_ROOT, write_json
from evals.reply_modes.runner import MODES, ModeBudget, mode_settings
from evals.vertical_slice.runner import CapturedModel, ROLES, prepare_room, snapshot
from src_test.adapter.api.main import create_app
from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.adapter.runtime_services import assemble_harness
from src_test.domain.scenario.preparation import digest
from src_test.service.feed_service import FeedService
from src_test.service.game_service import GameService
from tests.fakes_runtime import MemoryDatabase


REGISTRY = Path(__file__).with_name('cases.json')
RUN_ID = re.compile(r'd006_orders_[a-z0-9_]{1,45}')
DIRECTOR_MAX_MODEL_CALLS = 8
DIRECTOR_REVIEW_MAX_OUTPUT_TOKENS = 16_384


def registry():
    value = json.loads(REGISTRY.read_text(encoding='utf-8'))
    if (value['suite_version'] != 'd006-investigation-orders-1' or tuple(value['modes']) != MODES
            or (value['global_call_limit'], value['per_mode_call_limit'], value['per_journey_call_limit']) != (96, 48, 24)
            or value['timeout_seconds'] != 1800 or value['max_ticks_per_step'] != 8
            or value['max_confirmations_per_step'] != 1 or value['confirmation_decision'] != 'cancel'):
        raise ValueError('unexpected frozen evaluation policy')
    identities = [case['id'] for case in value['trajectories']]
    if (len(identities) != 2 or len(set(identities)) != 2
            or any(not re.fullmatch(r'[a-z0-9_]{1,40}',key) for key in identities)
            or [case['actions'] for case in value['trajectories']] != [
                ['survey','question','revisit'], ['question','survey','revisit']]):
        raise ValueError('unexpected investigation orders')
    return value


def plan():
    value = registry()
    return {'suite_version':value['suite_version'], 'registry_hash':digest(value),
        'modes':value['modes'], 'journeys':4, 'planned_turns':12,
        'director_max_model_calls':DIRECTOR_MAX_MODEL_CALLS,
        'director_review_max_output_tokens':DIRECTOR_REVIEW_MAX_OUTPUT_TOKENS,
        **{key:value[key] for key in ('global_call_limit','per_mode_call_limit','per_journey_call_limit','timeout_seconds')},
        'model_called':False, 'database_called':False, 'transport':'in_process_ASGI_test_consumer',
        'storage':'isolated_transactional_memory', 'semantic_review':'pending_after_capture'}


def evaluation_mode_settings(settings, mode, *, budget_multiplier=1):
    selected = mode_settings(settings, mode)
    return replace(selected,
        director=replace(selected.director, max_output_tokens=DIRECTOR_REVIEW_MAX_OUTPUT_TOKENS * budget_multiplier,
                         timeout_seconds=selected.director.timeout_seconds * budget_multiplier),
        review=replace(selected.review, max_output_tokens=DIRECTOR_REVIEW_MAX_OUTPUT_TOKENS * budget_multiplier,
                       timeout_seconds=selected.review.timeout_seconds * budget_multiplier),
        narration=replace(selected.narration, max_output_tokens=selected.narration.max_output_tokens * budget_multiplier,
                          timeout_seconds=selected.narration.timeout_seconds * budget_multiplier))


def consume(fixture, turn_id, expected_ids, *, after_id=None, save=None):
    """Consume approved history, then fresh offer/ACK; never forge publication."""
    params = {'limit':20}
    if after_id is not None:
        params['after_id'] = after_id
    response = fixture.client.get(fixture.path+'/history',headers=fixture.player_headers,params=params)
    if response.status_code != 200:
        raise AssertionError('authorized history failed')
    page = response.json()
    if page['has_more'] or {item['message_id'] for item in page['items']} != set(expected_ids):
        raise AssertionError('turn output and consumed history disagree')
    consumed = []
    for item in page['items']:
        if item['payload']['turn_id'] != turn_id:
            raise AssertionError('wrong turn in current output')
        mid = item['message_id']
        offer = fixture.client.post(fixture.path+'/feed/'+mid+'/offer',headers=fixture.player_headers)
        if offer.status_code != 200 or offer.json()['payload'] != item['payload']:
            raise AssertionError('fresh authorized offer failed')
        token = offer.json()['receipt_token']
        if not token:
            raise AssertionError('first consumption needs a real receipt')
        consumed.append({'message_id':mid,'payload':item['payload'],'payload_hash':digest(item['payload'])})
        if save:
            save(deepcopy(consumed))  # Approved body consumed before client acknowledgement.
        ack = fixture.client.post(fixture.path+'/feed/'+mid+'/ack',headers=fixture.player_headers,
            json={'receipt_token':token})
        if ack.status_code != 200:
            raise AssertionError('client acknowledgement failed')
    if not consumed:
        raise AssertionError('no player output to consume')
    return consumed, page['cursor']


def run_journey(factory, settings, case, models_builder, *, save=None, director_semantic_version=5,
                capture_timings=False, confirmation_decision=None, confirmation_limit=None, action_messages=None,
                reuse_confirmation_prefix=True, room_builder=prepare_room, harness_builder=assemble_harness,
                expected_bundle_hash=None, expected_phase=None, budget_multiplier=1):
    frozen = registry()
    decision = confirmation_decision or frozen["confirmation_decision"]
    limit = frozen["max_confirmations_per_step"] if confirmation_limit is None else confirmation_limit
    if decision not in ("confirm", "cancel") or type(limit) is not int or not 1 <= limit <= 8:
        raise ValueError("unsupported test-client confirmation policy")
    if settings.narration_render_mode != 'approved_source':
        raise ValueError('this observation requires the formal approved-source default')
    fixture = room_builder(factory)
    results, cursor = [], None
    try:
        if fixture.bundle.bundle_hash != (expected_bundle_hash or frozen['bundle_hash']):
            raise ValueError('human-confirmed slice changed')
        fixture.client.close()
        fixture.client = TestClient(create_app(create_runtime_app(fixture.auth,fixture.rooms,
            turn_service=GameService(factory),feed_service=FeedService(factory))),raise_server_exceptions=False)
        models = models_builder(fixture,case)
        if len(models) != 4:
            raise ValueError('four separate role contexts required')
        evaluation_settings = replace(settings, max_model_calls=DIRECTOR_MAX_MODEL_CALLS)
        harness = harness_builder(factory,evaluation_settings,director_model=models[0],review_model=models[1],
            narration_model=models[2],output_model=models[3],director_semantic_version=director_semantic_version,
            reuse_confirmation_prefix=reuse_confirmation_prefix,budget_multiplier=budget_multiplier)
        executor = harness.executor(worker_id='d006-'+case['id'],ttl_seconds=300 * budget_multiplier)
        path = fixture.path+'/characters/'+fixture.character+'/commands'
        for index,action in enumerate(case['actions']):
            version = fixture.rooms.room(fixture.player,fixture.room).state_version
            body = {'command_id':'d006-'+str(index)+'-'+action, 'expected_state_version':version,
                'message':(action_messages or frozen['actions'])[action]}
            started = monotonic()
            response = fixture.client.post(path,headers=fixture.player_headers,json=body)
            if response.status_code != 202:
                results.append({'action':action,'status':'command_rejected','http_status':response.status_code})
                break
            turn_id = response.json()['turn_id']
            repeated = fixture.client.post(path,headers=fixture.player_headers,json=body)
            if repeated.status_code != 202 or repeated.json() != response.json():
                raise AssertionError('duplicate submission changed')
            answered, confirmation_seconds = 0, 0.0
            for _ in range(frozen['max_ticks_per_step'] * budget_multiplier):
                view = fixture.client.get(fixture.path+'/turns/'+turn_id,headers=fixture.player_headers).json()
                if view['status'] == 'waiting_input':
                    if answered >= limit:
                        break
                    pending = view['pending']
                    confirmation_started = monotonic()
                    answer = fixture.client.post(fixture.path+'/turns/'+turn_id+'/confirmations',
                        headers=fixture.player_headers,json={'request_id':pending['request_id'],
                            'expected_state_version':pending['expected_state_version'],
                            'decision':decision})
                    confirmation_seconds += monotonic() - confirmation_started
                    if answer.status_code != 200:
                        raise AssertionError('test-player confirmation response failed')
                    answered += 1
                if not executor.run_once():
                    break
            view = fixture.client.get(fixture.path+'/turns/'+turn_id,headers=fixture.player_headers).json()
            if capture_timings:
                backend_seconds = round(monotonic() - started, 3)
            evidence = snapshot(factory,fixture.room,turn_id)
            progress = next(s['payload'] for s in evidence['states'] if s['namespace']=='progress')
            receipts = [e for e in evidence['events'] if e['turn_id']==turn_id
                and e['payload'].get('record_type')=='settlement_receipt']
            row = {'action':action,'status':view['status'],'processing':view['processing'],
                'phase_matches':progress['confirmed_phase_id']==(expected_phase or frozen['expected_phase']),
                'source_events_completed':progress['confirmed_event_definition_ids'],
                'settlement_count':len(receipts),'confirmations_canceled':answered if decision == "cancel" else 0,
                'prepared_messages':len(evidence['messages']),'test_client_consumed':0,
                'semantic_review':'pending'}
            if capture_timings:
                row['backend_seconds'] = backend_seconds
                row['client_ack_seconds'] = None
                row['confirmation_seconds'] = round(confirmation_seconds, 3)
                row['confirmations_confirmed'] = answered if decision == "confirm" else 0
            if save:
                save(str(index)+'_'+action,{'input':body,'view':view,'snapshot_before_ack':evidence,'summary':row})
            if view['status']!='completed' or view['processing']['narration']!='succeeded':
                results.append(row)
                break  # No reset, fabricated state, forced approval or rebilling.
            consumed,cursor = consume(fixture,turn_id,[m['message_id'] for m in evidence['messages']],after_id=cursor,
                save=(lambda value:save(str(index)+'_'+action+'_consumed',{'approved_messages':value})) if save else None)
            if capture_timings:
                row['client_ack_seconds'] = round(monotonic() - started, 3)
            after = snapshot(factory,fixture.room,turn_id)
            publication = next(job for job in after['jobs'] if job['kind']=='publication')
            if publication['status'] != 'succeeded':
                raise AssertionError('next turn would bypass client receipts')
            if fixture.client.post(path,headers=fixture.player_headers,json=body).status_code != 202:
                raise AssertionError('late command replay rejected')
            if snapshot(factory,fixture.room,turn_id) != after:
                raise AssertionError('late replay changed durable result')
            row.update(test_client_consumed=len(consumed),publication_status='succeeded',
                snapshot_sha256=digest(after))
            results.append(row)
            if save:
                save(str(index)+'_'+action,{'input':body,'view':view,'snapshot_before_ack':evidence,
                    'snapshot_after_ack':after,'approved_messages':consumed,'summary':row})
        return {'trajectory_id':case['id'],'steps':results,'planned_steps':len(case['actions']),
            'transport':'in_process_ASGI_test_consumer','actual_human_or_browser_delivery':False}
    finally:
        fixture.client.close()


def prior_budget(root, run_id, frozen, *, additional_pair=False):
    if not RUN_ID.fullmatch(run_id):
        raise ValueError('invalid previous D006 run')
    folder = root / run_id
    raw = (folder / 'manifest.json').read_bytes()
    manifest = json.loads(raw)
    if (manifest['run_id'] != run_id or manifest['status'] != 'observed'
            or manifest['registry_hash'] != digest(frozen)):
        raise ValueError('previous run did not finish with the same evaluation registry')
    previous_pair = manifest.get('additional_pair_number', int(bool(manifest.get('additional_pair'))))
    if previous_pair not in (0, 1) or previous_pair and not additional_pair:
        raise ValueError('the additional paired budget has already been used')
    journal = folder / 'reservations.jsonl'
    journal_bytes = journal.read_bytes() if journal.exists() else b''
    rows = [json.loads(line) for line in journal_bytes.splitlines()]
    if [row['reservation'] for row in rows] != list(range(1, manifest['external_precharges'] + 1)):
        raise ValueError('previous reservation journal disagrees')
    by_mode = {m: sum(row['sample_id'].startswith(m + '_') for row in rows) for m in MODES}
    if sum(by_mode.values()) != len(rows) or by_mode != manifest['mode_precharges']:
        raise ValueError('previous mode reservation counts disagree')
    inherited = manifest.get('prior_budget', {}).get('mode_precharges', {})
    if (previous_pair and set(inherited) != set(MODES)
            or any(type(value) is not int or not 0 <= value <= frozen['per_mode_call_limit']
                for value in inherited.values()) or sum(inherited.values()) > frozen['global_call_limit']):
        raise ValueError('previous historical reservations exceed the original budget')
    totals = {m: by_mode[m] + inherited.get(m, 0) for m in MODES}
    charged = by_mode if previous_pair else totals
    if max(charged.values()) > frozen['per_mode_call_limit'] or sum(charged.values()) > frozen['global_call_limit']:
        raise ValueError('previous reservations exceed their paired budget')
    if not additional_pair and (max(totals.values()) == frozen['per_mode_call_limit']
            or sum(totals.values()) == frozen['global_call_limit']):
        raise ValueError('the cumulative budget cannot run both modes')
    binding = {'run_id': run_id, 'manifest_sha256': sha256(raw).hexdigest(),
               'journal_sha256': sha256(journal_bytes).hexdigest(), 'mode_precharges': totals}
    if previous_pair:
        binding['additional_pair_number'] = previous_pair
    return binding


def run_actual(settings, run_id, *, private_root=PRIVATE_ROOT, followup_of=None, additional_pair=False):
    if not RUN_ID.fullmatch(run_id):
        raise ValueError('explicit safe D006 run ID required')
    frozen = registry()
    private_root = Path(private_root)
    directory = private_root / run_id
    if directory.exists():
        raise FileExistsError(directory)
    if additional_pair and not followup_of:
        raise ValueError('an additional paired budget requires the previous run')
    if followup_of is None and any(private_root.glob('d006_orders_*/manifest.json')):
        raise ValueError('an existing D006 run requires a cumulative follow-up')
    previous = prior_budget(private_root, followup_of, frozen, additional_pair=additional_pair) if followup_of else None
    used = previous['mode_precharges'] if previous and not additional_pair else dict.fromkeys(MODES, 0)
    if previous is not None:
        # Outside the old evidence directory so the old review hash set stays intact.
        with (private_root / (followup_of + '.followup')).open('x', encoding='utf-8') as stream:
            stream.write(run_id + '\n')
    directory.parent.mkdir(parents=True,exist_ok=True)
    directory.mkdir(exist_ok=False)
    global_budget = CallBudget(frozen['global_call_limit'] - sum(used.values()), directory/'reservations.jsonl',
        timeout_seconds=frozen['timeout_seconds'])
    modes = {mode:ModeBudget(mode,global_budget,frozen['per_mode_call_limit'] - used[mode]) for mode in MODES}
    root = REGISTRY.resolve().parents[2]
    sources = {Path(__file__),REGISTRY,Path('scripts/evaluate_investigation_orders.py'),
        Path('evals/vertical_slice/runner.py'),Path('evals/reply_modes/runner.py'),
        Path('evals/progress_alignment/runner.py'),Path('tests/fakes_runtime.py'),
        Path('tests/opening_fixtures.py'),Path('tests/room_state_fixtures.py'),Path('tests/memory_fixtures.py')}
    sources.update((root/'src_test').rglob('*.py'))
    manifest = {'run_id':run_id,'registry':frozen,'registry_hash':digest(frozen),'status':'running',
        'director_max_model_calls':DIRECTOR_MAX_MODEL_CALLS,
        'samples':[],'external_precharges':0,'mode_precharges':{mode:0 for mode in MODES},
        'storage':'isolated_transactional_memory','transport':'in_process_ASGI_test_consumer',
        'raw_reasoning_saved':False,'actual_human_or_browser_delivery':False,'semantic_review':'pending',
        'source_sha256':{p.resolve().relative_to(root).as_posix():sha256(p.read_bytes()).hexdigest()
            for p in sorted(sources)}}
    if previous is not None:
        manifest['prior_budget'] = previous
        manifest['remaining_limits'] = {'global': global_budget.limit, **{m: modes[m].limit for m in MODES}}
    if additional_pair:
        manifest['additional_pair'] = True
        if previous.get('additional_pair_number') == 1:
            manifest['additional_pair_number'] = 2
    selected_modes = {mode:evaluation_mode_settings(settings, mode) for mode in MODES}
    manifest['role_configuration']={mode:{role:{'model':config.model,'thinking_mode':mode,
        'temperature':config.temperature,'timeout_seconds':config.timeout_seconds,'json_mode':config.json_mode,
        'max_output_tokens':config.max_output_tokens} for role,config in zip(ROLES,(
            selected.director,selected.review,selected.narration,selected.review))}
        for mode,selected in selected_modes.items()}
    write_json(directory/'manifest.json',manifest)
    for index,case in enumerate(frozen['trajectories']):
        for mode in (MODES if index%2==0 else MODES[::-1]):
            selected = selected_modes[mode]
            sample_id = mode+'_'+case['id']
            budget = ModeBudget(sample_id,modes[mode],frozen['per_journey_call_limit'])
            models = []
            def builder(fixture,trajectory):
                models.extend(CapturedModel(config,role,sample_id,directory,budget)
                    for role,config in zip(ROLES,(selected.director,selected.review,selected.narration,selected.review)))
                return tuple(models)
            sample = {'sample_id':sample_id,'mode':mode,'trajectory_id':case['id']}
            try:
                database = MemoryDatabase()
                sample.update(status='observed',result=run_journey(database.work,selected,case,builder,
                    save=lambda name,value:write_json(directory/(sample_id+'_'+name+'.json'),value)))
            except Exception as error:
                sample.update(status='interrupted',error_type=type(error).__name__)
            sample['external_precharges']=budget.reserved
            sample['role_calls']={role:len(model.calls) for role,model in zip(ROLES,models)}
            manifest['samples'].append(sample)
            manifest['external_precharges']=global_budget.reserved
            manifest['mode_precharges']={m:b.reserved for m,b in modes.items()}
            write_json(directory/'manifest.json',manifest)
    manifest['status']='observed'
    write_json(directory/'manifest.json',manifest)
    return directory,manifest
