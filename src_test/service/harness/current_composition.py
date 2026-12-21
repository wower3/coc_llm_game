"""Flat current input composer, used only by the offline bundle builder.

No Runner, historical version ladder, database or model adapter is constructed.
Tool parameters and result schemas come from the same classes runtime decodes.
"""
import json
from pathlib import Path

from src_test.domain.game.director import SceneDirectorDraft
from src_test.domain.scenario.preparation import digest
from src_test.domain.scenario.session_copy import SceneConditionResult
from .review_items import REVIEW_DECISION_REPLY
from .short_tools import (SEPARATE_PROMPT_BASE, ROUTED_SCENE_TOOLS,
                          INVESTIGATOR_VALUE_TOOL, specs)
from .skill_packages import load_skill_packages, dsh_skill_packages
from .tool_contracts import CHECK, SCENE_FIND, declarations, skill_text
from .context_manager import encode
from .summary_memory import SummaryMemory
from .versions import load_release

HARNESS = Path('src_test/service/harness')


def compose(root, *, director_tag=None, review_tag=None):
    folder = Path(root) / HARNESS
    recipe = json.loads((folder / 'current_inputs.json').read_text(encoding='utf-8'))
    if recipe['schema'] != 'harness-current-inputs-1':
        raise ValueError('Unsupported current input recipe')

    def text(name):
        path = (folder / 'prompts' / name).resolve()
        if not path.is_relative_to((folder / 'prompts').resolve()):
            raise ValueError('Prompt escapes current sources')
        return path.read_text(encoding='utf-8')

    skills = {}
    for name in recipe['skill_roots']:
        path = (folder / name).resolve()
        if not path.is_relative_to(folder.resolve()):
            raise ValueError('Skill escapes current sources')
        skills.update(load_skill_packages(path))
    skills = dsh_skill_packages(skills)
    skills = {key: {**value, 'instructions': skill_text(value['instructions']),
                    'references': {ref: skill_text(body) for ref, body in value['references'].items()}}
              for key, value in skills.items()
              if key not in ('critical_progress_check', 'critical-progress-check')}
    prompt = '\n\n'.join(text(name).strip() for name in recipe['director'])
    # Offline comparisons follow the registry. A build supplies its candidate tags.
    if director_tag is None or review_tag is None:
        active = load_release(root)["current"]
        director_tag = director_tag or f"scene-director-{active['version']}"
        review_tag = review_tag or f"scene-review-{active['review_version']}"
    tag = director_tag
    entries = declarations(SEPARATE_PROMPT_BASE, history_references=True)
    entries['check'] = CHECK
    entries.pop('find_scenario')
    entries['find_scenario'] = SCENE_FIND
    # Appending matches runtime declaration order and the existing frozen identities.
    entries.pop('propose_turn')
    entries.update(ROUTED_SCENE_TOOLS)
    variants = {}
    from itertools import product
    for flags in product((False, True), repeat=4):
        knowledge, memory, sharing, value = flags
        public = {name: entry for name, entry in entries.items()
                  if (knowledge or name != 'runtime_knowledge') and (memory or name != 'run_script')}
        if value:
            # This tool originally precedes the routed tools in the public declaration order.
            routed = {name: public.pop(name) for name in ('find_scenario', *ROUTED_SCENE_TOOLS)}
            public.update(declarations(INVESTIGATOR_VALUE_TOOL))
            public.update(routed)
        tools = specs(public, auto_bind=True)
        variants[''.join(str(int(flag)) for flag in flags)] = {
            'prompt': prompt, 'skills': skills, 'tools': list(tools),
            'profile': {'prompt_hash': digest([prompt, skills, tag]),
                        'tools_hash': digest([tools, skills]),
                        'schema_hash': digest(SceneDirectorDraft.model_json_schema())}}
    review_prompt = '\n\n'.join(text(name).strip() for name in recipe['review'])
    fact_summary = text(recipe['fact_summary']).strip()
    review_schema = REVIEW_DECISION_REPLY.json_schema()
    return {
        'director': variants, 'director_tag': tag,
        'context': ('\n'.join(text(name) for name in recipe['context']) + '\n' + text('summary_memory.md')
                    + '\n记忆能力限制：\n' + encode(SummaryMemory().limits.model_dump())),
        'auxiliary': {'context.base.md': '\n'.join(text(name) for name in recipe['context']),
                      'summary.memory.md': text('summary_memory.md'),
                      'narration.context.md': text('narration_context_v3.md'),
                      'narration.review.md': text('narration_output_review_v2.md')},
        'director_schema': SceneDirectorDraft.model_json_schema(),
        'review_prompt': review_prompt, 'fact_summary': fact_summary, 'review_tools': [],
        'review_schema': review_schema,
        'review_tag': review_tag,
        'review_profile': {'prompt_hash': digest([review_prompt, fact_summary, review_tag]),
                           'tools_hash': digest(()), 'schema_hash': digest(review_schema)},
        'condition': text(recipe['condition']),
        'condition_legacy': text(recipe['condition_legacy']),
        'condition_path': text(recipe['condition_path']),
        'condition_schema': SceneConditionResult.model_json_schema(),
    }
