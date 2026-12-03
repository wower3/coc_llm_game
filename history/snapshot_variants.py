"""Freeze scene mounting variants and legacy identity maps without editing released snapshots."""
import argparse
from hashlib import sha256
from itertools import product
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from history.harness import prompt_source, versions
from history.harness.director_runner import DirectorRunner
from src_test.service.harness.director_actions import DirectorActions
from history.harness.semantic_reviewer import SemanticReviewer
from src_test.service.harness.summary_context import SummaryContextManager
from src_test.service.check_service import CheckService
from tests.director_fixtures import ScriptedDirectorModel
from tests.fakes_runtime import MemoryDatabase

SCHEMA = 'harness-scene-variants-1'
OUTPUT = ROOT / 'history/harness/assembled/variants'


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def static(profile):
    return {key: value for key, value in profile.model_dump(mode='json').items()
            if key not in ('model', 'configuration_hash', 'limits')}


def build():
    blobs = {}
    def blob(value):
        content = encoded(value)
        key = sha256(content.encode('utf-8')).hexdigest()
        blobs[key] = content
        return key
    def profiles(runner):
        return {key: static(value) for key, value in vars(runner).items()
                if key.endswith('_profile') and value is not None and hasattr(value, 'model_dump')}
    table = {'schema': SCHEMA, 'source_manifests': {}, 'directors': {}, 'reviews': {}}
    database = MemoryDatabase()
    with patch.dict(os.environ, {prompt_source.MODE_ENV: 'code'}):
        for version in versions.savepoint_versions():
            manifest = prompt_source.ROOT / f'v{version}' / 'manifest.json'
            table['source_manifests'][str(version)] = sha256(manifest.read_text(encoding='utf-8').encode('utf-8')).hexdigest()
            for progress, contracts, *flags in product((False, True), repeat=6):
                knowledge, memory, sharing, investigator = flags
                runner = DirectorRunner(database.work, ScriptedDirectorModel([]),
                    contexts=SummaryContextManager(database.work), actions=DirectorActions(database.work, checks=CheckService(database.work, require_protocol=True)),
                    enable_progress_skill=progress, semantic_view=True, semantic_version=version,
                    mount_runtime_knowledge=knowledge, mount_memory=memory,
                    mount_knowledge_sharing=sharing, direct_investigator_value=investigator,
                    tool_contracts_v2=contracts)
                maps = {name: [[list(key), static(value)] for key, value in getattr(runner, name).items()]
                        for name in ('tool_profiles', 'brief_tool_profiles', 'short_reference_profiles',
                                     'paced_profiles', 'required_check_profiles', 'agent_push_profiles')}
                entry = {'prompt': blob(runner.prompt), 'tools': blob(list(runner.tools)),
                         'skills': blob(runner.skill_packages), 'profile': static(runner.profile),
                         'profiles': blob(profiles(runner)), 'maps': blob(maps)}
                key = f"{version}:{int(progress)}:{int(contracts)}:" + ''.join(str(int(flag)) for flag in flags)
                table['directors'][key] = entry
            review_version = versions.review_version_for(version)
            for guidance in (False, True):
                reviewer = SemanticReviewer(database.work, ScriptedDirectorModel([]), semantic_view=True,
                    semantic_version=review_version, contract_guidance=guidance, snapshot_version=version)
                table['reviews'][f'{review_version}:{int(guidance)}'] = {'profile': static(reviewer.profile),
                    'prompt': blob(reviewer.prompt), 'tools': blob(list(reviewer.tools)),
                    'schema': blob(reviewer.schema), 'fact_summary': blob(reviewer.fact_summary_prompt),
                    'profiles': blob(profiles(reviewer))}
    return table, blobs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--write', type=Path)
    action.add_argument('--verify', type=Path)
    args = parser.parse_args()
    table, blobs = build()
    folder = args.write or args.verify
    if args.write:
        (folder / 'objects').mkdir(parents=True, exist_ok=True)
        for key, content in blobs.items():
            (folder / 'objects' / (key + '.json')).write_text(content, encoding='utf-8', newline='\n')
        (folder / 'index.json').write_text(encoded(table), encoding='utf-8', newline='\n')
    else:
        assert (folder / 'index.json').read_text(encoding='utf-8') == encoded(table), 'variant index differs from generator'
        assert all((folder / 'objects' / (key + '.json')).read_text(encoding='utf-8') == value for key, value in blobs.items()), 'variant object differs from generator'
    print(json.dumps({'directors': len(table['directors']), 'reviews': len(table['reviews']),
                      'objects': len(blobs), 'bytes': sum(len(v.encode('utf-8')) for v in blobs.values()),
                      'mode': 'write' if args.write else 'verify'}))


if __name__ == '__main__':
    raise SystemExit('Retired by CHG-291; use scripts/snapshot_prompts.py to verify the current package.')
