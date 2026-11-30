"""Bind manual semantic notes to captures and export explicit safe fields only."""

from collections import Counter
import json
from pathlib import Path

from evals.harness_comparison.review import read,sha,reject_reasoning,JUDGMENTS
from src_test.domain.scenario.preparation import digest


def summary(directory):
    directory=Path(directory);manifest=read(directory/'manifest.json');manual=read(directory/'semantic_review.json')
    frozen=manifest['registry']
    if (manifest['status']!='observed' or digest(frozen)!=manifest['registry_hash']
            or sha(directory/'manifest.json')!=manual['manifest_sha256']
            or manual['registry_hash']!=manifest['registry_hash']
            or manual['reviewer_kind']!='development_agent_manual_review'
            or manual.get('raw_reasoning_reviewed') is not False):
        raise ValueError('review provenance disagrees')
    annotations={row['sample_id']:row for row in manual['samples']}
    if len(annotations)!=len(manual['samples']) or set(annotations)!={s['sample_id'] for s in manifest['samples']}:
        raise ValueError('one annotation per sample required')
    journal_path=directory/'reservations.jsonl'
    journal=[json.loads(line) for line in journal_path.read_text(encoding='utf-8').splitlines()] if journal_path.exists() else []
    if [r['reservation'] for r in journal]!=list(range(1,len(journal)+1)) or len(journal)!=manifest['external_precharges']:
        raise ValueError('journal disagrees')
    if len(journal)>frozen['global_call_limit']:raise ValueError('global cap exceeded')
    index={r['reservation']:r for r in journal};seen=[];call_hashes={};safe=[]
    usage={m:Counter() for m in frozen['modes']}
    for row in manifest['samples']:
        sid=row['sample_id'];note=annotations[sid]
        name=sid+'_evidence.json';evidence=read(directory/name)
        if note['sample_digest']!=digest(row) or note['evidence_sha256']!=sha(directory/name) or note['judgment'] not in JUDGMENTS:
            raise ValueError('sample evidence or annotation changed')
        projected={k:v for k,v in evidence.items() if k not in ('input_packet','narration_work','prepared_messages','approved_texts')}
        if projected!=row:raise ValueError('manifest and evidence disagree')
        roles=('output_review',) if row['kind']=='fixed' else ('narrator','output_review')
        reservations=[];role_calls={}
        for role in roles:
            file=directory/(sid+'_'+role+'.json')
            if not file.exists():continue
            captured=read(file);reject_reasoning(captured)
            call_hashes[file.name]=sha(file)
            if manual['call_file_sha256'].get(file.name)!=call_hashes[file.name]:raise ValueError('capture changed after review')
            role_calls[role]=len(captured['calls'])
            for call in captured['calls']:
                item=index[call['reservation']]
                if (item['sample_id']!=row['mode']+'_'+sid+'_'+role or item['input_hash']!=call['request_hash']
                        or item['tools_hash']!=digest(call['tools'])):raise ValueError('request capture disagrees')
                reservations.append(call['reservation']);reply=call.get('reply',{})
                metrics=usage[row['mode']]
                metrics['external_precharges']+=1;metrics['failed_requests']+=call['status']=='failed'
                metrics['reported_input_tokens']+=reply.get('input_tokens') or 0
                metrics['reported_output_tokens']+=reply.get('output_tokens') or 0
                metrics['reported_reasoning_tokens']+=reply.get('reasoning_tokens') or 0
                metrics['responses_with_reasoning']+=bool(reply.get('reasoning_present'))
        cap=frozen['fixed_sample_limit'] if row['kind']=='fixed' else frozen['natural_sample_limit']
        if len(reservations)!=row['external_precharges'] or len(reservations)>cap:raise ValueError('sample call cap disagrees')
        seen.extend(reservations)
        result={key:row[key] for key in ('sample_id','kind','mode','status','external_precharges')}
        result.update({key:row[key] for key in ('case_id','replay_id','verdict','world_unchanged','profile_hash','error_code','error_type') if key in row})
        result.update(judgment=note['judgment'],note=note['note'],sample_digest=digest(row),evidence_sha256=note['evidence_sha256'],role_calls=role_calls)
        if row['kind']=='fixed':
            value=row.get('evaluation',{}).get('result',{})
            result['issue_categories']=[i['category'] for i in value.get('issues',[])]
            result['coverage_present']=bool(value.get('coverage'))
        else:
            work=evidence.get('narration_work',{})
            result['narration_modes']=[g['status'] for g in work.get('groups',[])]
            result['revisions']=work.get('revisions');result['format_revisions']=work.get('format_revisions')
            result['prepared_messages']=len(evidence.get('prepared_messages',[]))
            result['final_text_sha256']=[digest(m['payload']['text']) for m in evidence.get('prepared_messages',[])]
            result['fallback_groups']=row.get('outcome',{}).get('fallback_groups')
        safe.append(result)
    if sorted(seen)!=list(index) or set(call_hashes)!=set(manual['call_file_sha256']):raise ValueError('incomplete capture set')
    if {m:v['external_precharges'] for m,v in usage.items()}!=manifest['mode_precharges']:
        raise ValueError('mode counts disagree')
    if any(v['external_precharges']>frozen['per_mode_limit'] for v in usage.values()):raise ValueError('mode cap exceeded')
    return {'run_id':manifest['run_id'],'suite_version':frozen['suite_version'],'registry_hash':manifest['registry_hash'],
        'manifest_sha256':manual['manifest_sha256'],'reviewer_kind':manual['reviewer_kind'],'independent_human_review':False,
        'new_scenario_confirmation':False,'source_kind':frozen['source_kind'],'actual_delivery':False,'raw_reasoning_saved':False,
        'external_precharges':len(journal),'mode_usage':{m:dict(v) for m,v in usage.items()},
        'requested_role_configuration':manifest['role_configuration'],'samples':safe,'call_file_sha256':call_hashes,
        'not_a_causal_or_statistical_mode_comparison':True,'usage_completeness':'parsed_responses_only_not_a_complete_bill'}
