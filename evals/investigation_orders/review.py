"""Offline evidence binding and safe export; semantic judgments remain explicit."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from src_test.domain.scenario.preparation import digest


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def review_binding(directory):
    directory=Path(directory)
    return {'manifest_sha256':sha256((directory/'manifest.json').read_bytes()).hexdigest(),
        'journal_sha256':sha256((directory/'reservations.jsonl').read_bytes()).hexdigest()
            if (directory/'reservations.jsonl').exists() else None,
        'evidence_sha256':{p.name:sha256(p.read_bytes()).hexdigest() for p in sorted(directory.glob('*.json'))
            if p.name not in ('manifest.json','manual_review.json')}}


def build_summary(directory, annotations):
    directory=Path(directory)
    if any(annotations.get(key)!=value for key,value in review_binding(directory).items()):
        raise ValueError('manual review is not bound to current evidence')
    if annotations.get('reviewer_kind')!='development_agent':
        raise ValueError('this export cannot claim independent human review')
    manifest=read(directory/'manifest.json')
    frozen=manifest['registry']
    if manifest['status']!='observed' or digest(frozen)!=manifest['registry_hash']:
        raise ValueError('incomplete or changed observation')
    manual={row['sample_id']:row for row in annotations['samples']}
    if len(manual)!=len(annotations['samples']) or set(manual)!={s['sample_id'] for s in manifest['samples']}:
        raise ValueError('manual sample coverage disagrees')
    journal=directory/'reservations.jsonl'
    reservations=[json.loads(line) for line in journal.read_text(encoding='utf-8').splitlines()] if journal.exists() else []
    expected=list(range(1,manifest['external_precharges']+1))
    if [row['reservation'] for row in reservations]!=expected:
        raise ValueError('reservation journal disagrees')
    calls=[];usage=defaultdict(Counter)
    def check_private_keys(value):
        if isinstance(value,dict):
            if set(value)&{'reasoning_content','receipt_token','api_key','Authorization'}:
                raise ValueError('private transport material in evidence')
            for child in value.values():check_private_keys(child)
        elif isinstance(value,list):
            for child in value:check_private_keys(child)
    for name in annotations['evidence_sha256']:
        data=read(directory/name)
        check_private_keys(data)
        if 'calls' not in data:
            continue
        mode=next((m for m in frozen['modes'] if name.startswith(m+'_')),None)
        if mode is None:
            raise ValueError('unscoped model capture')
        for call in data['calls']:
            calls.append(call['reservation']);usage[mode]['precharges']+=1
            usage[mode][call['status']]+=1
            reply=call.get('reply',{})
            usage[mode]['responses_with_reasoning']+=bool(reply.get('reasoning_present'))
            for label in ('input_tokens','output_tokens','reasoning_tokens'):
                usage[mode][label]+=reply.get(label) or 0
    if sorted(calls)!=expected or len(calls)!=len(set(calls)):
        raise ValueError('missing or duplicated call evidence')
    historical=manifest.get('prior_budget',{})
    previous=historical.get('mode_precharges',dict.fromkeys(frozen['modes'],0))
    additional_pair=manifest.get('additional_pair',False)
    pair_number=manifest.get('additional_pair_number',int(additional_pair))
    if (pair_number not in (0,1,2) or bool(pair_number)!=additional_pair
            or additional_pair and not historical
            or historical.get('additional_pair_number',0)!=max(0,pair_number-1)):
        raise ValueError('paired budget or historical binding disagrees')
    previous_windows=max(1,pair_number)
    if (set(previous)!=set(frozen['modes'])
            or any(type(n) is not int or not 0<=n<=previous_windows*frozen['per_mode_call_limit']
                for n in previous.values()) or sum(previous.values())>previous_windows*frozen['global_call_limit']):
        raise ValueError('historical budget or accounting disagrees')
    charged_before=dict.fromkeys(frozen['modes'],0) if additional_pair else previous
    if len(calls)+sum(charged_before.values())>frozen['global_call_limit']:
        raise ValueError('global cap exceeded')
    for mode in frozen['modes']:
        if (usage[mode]['precharges']!=manifest['mode_precharges'][mode]
                or usage[mode]['precharges']+charged_before[mode]>frozen['per_mode_call_limit']):
            raise ValueError('mode cap or accounting disagrees')
    samples=[]
    for sample in manifest['samples']:
        annotation=manual[sample['sample_id']]
        steps=sample.get('result',{}).get('steps',[])
        notes=annotation['steps']
        if len(steps)!=len(notes) or sample['external_precharges']>frozen['per_journey_call_limit']:
            raise ValueError('step review or journey cap disagrees')
        public=[]
        for index,(step,note) in enumerate(zip(steps,notes)):
            if note['action']!=step['action'] or note['judgment'] not in ('pass','fail','uncertain','not_observed') or not note['note']:
                raise ValueError('explicit semantic judgment required')
            evidence=read(directory/(sample['sample_id']+'_'+str(index)+'_'+step['action']+'.json'))
            state=evidence.get('snapshot_after_ack',evidence['snapshot_before_ack'])
            turn=evidence['view']['turn_id']
            errors=sorted({s['payload']['error_code'] for s in state['states']
                if s['namespace']=='director' and s['payload'].get('turn_id')==turn and s['payload'].get('error_code')})
            if 'snapshot_sha256' in step and digest(state)!=step['snapshot_sha256']:
                raise ValueError('step snapshot changed')
            public.append({**step,'judgment':note['judgment'],'review_note':note['note'],'error_codes':errors})
        completed=sum(step.get('publication_status')=='succeeded' for step in steps)
        planned=sample.get('result',{}).get('planned_steps',len(next(c for c in frozen['trajectories'] if c['id']==sample['trajectory_id'])['actions']))
        samples.append({'sample_id':sample['sample_id'],'mode':sample['mode'],
            'trajectory_id':sample['trajectory_id'],'collection_status':sample['status'],
            'external_precharges':sample['external_precharges'],'role_calls':sample['role_calls'],
            'completed_turns':completed,'planned_turns':planned,'journey_completed':completed==planned,
            'review_note':annotation['note'],'steps':public})
    summary = {'run_id':manifest['run_id'],'suite_version':frozen['suite_version'],'registry_hash':manifest['registry_hash'],
        **review_binding(directory),'collection_status':'observed',
        'acceptance':'not_passed' if any(not s['journey_completed'] for s in samples) else 'requires_semantic_judgment',
        'reviewer_kind':'development_agent','independent_human_review':False,'new_scenario_confirmation':False,
        'external_precharges':len(calls),'mode_usage':dict(usage),'requested_role_configuration':manifest['role_configuration'],
        'prior_budget':manifest.get('prior_budget'),
        'cumulative_mode_precharges':{m:previous[m]+usage[m]['precharges'] for m in frozen['modes']},
        'samples':samples,'storage':manifest['storage'],'transport':manifest['transport'],
        'raw_reasoning_saved':False,'actual_human_or_browser_delivery':False,
        'not_a_statistical_or_causal_mode_comparison':True,
        'token_usage_scope':'returned_responses_only; failed_responses_may_omit_usage',
        'source_sha256':manifest['source_sha256']}
    if 'director_max_model_calls' in manifest:
        summary['director_max_model_calls'] = manifest['director_max_model_calls']
    if additional_pair:
        summary['additional_pair'] = True
    if pair_number == 2:
        summary['additional_pair_number'] = pair_number
    return summary
