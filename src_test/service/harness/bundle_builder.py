"""Build, inspect and atomically select the single current development bundle."""
from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
from itertools import product
import json
import os
from pathlib import Path
import shutil
from uuid import uuid4

from src_test.domain.scenario.preparation import digest
from . import prompt_source, versions
from .current_composition import HARNESS, compose


class BundleError(ValueError):
    pass


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def text_hash(text):
    return sha256(text.encode('utf-8')).hexdigest()


def json_hash(value):
    return text_hash(json.dumps(value, ensure_ascii=False, sort_keys=True))


def write_text(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding='utf-8', newline='\n')


def write_json(path, value):
    write_text(path, json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + '\n')


def files(folder):
    """Reject links, and bind normalized UTF-8 text across Windows checkouts."""
    folder = Path(folder).resolve()
    result = {}
    for path in sorted(folder.rglob('*')):
        if path.is_symlink() or not path.resolve().is_relative_to(folder):
            raise BundleError('Bundle may not contain links or external paths')
        if path.is_file():
            result[path.relative_to(folder).as_posix()] = text_hash(path.read_text(encoding='utf-8'))
    return result


def inputs(root):
    """Track source text, skill resources, and executable schema/composition dependencies."""
    root = Path(root).resolve()
    recipe = read_json(root / HARNESS / 'current_inputs.json')
    paths = {HARNESS / 'current_inputs.json'}
    names = [*recipe['director'], *recipe['context'], *recipe['review'], recipe['fact_summary'],
             recipe['condition'], recipe['condition_legacy'], recipe['condition_path'], 'summary_memory.md',
             'narration_context_v3.md', 'narration_output_review_v2.md']
    paths.update(HARNESS / 'prompts' / name for name in names)
    for name in recipe['skill_roots']:
        paths.update(path.relative_to(root) for path in (root / HARNESS / name).rglob('*')
                     if path.is_file() and '__pycache__' not in path.parts)
    # Conservative code binding: changing implementation after building requires rebuilding.
    paths.update(path.relative_to(root) for path in (root / 'src_test').rglob('*.py'))
    result = {}
    for relative in sorted(paths):
        path = root / relative
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise BundleError('Source escapes repository')
        result[relative.as_posix()] = text_hash(path.read_text(encoding='utf-8'))
    return result


def _manifest(root, release):
    entry = release['current']
    return read_json(Path(root) / entry['package'] / f"v{entry['version']}" / 'manifest.json')


def expected_source(root, release, version):
    current = release['current']
    old = prompt_source.load_package(Path(root) / current['package'], current['version'])
    director_tag = old.director.prompt_hash_tag if version == current['version'] else f'scene-director-{version}'
    source = compose(root, director_tag=director_tag, review_tag=_manifest(root, release)['review'].get('prompt_hash_tag'))
    review_changed = (source['review_prompt'], source['fact_summary'], source['review_schema'], source['context']) != (
        old.review.prompt, old.review.fact_summary, old.review.schema, old.director.context)
    review_version = current['review_version'] + int(review_changed)
    if review_changed:
        source = compose(root, director_tag=director_tag,
                         review_tag=f'scene-review-{review_version}')
    return source, review_version


def build(root, output, *, version=None):
    root, output = Path(root).resolve(), Path(output).resolve()
    release = versions.load_release(root)
    active = (root / release['current']['package']).resolve()
    if output == root or output.is_relative_to(active) or root.is_relative_to(output):
        raise BundleError('Candidate output must be separate from active inputs')
    if output.is_relative_to(root) and output.relative_to(root).parts[0] != '.local':
        raise BundleError('In-repository candidates belong under .local, outside maintained sources')
    current = release['current']['version']
    version = current + 1 if version is None else version
    if type(version) is not int or version not in (current, current + 1):
        raise BundleError('Build only current reproduction or next version')
    before = inputs(root)
    source, review_version = expected_source(root, release, version)
    manifest = deepcopy(_manifest(root, release))
    old = prompt_source.load_package(active, current)
    manifest.update(version=version, review_version=review_version)
    output.mkdir(parents=True, exist_ok=False)
    folder = output / f'v{version}'

    def text(section, field, name, value):
        write_text(folder / name, value)
        section.update({field + '_file': name, field + '_sha256': text_hash(value), field + '_chars': len(value)})

    def obj(section, field, name, value):
        write_json(folder / name, value)
        section.update({field + '_file': name, field + '_sha256': json_hash(value)})

    default = source['director']['1110']
    director, review, condition = manifest['director'], manifest['review'], manifest['scene_condition']
    text(director, 'prompt', 'director.prompt.md', default['prompt'])
    text(director, 'context', 'director.context.md', source['context'])
    obj(director, 'tools', 'director.tools.json', default['tools'])
    obj(director, 'skills', 'director.skills.json', default['skills'])
    obj(director, 'schema', 'director.schema.json', source['director_schema'])
    director.update(default['profile'], prompt_hash_tag=source['director_tag'],
                    tools_count=len(default['tools']), skills_count=len(default['skills']))
    text(review, 'prompt', 'review.prompt.md', source['review_prompt'])
    text(review, 'fact_summary', 'review.fact_summary.md', source['fact_summary'])
    obj(review, 'tools', 'review.tools.json', [])
    obj(review, 'schema', 'review.schema.json', source['review_schema'])
    review.update(source['review_profile'], tools_count=0, prompt_hash_tag=source['review_tag'])
    text(condition, 'prompt', 'condition.prompt.md', source['condition'])
    for key in ('legacy', 'path'):
        body = source['condition_' + key]
        write_text(folder / f'condition.{key}.md', body)
        condition[key + '_file'] = f'condition.{key}.md'
        condition[key + '_prompt_sha256'] = text_hash(body)
    obj(condition, 'schema', 'condition.schema.json', source['condition_schema'])
    # These old sample identities are metadata, never runtime adapter identities.
    if source['condition'] != old.condition.prompt:
        condition['profile'] = digest([source['condition'], source['condition_schema'], 'offline-metadata'])
    manifest['auxiliary'] = {}
    for name, body in source['auxiliary'].items():
        write_text(folder / name, body)
        manifest['auxiliary'][name] = text_hash(body)
    manifest['narration'] = {
        'context_chars': len(source['auxiliary']['narration.context.md']),
        'context_sha256': text_hash(source['auxiliary']['narration.context.md']),
        'review_chars': len(source['auxiliary']['narration.review.md']),
        'review_sha256': text_hash(source['auxiliary']['narration.review.md'])}
    write_json(folder / 'manifest.json', manifest)
    table = {'schema': 'harness-current-variants-1', 'version': version,
             'source_manifest': text_hash((folder / 'manifest.json').read_text(encoding='utf-8')), 'directors': {}}
    for key, variant in source['director'].items():
        entry = {'profile': variant['profile']}
        for name in ('prompt', 'tools', 'skills'):
            body = json.dumps(variant[name], ensure_ascii=False, sort_keys=True)
            token = text_hash(body)
            write_text(output / 'variants/objects' / (token + '.json'), body)
            entry[name] = token
        table['directors'][key] = entry
    write_json(output / 'variants/index.json', table)
    if inputs(root) != before:
        raise BundleError('Sources changed during build; candidate is incomplete')
    metadata = {'schema': 'harness-candidate-1', 'version': version, 'review_version': review_version,
                'base_release': digest(release), 'inputs': before, 'artifacts': files(output)}
    metadata['id'] = digest(metadata)
    write_json(output / 'candidate.json', metadata)
    return verify(output, root=root, fresh=True)


def verify(candidate, *, root=None, fresh=False):
    candidate = Path(candidate).resolve()
    meta = read_json(candidate / 'candidate.json')
    if meta.get('schema') != 'harness-candidate-1' or meta.get('id') != digest({k: v for k, v in meta.items() if k != 'id'}):
        raise BundleError('Candidate metadata changed')
    actual = files(candidate)
    actual.pop('candidate.json')
    if actual != meta['artifacts']:
        raise BundleError('Candidate artifacts changed, missing, or unexpected')
    version = meta['version']
    frozen = prompt_source.load_package(candidate, version)
    table = read_json(candidate / 'variants/index.json')
    if (table['schema'], table['version'], table['source_manifest']) != (
            'harness-current-variants-1', version, text_hash((candidate / f'v{version}/manifest.json').read_text(encoding='utf-8'))):
        raise BundleError('Variant manifest binding mismatch')
    if set(table['directors']) != {''.join(key) for key in product('01', repeat=4)}:
        raise BundleError('Exactly sixteen mounting combinations are required')
    payloads = {}
    for key, entry in table['directors'].items():
        values = {}
        for name in ('prompt', 'tools', 'skills'):
            token = entry[name]
            if not isinstance(token, str) or len(token) != 64 or any(c not in '0123456789abcdef' for c in token):
                raise BundleError('Invalid variant object name')
            path = candidate / 'variants/objects' / (token + '.json')
            if text_hash(path.read_text(encoding='utf-8')) != token:
                raise BundleError('Variant object changed')
            values[name] = read_json(path)
        expected = {'prompt_hash': digest([values['prompt'], values['skills'], frozen.director.prompt_hash_tag]),
                    'tools_hash': digest([values['tools'], values['skills']]), 'schema_hash': frozen.director.schema_hash}
        if entry['profile'] != expected:
            raise BundleError('Variant profile differs from its inputs')
        payloads[key] = {**values, 'profile': entry['profile']}
    manifest = read_json(candidate / f'v{version}/manifest.json')
    for section in ('director', 'review', 'scene_condition'):
        record = manifest[section]
        value = read_json(candidate / f'v{version}' / record['schema_file'])
        if json_hash(value) != record['schema_sha256'] or (section != 'scene_condition' and digest(value) != record['schema_hash']):
            raise BundleError('Result schema identity mismatch')
    for name, expected in manifest['auxiliary'].items():
        if Path(name).name != name or text_hash((candidate / f'v{version}' / name).read_text(encoding='utf-8')) != expected:
            raise BundleError('Auxiliary input changed')
    if fresh:
        if root is None:
            raise BundleError('Fresh verification needs repository root')
        if meta['base_release'] != digest(versions.load_release(root)):
            raise BundleError('Current release changed; rebuild candidate')
        if meta['inputs'] != inputs(root):
            raise BundleError('Current sources changed; rebuild candidate')
        source, review_version = expected_source(root, versions.load_release(root), version)
        if payloads != source['director'] or frozen.review_version != review_version or meta['review_version'] != review_version:
            raise BundleError('Candidate differs from current source composition')
        for name, value in source['review_profile'].items():
            if manifest['review'][name] != value:
                raise BundleError('Reviewer identity differs from current sources')
        expected_values = [source['context'], source['review_prompt'], source['fact_summary'], source['review_schema'],
                           source['condition'], source['condition_legacy'], source['condition_path']]
        actual_values = [frozen.director.context, frozen.review.prompt, frozen.review.fact_summary, frozen.review.schema,
                         frozen.condition.prompt, frozen.condition.legacy_prompt, frozen.condition.path_prompt]
        if expected_values != actual_values:
            raise BundleError('Candidate text or schema differs from current sources')
        if frozen.review.tools != tuple(source['review_tools']):
            raise BundleError('Reviewer tool scope differs from current contract')
        if (frozen.director.prompt, list(frozen.director.tools), frozen.director.skills) != (
                payloads['1110']['prompt'], payloads['1110']['tools'], payloads['1110']['skills']):
            raise BundleError('Default inputs differ from default mounting variant')
        if read_json(candidate / f'v{version}/condition.schema.json') != source['condition_schema']:
            raise BundleError('Condition schema differs from runtime decoder')
        for name, body in source['auxiliary'].items():
            if (candidate / f'v{version}' / name).read_text(encoding='utf-8') != body:
                raise BundleError('Auxiliary input differs from current source')
    return {'id': meta['id'], 'version': version, 'review_version': frozen.review_version,
            'mounts': 16, 'artifacts': len(actual)}


def compare(root, candidate):
    verify(candidate)
    release = versions.load_release(root)
    entry = release['current']
    old = prompt_source.load_package(Path(root) / entry['package'], entry['version'])
    new = prompt_source.load_package(candidate, read_json(Path(candidate) / 'candidate.json')['version'])
    changes = []
    for role, fields in (('director', ('prompt', 'context', 'tools', 'skills', 'schema_hash')),
                         ('review', ('prompt', 'tools', 'schema', 'fact_summary')),
                         ('condition', ('prompt', 'legacy_prompt', 'path_prompt'))):
        for field in fields:
            if getattr(getattr(old, role), field) != getattr(getattr(new, role), field):
                changes.append(role + '.' + field)
    old_root, new_root = Path(root) / entry['package'], Path(candidate)
    def variant_inputs(folder):
        table = read_json(folder / 'variants/index.json')
        return {key: {name: read_json(folder / 'variants/objects' / (value[name] + '.json'))
                      for name in ('prompt', 'tools', 'skills')} for key, value in table['directors'].items()}
    if variant_inputs(old_root) != variant_inputs(new_root):
        changes.append('director.mounts')
    old_manifest = _manifest(root, release)
    new_manifest = read_json(new_root / f'v{new.version}/manifest.json')
    if old_manifest.get('narration') != new_manifest.get('narration'):
        changes.append('narration.inputs')
    for name in old_manifest.get('auxiliary', {}):
        if old_manifest['auxiliary'][name] != new_manifest.get('auxiliary', {}).get(name):
            changes.append('auxiliary.' + name)
    return {'current': entry['version'], 'candidate': new.version, 'changed_inputs': changes}


@contextmanager
def activation_lock(root):
    lock = Path(root) / '.local/harness-activation.lock'
    if not lock.resolve().is_relative_to(Path(root).resolve()):
        raise BundleError('Activation lock escapes repository')
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise BundleError('Another activation holds the lock; inspect before removing a stale lock') from exc
    try:
        os.write(descriptor, str(os.getpid()).encode())
        os.close(descriptor)
        yield
    finally:
        lock.unlink()


def activate(root, candidate):
    root, candidate = Path(root).resolve(), Path(candidate).resolve()
    with activation_lock(root):
        result = verify(candidate, root=root, fresh=True)
        release = versions.load_release(root)
        current, target = release['current']['version'], result['version']
        if target == current:
            if compare(root, candidate)['changed_inputs']:
                raise BundleError('Cannot overwrite current version; build the next version')
            return {**result, 'activated': False, 'reason': 'identical current inputs'}
        if target != current + 1:
            raise BundleError('Only the next version can become current')
        destination = root / HARNESS / 'assembled/releases' / result['id']
        if not destination.resolve().is_relative_to(root):
            raise BundleError('Activation destination escapes repository')
        if destination.exists():
            if verify(destination)['id'] != result['id']:
                raise BundleError('Activation destination contains another candidate')
        else:
            staging = destination.parent / ('.pending-' + uuid4().hex)
            shutil.copytree(candidate, staging)
            verify(staging, root=root, fresh=True)
            staging.rename(destination)
        verify(destination, root=root, fresh=True)
        new = {'schema': 'harness-release-1',
               'current': {'version': target, 'review_version': result['review_version'],
                           'storage_version': release['current']['storage_version'],
                           'package': destination.relative_to(root).as_posix()},
               'previous': release['current']}
        # Single atomic registry replacement is the commit point. Old directories remain read-only.
        registry = root / versions.RELEASE_FILE
        temporary = registry.with_suffix('.json.pending')
        write_json(temporary, new)
        with temporary.open('r+b') as handle:
            os.fsync(handle.fileno())
        if versions.load_release(root) != release:
            raise BundleError('Release changed during activation')
        os.replace(temporary, registry)
        return {**result, 'activated': True, 'previous': current, 'restart_required': True}
