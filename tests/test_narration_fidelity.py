"""Coverage is integrity accounting; semantic judgments remain model decisions."""

from copy import deepcopy
import json
from pathlib import Path
import unittest

from src_test.domain.game.narration_work import OutputReview,NarrationLimit,NarrationLimits
from src_test.domain.scenario.preparation import digest
from src_test.service.harness.narration_fidelity import review_packet,review_units,validation_paths
from src_test.service.harness.narration_runner import NarrationRunner
from tests.director_fixtures import ScriptedDirectorModel
from tests.narration_fixtures import memory_context


def approval(data,draft):
    ref=data['current_approved_disclosures'][0]['ref']
    return {'verdict':'approve','summary':'Explicit protocol double, not actual semantics.','issues':[],
        'supporting_refs':[ref],'coverage':{
        'unit_checks':[{'unit_id':u['unit_id'],'relation':'supported','supporting_refs':[ref],
            'explanation':'Explicit protocol accounting.'} for u in review_units(draft)],
        'disclosure_checks':[{'ref':s['ref'],'status':'preserved','explanation':'Explicit protocol accounting.'}
            for s in data['current_approved_disclosures']]}}


class NarrationFidelityTests(unittest.TestCase):
    def setUp(self):
        self.data={'current_approved_disclosures':[{'ref':'approved-a','text':'他在整理杂草。'}],
            'approved_history_not_delivery_log':[],'expression':{'audience_form':'single_character'}}
        self.draft='他在整理杂草。\n你仍在原地。'

    def paths(self,value):return validation_paths(OutputReview.model_validate(value),self.data,self.draft)

    def test_units_cover_unicode_nonwhitespace_without_semantic_keyword_routing(self):
        units=review_units('  他蹲下。\n未来生物？你已知道！ ')
        self.assertEqual([u['text'] for u in units],['他蹲下。','未来生物？','你已知道！'])
        self.assertEqual([u['unit_id'] for u in units],['u001','u002','u003'])
        self.assertEqual(review_units(' \n '),[])
        with self.assertRaises(NarrationLimit):review_units('甲。'*129)

    def test_old_review_serialization_hash_remains_identical_but_new_approval_requires_coverage(self):
        old={'verdict':'approve','summary':'legacy approved','issues':[],'supporting_refs':['approved-a']}
        parsed=OutputReview.model_validate(old)
        self.assertEqual(parsed.model_dump(mode='json'),old)
        self.assertEqual(digest(parsed.model_dump(mode='json')),digest(old))
        self.assertIn('coverage.required_for_approval',self.paths(old))

    def test_actual_c013_stored_output_reviews_remain_serializable_without_new_fields(self):
        paths=list(Path('.local/agent_evaluations/c013_20261105_run1').glob('*journey*_evidence.json'))
        if not paths:self.skipTest('private historical evidence not available')
        count=0
        for p in paths:
            snapshot=json.loads(p.read_text(encoding='utf-8'))['snapshot']
            for state in snapshot['states']:
                if state['payload'].get('schema_version')=='narration-work-1':
                    for group in state['payload']['groups']:
                        for evaluation in group['evaluations']:
                            old=evaluation['result'];count+=1
                            self.assertEqual(OutputReview.model_validate(old).model_dump(mode='json'),old)
        self.assertGreater(count,0)

    def test_missing_duplicate_and_fabricated_units_cannot_approve(self):
        good=approval(self.data,self.draft)
        self.assertEqual(self.paths(good),())
        for value in (good['coverage']['unit_checks'][:1],good['coverage']['unit_checks']*2,
                      [dict(good['coverage']['unit_checks'][0],unit_id='invented')]):
            bad=deepcopy(good);bad['coverage']['unit_checks']=value
            self.assertIn('coverage.units.complete_once_required',self.paths(bad))

    def test_missing_disclosure_or_unprovided_ref_cannot_approve(self):
        good=approval(self.data,self.draft)
        bad=deepcopy(good);bad['coverage']['disclosure_checks']=[]
        self.assertIn('coverage.disclosures.complete_once_required',self.paths(bad))
        bad=deepcopy(good);bad['coverage']['unit_checks'][0]['supporting_refs']=['private-other-audience']
        self.assertIn('coverage.references.not_provided',self.paths(bad))

    def test_approve_cannot_coexist_with_declared_addition_or_omission(self):
        for relation in ('addition','uncertain'):
            bad=approval(self.data,self.draft);bad['coverage']['unit_checks'][0]['relation']=relation
            self.assertIn('coverage.approval.has_addition_uncertainty_or_no_source',self.paths(bad))
        bad=approval(self.data,self.draft);bad['coverage']['disclosure_checks'][0]['status']='omitted'
        self.assertIn('coverage.approval.has_omission_or_uncertainty',self.paths(bad))

    def test_clear_source_problem_can_stop_without_unnecessary_full_coverage(self):
        value={'verdict':'uncertain','summary':'Source conflict.','supporting_refs':['approved-a'],
            'issues':[{'category':'source_problem','explanation':'Unresolved source.','revision_hint':'Need source review.'}]}
        self.assertEqual(self.paths(value),())

    def test_packet_contains_same_authorized_material_and_candidate_without_gm_data(self):
        packet=review_packet(self.data,self.draft)
        self.assertEqual(packet['authorized_input'],self.data)
        self.assertEqual(packet['unapproved_narration'],self.draft)
        self.assertEqual(len(packet['review_units']),2)
        self.assertNotIn('director',packet)

    def test_missing_coverage_hits_finite_format_cap_and_copies_only_approved_source(self):
        db,_,_,_,execution,_=memory_context()
        from src_test.service.harness.narration_context import NarrationContextManager
        frame=NarrationContextManager(db.work).build(execution.claim,character_ids=('actor-a',))
        source=frame.data['current_approved_disclosures'][0]
        draft='This adds an unapproved event.'
        old={'verdict':'approve','summary':'Bare approval is insufficient.','issues':[],'supporting_refs':[source['ref']]}
        model=ScriptedDirectorModel([{'content':draft}])
        reviewer=ScriptedDirectorModel([{'content':json.dumps(old)}]*2)
        result=NarrationRunner(db.work,model,reviewer,limits=NarrationLimits(max_format_revisions=1),render_mode='model_rewrite').run(execution)
        self.assertEqual(result.fallback_groups,1)
        self.assertEqual(reviewer.calls,2)
        messages=list(db.data['outbox'].values())
        self.assertEqual(messages[0].payload['text'],source['text'])
        self.assertNotIn('coverage',messages[0].payload)

    def test_coverage_cannot_be_reused_for_a_changed_candidate(self):
        value=OutputReview.model_validate(approval(self.data,self.draft))
        changed=self.draft+'他又走开了。'
        self.assertIn('coverage.units.complete_once_required',validation_paths(value,self.data,changed))
