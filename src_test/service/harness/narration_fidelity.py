"""Text accounting only: Agent judges meaning; code validates coverage and refs."""

import re

from src_test.domain.game.narration_work import NarrationLimit


FIDELITY_POLICY={
    'version':'narration-fidelity-1',
    'current_disclosures_define_facts':True,
    'history_is_context_not_new_authorization':True,
    'expression_may_change_without_adding_or_removing_assertions':True,
    'minor_actions_and_atmosphere_still_require_entailment':True,
    'no_new_director_decisions':True,
}


def review_units(text):
    # Ordinary punctuation boundaries, independent of scenario, entities or verbs.
    units=[m.group().strip() for m in re.finditer(r'[^。！？!?；;\n]+[。！？!?；;]*|[。！？!?；;]+',text)]
    units=[value for value in units if value]
    if len(units)>128:raise NarrationLimit('output_review_unit_budget')
    return [{'unit_id':f'u{i:03d}','text':value} for i,value in enumerate(units,1)]


def review_packet(data,draft,history=()):
    return {'authorized_input':data,'additional_authorized_history':list(history),
        'unapproved_narration':draft,'review_units':review_units(draft)}


def validation_paths(result,data,draft,history=()):
    current={v['ref'] for v in data['current_approved_disclosures']}
    allowed=current|{v['ref'] for v in data['approved_history_not_delivery_log']}|{v['ref'] for v in history}
    paths=[]
    refs=[*result.supporting_refs,*(r for issue in result.issues for r in issue.supporting_refs)]
    if any(r not in allowed for r in refs):paths.append('review.references.not_provided')
    if any(i.quote and i.quote not in draft for i in result.issues):paths.append('review.quote.not_in_candidate')
    if result.coverage is not None:
        units=result.coverage.unit_checks;disclosures=result.coverage.disclosure_checks
        if any(r not in allowed for unit in units for r in unit.supporting_refs):paths.append('coverage.references.not_provided')
        if any(item.ref not in current for item in disclosures):paths.append('coverage.disclosure.not_current')
    if result.verdict=='approve':
        if not current.intersection(result.supporting_refs):paths.append('review.approval.current_source_required')
        if result.coverage is None:paths.append('coverage.required_for_approval')
        else:
            expected={u['unit_id'] for u in review_units(draft)}
            unit_ids=[u.unit_id for u in units]
            if len(unit_ids)!=len(set(unit_ids)) or set(unit_ids)!=expected:paths.append('coverage.units.complete_once_required')
            disclosure_refs=[d.ref for d in disclosures]
            if len(disclosure_refs)!=len(set(disclosure_refs)) or set(disclosure_refs)!=current:
                paths.append('coverage.disclosures.complete_once_required')
            if any(u.relation not in ('supported','expression_only') or not u.supporting_refs for u in units):
                paths.append('coverage.approval.has_addition_uncertainty_or_no_source')
            if any(d.status!='preserved' for d in disclosures):paths.append('coverage.approval.has_omission_or_uncertainty')
    return tuple(paths)
