"""Multi-turn orchestration checks; no claims about model narrative quality."""
from contextlib import redirect_stdout
from dataclasses import replace
from functools import partial
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from evals.investigation_orders import runner
from evals.investigation_orders.comparison import comparison_plan, run_comparison
from evals.investigation_orders.review import build_summary, review_binding
from evals.progress_alignment.runner import CallBudget
from evals.reply_modes.runner import ModeBudget
from scripts import evaluate_investigation_orders
from src_test.domain.game.director import DirectorModelError, DirectorReply
from tests.director_fixtures import ScriptedDirectorModel
from tests.fakes_runtime import MemoryDatabase
from tests.review_fixtures import review_reply
from tests.test_director_actions import call
from tests.test_game_entry import settings as protocol_settings
from tests.vertical_fixtures import models_for_journey


def settings():
    return replace(protocol_settings(),narration_render_mode='approved_source')


legacy_journey = partial(runner.run_journey, director_semantic_version=4)


class InvestigationOrdersTests(unittest.TestCase):
    def test_thinking_comparison_runs_same_turn_and_records_only_actual_client_ack(self):
        config = replace(settings().director, model="deepseek-flash", api_key="test-only",
                         base_url="https://test.invalid")
        chosen = replace(settings(), director=config, review=config, narration=config)
        seen = []

        def respond(model, messages, tools):
            seen.append((model.settings.thinking_mode, model.max_output_tokens))
            if model.settings.thinking_mode == "disabled":
                raise DirectorModelError(code="test_transport_failure")
            if any(tool["name"] == "propose_turn" for tool in tools):
                response = call("propose_turn", {"action":"问候", "reply":"你礼貌地问候对方。"})
            else:
                response = {"content":json.dumps({"verdict":"approve", "summary":"offline",
                                                   "evidence":["ex_arrival"]})}
            return DirectorReply.model_validate({**response, "input_tokens":10, "output_tokens":3})

        planned = comparison_plan()
        self.assertEqual(planned["modes"], ["provider_default", "disabled"])
        self.assertEqual((planned["per_mode_call_limit"], planned["global_call_limit"]), (12, 24))
        with tempfile.TemporaryDirectory() as root:
            with patch("evals.vertical_slice.runner.CompatibleDirectorModel.respond", autospec=True,
                       side_effect=respond):
                _, manifest = run_comparison(chosen, "d006_thinking_offline", private_root=root)
                with self.assertRaises(FileExistsError):
                    run_comparison(chosen, "d006_thinking_offline", private_root=root)
        self.assertEqual(manifest["mode_precharges"], {"provider_default":2, "disabled":1})
        self.assertEqual(set(seen), {(mode,16_384) for mode in planned["modes"]})
        self.assertEqual(set(manifest["role_configuration"]), set(planned["modes"]))
        for sample in manifest["samples"]:
            step = sample["result"]["steps"][0]
            self.assertEqual(step["action"], "question")
            self.assertGreaterEqual(step["backend_seconds"], 0)
            if sample["mode"] == "disabled":
                self.assertEqual(step["test_client_consumed"], 0)
                self.assertIsNone(step["client_ack_seconds"])
                self.assertIsNone(sample["model_metrics"]["input_tokens"]["total"])
            else:
                self.assertEqual(step["test_client_consumed"], 1)
                self.assertGreaterEqual(step["client_ack_seconds"], step["backend_seconds"])
                self.assertEqual(sample["model_metrics"]["input_tokens"], {"total":20, "measured_calls":2})

    def test_both_orders_complete_three_turns_only_after_authorized_client_receipts(self):
        for case in runner.registry()['trajectories']:
            database=MemoryDatabase();models=[];evidence={}
            def build(fixture,trajectory):
                models.extend(models_for_journey(fixture,{'steps':trajectory['actions']},database=database))
                return tuple(models)
            result=legacy_journey(database.work,settings(),case,build,
                save=lambda name,value:evidence.update({name:value}))
            self.assertEqual(len(result['steps']),3)
            for index,step in enumerate(result['steps']):
                self.assertEqual(step['status'],'completed')
                self.assertEqual(step['publication_status'],'succeeded')
                self.assertEqual((step['settlement_count'],step['test_client_consumed']),(1,1))
                self.assertTrue(step['phase_matches'])
                saved=evidence[str(index)+'_'+step['action']]
                self.assertEqual(saved['snapshot_before_ack']['jobs'][-1]['status'],'queued')
                self.assertEqual(saved['snapshot_after_ack']['jobs'][-1]['status'],'succeeded')
            self.assertEqual([m.calls for m in models],[6,3,0,0])
            requests=json.dumps(models[0].requests,ensure_ascii=False)
            for forbidden in ('"rubric"','"trajectory_id"','respect_free_in_phase_order'):
                self.assertNotIn(forbidden,requests)
            saved=json.dumps(evidence,ensure_ascii=False)
            self.assertNotIn('receipt_token',saved)
            self.assertNotIn('Authorization',saved)
            self.assertFalse(result['actual_human_or_browser_delivery'])

    def test_missing_client_receipt_cannot_be_replaced_by_prepared_output(self):
        database=MemoryDatabase()
        def build(fixture,case):return models_for_journey(fixture,{'steps':case['actions']})
        with patch.object(runner,'consume',return_value=([],None)),self.assertRaises(AssertionError):
            legacy_journey(database.work,settings(),runner.registry()['trajectories'][0],build)
        self.assertEqual(len(database.data['turns']),1)
        self.assertEqual(next(job for job in database.data['jobs'].values() if job.kind=='publication').status,'queued')

    def test_first_review_exposes_relevant_source_or_its_reading_index(self):
        case = runner.registry()['trajectories'][1]
        for linked in (True, False):
            with self.subTest(linked=linked):
                database = MemoryDatabase()
                models = []
                evidence = {}

                def build(fixture, trajectory):
                    models.extend(models_for_journey(fixture, {'steps':trajectory['actions']}, database=database))
                    approval = review_reply(source='ex_talk')
                    if linked:
                        occurrence = models[0].replies[0]['tool_calls'][0]['arguments']['steps'][0]['value']
                        occurrence['definition_id'] = 'event_open_conversation'
                        models[0].replies.insert(0, call('scenario_definition',
                            {'definition_id':'event_open_conversation'}, 'read-event'))
                        models[1].replies[0] = approval
                    else:
                        models[1].replies[:1] = [call('scenario_excerpt', {'excerpt_id':'ex_talk'}), approval]
                    return tuple(models)

                result = legacy_journey(database.work, settings(), case, build,
                    save=lambda name, value:evidence.update({name:value}))
                director = json.loads(models[0].requests[0][1]['content'])
                review = json.loads(models[1].requests[0][1]['content'])['scoped_input']
                self.assertEqual([r['excerpt_id'] for r in director['original_material_not_history']],
                    ['ex_arrival', 'ex_free_order'])
                event_index = review['references']['events']
                self.assertIn('ex_arrival、ex_talk', event_index['event_open_conversation'])
                self.assertNotIn('event_notice_bottle', event_index)
                self.assertNotIn('npc_douglas', director['references']['entities'])
                self.assertNotIn('item_bottle', director['references']['entities'])
                expected_sources = ['ex_arrival', 'ex_free_order']
                if linked:
                    expected_sources.append('ex_talk')
                self.assertEqual([r['excerpt_id'] for r in review['original_material_not_history']], expected_sources)
                turn = evidence['0_question']
                saved_review = next(row['payload'] for row in turn['snapshot_after_ack']['states']
                    if row['namespace']=='director' and 'request_count' in row['payload'])
                self.assertEqual(saved_review['reserved_calls'], 1 if linked else 2)
                self.assertEqual(result['steps'][0]['test_client_consumed'], 1)

    def test_evaluation_can_finish_and_deliver_after_the_sixth_director_call(self):
        database = MemoryDatabase()
        evidence = {}
        base_settings = settings()

        def build(fixture, case):
            models = models_for_journey(fixture, {'steps':case['actions']}, database=database)
            models[0].replies[:0] = [call('scenario_excerpt', {'excerpt_id':'ex_arrival'}, f'read-{index}')
                for index in range(5)]
            return models

        result = legacy_journey(database.work, base_settings, runner.registry()['trajectories'][0], build,
            save=lambda name, value:evidence.update({name:value}))
        first = result['steps'][0]
        states = evidence['0_survey']['snapshot_after_ack']['states']
        record = next(row['payload'] for row in states if row['namespace']=='director'
            and row['payload'].get('staged_proposal') is not None)
        self.assertEqual((record['reserved_calls'], record['profile']['limits']['max_model_calls']), (7, 8))
        self.assertEqual(record['profile']['limits']['max_revisions'], base_settings.max_revisions)
        self.assertEqual((first['settlement_count'], first['test_client_consumed']), (1, 1))
        self.assertEqual(base_settings.max_model_calls, 6)

    def test_stopped_director_does_not_consume_or_start_next_turn(self):
        database=MemoryDatabase()
        def build(fixture,case):
            return (ScriptedDirectorModel([DirectorModelError(code='provider_timeout')]),
                ScriptedDirectorModel([]),ScriptedDirectorModel([]),ScriptedDirectorModel([]))
        with patch.object(runner,'consume',side_effect=AssertionError('must not consume')):
            result=legacy_journey(database.work,settings(),runner.registry()['trajectories'][0],build)
        self.assertEqual(len(result['steps']),1)
        self.assertEqual(result['steps'][0]['prepared_messages'],0)
        self.assertEqual(result['steps'][0]['test_client_consumed'],0)
        self.assertEqual(len(database.data['turns']),1)

    def test_nested_caps_keep_precharge_when_journey_exhausts(self):
        with tempfile.TemporaryDirectory() as folder:
            total=CallBudget(3,Path(folder)/'journal.jsonl')
            mode=ModeBudget('disabled',total,2)
            journey=ModeBudget('sample',mode,1)
            self.assertEqual(journey.reserve('director',[],()),1)
            with self.assertRaises(DirectorModelError):journey.reserve('director',[],())
            self.assertEqual((journey.reserved,mode.reserved,total.reserved),(1,1,1))
            other=ModeBudget('other_sample',mode,2)
            other.reserve('review',[],())
            with self.assertRaises(DirectorModelError):other.reserve('review',[],())
            self.assertEqual(total.reserved,2)

    def test_default_cli_does_not_load_configuration_or_call_model(self):
        output=StringIO()
        with patch('src_test.config.settings.load_settings',side_effect=AssertionError('must not load')),redirect_stdout(output):
            self.assertEqual(evaluate_investigation_orders.main([]),0)
        value=json.loads(output.getvalue())
        self.assertEqual((value['journeys'],value['planned_turns']),(4,12))
        self.assertEqual(value['director_max_model_calls'],8)
        self.assertEqual(value['director_review_max_output_tokens'],16_384)
        self.assertFalse(value['model_called'] or value['database_called'])

    def test_existing_run_refuses_rebilling(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder)/'d006_orders_existing').mkdir()
            with patch.object(runner,'run_journey',side_effect=AssertionError('must not execute')):
                with self.assertRaises(FileExistsError):
                    runner.run_actual(settings(),'d006_orders_existing',private_root=folder)

    def test_followup_inherits_reservations_and_cannot_be_started_twice(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old = root / 'd006_orders_initial'
            old.mkdir()
            manifest = {'run_id': old.name, 'status': 'observed',
                'registry_hash': runner.digest(runner.registry()), 'external_precharges': 25,
                'mode_precharges': {'provider_default': 16, 'disabled': 9}}
            (old / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
            journal = old / 'reservations.jsonl'
            journal.write_text('\n'.join(json.dumps({'reservation': index + 1, 'sample_id': mode + '_test'})
                for index, mode in enumerate(['provider_default'] * 16 + ['disabled'] * 9)), encoding='utf-8')
            original = journal.read_bytes()
            with patch.object(runner, 'run_journey', side_effect=RuntimeError('fixture without external calls')):
                with self.assertRaisesRegex(ValueError, 'cumulative follow-up'):
                    runner.run_actual(settings(), 'd006_orders_reset', private_root=root)
                _, actual = runner.run_actual(settings(), 'd006_orders_next', private_root=root, followup_of=old.name)
                with self.assertRaises(FileExistsError):
                    runner.run_actual(settings(), 'd006_orders_again', private_root=root, followup_of=old.name)
            self.assertEqual(actual['remaining_limits'], {'global': 71, 'provider_default': 32, 'disabled': 39})
            self.assertEqual(actual['prior_budget']['mode_precharges'], manifest['mode_precharges'])
            self.assertEqual(journal.read_bytes(), original)

    def test_additional_pair_keeps_exhausted_history_and_accounts_for_both_modes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old = root / 'd006_orders_exhausted'
            old.mkdir()
            history = {'provider_default':48, 'disabled':28}
            rows = [mode for mode, count in history.items() for _ in range(count)]
            manifest = {'run_id':old.name, 'status':'observed',
                'registry_hash':runner.digest(runner.registry()), 'external_precharges':len(rows),
                'mode_precharges':history}
            (old / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
            journal = old / 'reservations.jsonl'
            journal.write_text('\n'.join(json.dumps({'reservation':i, 'sample_id':mode+'_test'})
                for i, mode in enumerate(rows, 1)), encoding='utf-8')
            original = journal.read_bytes()

            def observe(_work, _settings, case, build, **_options):
                director, review, narrator, _ = build(None, case)
                self.assertEqual((director.delegate.max_output_tokens, review.delegate.max_output_tokens),
                    (16_384, 16_384))
                self.assertEqual(narrator.delegate.max_output_tokens, 8_192)
                director.respond([], ())
                return {'steps':[]}

            with patch.object(runner, 'run_journey', side_effect=observe), patch(
                    'evals.vertical_slice.runner.CompatibleDirectorModel.respond', return_value=DirectorReply()):
                with self.assertRaisesRegex(ValueError, 'cannot run both modes'):
                    runner.run_actual(settings(), 'd006_orders_blocked', private_root=root, followup_of=old.name)
                directory, actual = runner.run_actual(settings(), 'd006_orders_extension', private_root=root,
                    followup_of=old.name, additional_pair=True)
                with self.assertRaisesRegex(ValueError, 'already been used'):
                    runner.run_actual(settings(), 'd006_orders_unregistered', private_root=root,
                        followup_of=directory.name)
                second, next_pair = runner.run_actual(settings(), 'd006_orders_second_extension', private_root=root,
                    followup_of=directory.name, additional_pair=True)
                with self.assertRaisesRegex(ValueError, 'already been used'):
                    runner.run_actual(settings(), 'd006_orders_again', private_root=root,
                        followup_of=second.name, additional_pair=True)

            summary = build_summary(directory, self.make_review(directory, actual))
            self.assertEqual(actual['remaining_limits'], {'global':96, 'provider_default':48, 'disabled':48})
            self.assertEqual(summary['cumulative_mode_precharges'], {'provider_default':50, 'disabled':30})
            second_summary = build_summary(second, self.make_review(second, next_pair))
            self.assertEqual(second_summary['additional_pair_number'], 2)
            self.assertEqual(second_summary['prior_budget']['mode_precharges'], summary['cumulative_mode_precharges'])
            self.assertEqual(second_summary['cumulative_mode_precharges'], {'provider_default':52, 'disabled':32})
            for mode in ('provider_default', 'disabled'):
                configured = actual['role_configuration'][mode]
                self.assertEqual(configured['director']['max_output_tokens'], 16_384)
                self.assertEqual(configured['semantic_review']['max_output_tokens'], 16_384)
            self.assertTrue(summary['additional_pair'])
            self.assertEqual(journal.read_bytes(), original)

    def test_interrupted_samples_preserve_manifest_and_do_not_store_raw_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(runner,'run_journey',side_effect=RuntimeError('PRIVATE_ERROR_TEXT')):
                directory,manifest=runner.run_actual(settings(),'d006_orders_interrupted',private_root=folder)
            self.assertEqual(len(manifest['samples']),4)
            self.assertTrue(all(row['status']=='interrupted' for row in manifest['samples']))
            self.assertEqual(manifest['external_precharges'],0)
            self.assertNotIn('PRIVATE_ERROR_TEXT',(directory/'manifest.json').read_text(encoding='utf-8'))

    def make_review(self,directory,manifest):
        return {'reviewer_kind':'development_agent',**review_binding(directory),'samples':[
            {'sample_id':row['sample_id'],'steps':[],'note':'No model output observed.'} for row in manifest['samples']]}

    def test_offline_review_cannot_turn_incomplete_samples_into_acceptance(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(runner,'run_journey',side_effect=RuntimeError('test interruption')):
                directory,manifest=runner.run_actual(settings(),'d006_orders_review',private_root=folder)
            summary=build_summary(directory,self.make_review(directory,manifest))
            self.assertEqual(summary['acceptance'],'not_passed')
            self.assertEqual(summary['external_precharges'],0)
            self.assertEqual(manifest['director_max_model_calls'],8)
            self.assertEqual(summary['director_max_model_calls'],8)
            self.assertFalse(summary['independent_human_review'])

    def test_offline_review_rejects_changed_manifest_or_missing_annotations(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(runner,'run_journey',side_effect=RuntimeError('test interruption')):
                directory,manifest=runner.run_actual(settings(),'d006_orders_review',private_root=folder)
            annotation=self.make_review(directory,manifest)
            annotation['samples'].pop()
            with self.assertRaises(ValueError):build_summary(directory,annotation)
            annotation=self.make_review(directory,manifest)
            (directory/'manifest.json').write_text('{}',encoding='utf-8')
            with self.assertRaises(ValueError):build_summary(directory,annotation)

    def test_offline_review_refuses_raw_receipt_material_and_changed_capture(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(runner,'run_journey',side_effect=RuntimeError('test interruption')):
                directory,manifest=runner.run_actual(settings(),'d006_orders_review',private_root=folder)
            capture=directory/'unexpected.json';capture.write_text('{}',encoding='utf-8')
            annotation=self.make_review(directory,manifest)
            capture.write_text('{"receipt_token":"private-test-only"}',encoding='utf-8')
            with self.assertRaises(ValueError):build_summary(directory,annotation)
            annotation=self.make_review(directory,manifest)
            with self.assertRaises(ValueError):build_summary(directory,annotation)
