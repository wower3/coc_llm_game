"""Read only the current frozen model inputs, with integrity checks.

The actual model configuration comes from the running adapter, never the manifest's
sample metadata. Same-profile interruption recovery uses no historical lookup.
Historical generators and released inputs live under history/, outside the runtime.
Text-mode reads normalize checkout newlines before validating recorded text hashes.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from . import versions
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

ROOT = versions.ACTIVE_PACKAGE
SCHEMA = "harness-prompt-snapshot-1"
MODE_ENV = "HARNESS_PROMPT_SOURCE"
_ANNOUNCED = False


class SnapshotUnavailable(RuntimeError):
    """The requested version has not been frozen yet."""


class SnapshotMismatch(RuntimeError):
    """A frozen file no longer matches the digest recorded beside it."""


def mode():
    value = (os.environ.get(MODE_ENV) or "snapshot").strip().lower()
    if value not in ("auto", "snapshot"):
        raise ValueError(f"{MODE_ENV} must be 'auto' or 'snapshot'; historical code is offline only, not {value!r}")
    return value


def using_snapshot(version=None):
    mode()
    versions.require_current_version(versions.CURRENT_DIRECTOR_VERSION if version is None else version)
    return True


@dataclass(frozen=True)
class DirectorSnapshot:
    prompt: str
    context: str
    context_sha256: str
    tools: tuple
    skills: dict
    identity: dict
    schema_hash: str
    configuration_hash: str
    progress_skill: str | None = None

    @property
    def prompt_hash_tag(self):
        return self.identity.get("prompt_hash_tag")


@dataclass(frozen=True)
class ReviewSnapshot:
    prompt: str
    tools: tuple
    identity: dict
    schema_hash: str
    configuration_hash: str
    schema: dict
    fact_summary: str | None = None


@dataclass(frozen=True)
class ConditionSnapshot:
    prompt: str
    legacy_prompt: str
    path_prompt: str
    profile: str
    legacy_profile: str
    path_profile: str


@dataclass(frozen=True)
class Snapshot:
    version: int
    review_version: int
    director: DirectorSnapshot
    review: ReviewSnapshot
    condition: ConditionSnapshot | None


def _digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _digest_json(value):
    """Same canonical form the writer records: sorted keys, no indentation."""
    return _digest(json.dumps(value, ensure_ascii=False, sort_keys=True))


def _read(directory, name, version):
    if Path(name).name != name:
        raise SnapshotMismatch('Snapshot file must be local to its package')
    path = Path(directory) / name
    if not path.is_file():
        raise SnapshotMismatch(f"v{version}: 缺 {name}")
    return path.read_text(encoding="utf-8")


def _text(directory, name, expected, chars, version):
    text = _read(directory, name, version)
    if chars is not None and len(text) != chars:
        raise SnapshotMismatch(f"v{version}: {name} 长度 {len(text)}，manifest 记的是 {chars}")
    actual = _digest(text)
    if actual != expected:
        raise SnapshotMismatch(f"v{version}: {name} 已被改动（sha256 {actual[:12]} != manifest {expected[:12]}）")
    return text


def _json(directory, name, expected, version):
    """JSON is verified by value, not by file bytes: the writer's digest is over canonical JSON."""
    value = json.loads(_read(directory, name, version))
    actual = _digest_json(value)
    if actual != expected:
        raise SnapshotMismatch(f"v{version}: {name} 已被改动（sha256 {actual[:12]} != manifest {expected[:12]}）")
    return value


def _identity(section, version, side):
    required = ("prompt_hash", "tools_hash", "schema_hash", "configuration_hash")
    missing = [key for key in required if not section.get(key)]
    if missing:
        raise SnapshotMismatch(f"v{version}: {side} manifest 缺 {', '.join(missing)}")
    return {key: section[key] for key in required} | {"prompt_hash_tag": section.get("prompt_hash_tag")}


def _announce(version: int) -> None:
    """One line the first time a process runs on frozen text, so logs say which source it used.

    The switch is an environment variable, and a service manager that loses it looks exactly like
    a correct deployment from the outside: both sources compose the same prompt. This is the only
    thing that tells the two apart after the fact.
    """
    global _ANNOUNCED
    if _ANNOUNCED:
        return
    _ANNOUNCED = True
    print(f"harness prompts: snapshot v{version} from {ROOT}", file=sys.stderr, flush=True)


@lru_cache(maxsize=None)
def snapshot(version: int = versions.CURRENT_DIRECTOR_VERSION) -> Snapshot:
    """Load one version, verifying every file against the digests beside it."""
    mode()
    versions.require_current_version(version)
    _check_runtime_sources()
    _announce(version)
    return load_package(ROOT, version)


def load_package(root, version):
    """Integrity reader for offline candidates; runtime selection remains current-only."""
    directory = Path(root) / f"v{version}"
    manifest_path = directory / "manifest.json"
    if not manifest_path.is_file():
        raise SnapshotUnavailable(f"harness version {version} has no frozen snapshot at {directory}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema") != SCHEMA:
        raise SnapshotMismatch(f"v{version}: manifest schema 是 {manifest.get('schema')!r}，期望 {SCHEMA!r}")
    if manifest.get("version") != version:
        raise SnapshotMismatch(f"v{version}: manifest 自带版本号 {manifest.get('version')}")

    director = manifest["director"]
    review = manifest["review"]
    condition = manifest.get("scene_condition")
    return Snapshot(
        version=version,
        review_version=manifest["review_version"],
        director=DirectorSnapshot(
            prompt=_text(directory, director["prompt_file"], director["prompt_sha256"], director["prompt_chars"], version),
            context=_text(directory, director["context_file"], director["context_sha256"], director["context_chars"], version),
            context_sha256=director["context_sha256"],
            tools=tuple(_json(directory, director["tools_file"], director["tools_sha256"], version)),
            skills=_json(directory, director["skills_file"], director["skills_sha256"], version),
            identity=_identity(director, version, "director"),
            schema_hash=director["schema_hash"],
            configuration_hash=director["configuration_hash"],
            # Not just text: `load_skill` answers with this body at runtime. Frozen as its own file
            # so a frozen version neither shows the prompt part nor answers the tool from live code.
            progress_skill=(None if not director.get("progress_skill_file") else
                            _text(directory, director["progress_skill_file"], director["progress_skill_sha256"],
                                  director.get("progress_skill_chars"), version)),
        ),
        review=ReviewSnapshot(
            prompt=_text(directory, review["prompt_file"], review["prompt_sha256"], review["prompt_chars"], version),
            tools=tuple(_json(directory, review["tools_file"], review["tools_sha256"], version)),
            identity=_identity(review, version, "review"),
            schema_hash=review["schema_hash"],
            configuration_hash=review["configuration_hash"],
            # The schema the reviewer validates replies against. Version-shaped, invisible to the
            # reader, and decisive for whether a reply is accepted, so it is frozen rather than
            # re-derived: a wrong schema turns valid replies into endless format repairs.
            schema=_json(directory, review["schema_file"], review["schema_sha256"], version),
            fact_summary=(None if not review.get("fact_summary_file") else
                          _text(directory, review["fact_summary_file"], review["fact_summary_sha256"],
                                review.get("fact_summary_chars"), version)),
        ),
        condition=None if condition is None else ConditionSnapshot(
            prompt=_text(directory, condition["prompt_file"], condition["prompt_sha256"], condition["prompt_chars"], version),
            legacy_prompt=_text(directory, condition["legacy_file"], condition["legacy_prompt_sha256"], None, version),
            path_prompt=_text(directory, condition["path_file"], condition["path_prompt_sha256"], None, version),
            profile=condition["profile"],
            legacy_profile=condition["legacy_profile"],
            path_profile=condition["path_profile"],
        ),
    )


def condition(snapshot_version: int) -> ConditionSnapshot:
    """The scene-condition prompts for a director version; only v31+ froze them."""
    frozen = snapshot(snapshot_version).condition
    if frozen is None:
        raise SnapshotUnavailable(f"v{snapshot_version} 没有冻结场景条件提示词（该版本不构造条件判定）")
    return frozen


def available():
    return (versions.CURRENT_DIRECTOR_VERSION,)


@lru_cache(maxsize=None)
def _auxiliary():
    _check_runtime_sources()
    directory = ROOT / f'v{versions.CURRENT_DIRECTOR_VERSION}'
    manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
    result = {}
    for name, expected in manifest.get('auxiliary', {}).items():
        if Path(name).name != name:
            raise SnapshotMismatch('Auxiliary file must be local to the package')
        result[name] = _text(directory, name, expected, None, versions.CURRENT_DIRECTOR_VERSION)
    return result


def auxiliary_text(name, fallback):
    """Original v35 has no auxiliary section; new bundles pin these texts as well."""
    value = _auxiliary().get(name)
    return fallback() if value is None else value


@lru_cache(maxsize=None)
def _check_runtime_sources():
    """New bundles pin executable contracts; source drafts can still be edited offline."""
    path = ROOT / 'candidate.json'
    if not path.is_file():
        return  # The unchanged original v35 package predates source bindings.
    meta = json.loads(path.read_text(encoding='utf-8'))
    for name, expected in meta['inputs'].items():
        if not name.endswith('.py'):
            continue
        relative = Path(name)
        if relative.is_absolute() or '..' in relative.parts:
            raise SnapshotMismatch('Invalid executable source binding')
        source = versions.REPO_ROOT / relative
        if not source.is_file() or _digest(source.read_text(encoding='utf-8')) != expected:
            raise SnapshotMismatch(f'Executable contract changed: {name}; rebuild and activate the next bundle')


@lru_cache(maxsize=None)
def _scene_variants():
    path = ROOT / 'variants' / 'index.json'
    if not path.is_file():
        raise SnapshotUnavailable('scene mounting variants are missing; generate them with scripts/snapshot_variants.py')
    table = json.loads(path.read_text(encoding='utf-8'))
    if table.get('schema') != 'harness-current-variants-1' or table.get('version') != versions.CURRENT_DIRECTOR_VERSION:
        raise SnapshotMismatch('unsupported scene mounting variant schema')
    return table


def _variant_binding(version):
    table = _scene_variants()
    path = ROOT / f'v{version}' / 'manifest.json'
    if not path.is_file() or _digest(path.read_text(encoding='utf-8')) != table['source_manifest']:
        raise SnapshotMismatch(f'v{version}: scene variants do not match the released manifest')
    return table


@lru_cache(maxsize=1024)
def _variant_text(key):
    if not isinstance(key, str) or len(key) != 64 or any(char not in '0123456789abcdef' for char in key):
        raise SnapshotMismatch('invalid scene variant object reference')
    path = ROOT / 'variants' / 'objects' / (key + '.json')
    if not path.is_file():
        raise SnapshotMismatch(f'missing scene variant object {key}')
    content = path.read_text(encoding='utf-8')
    if _digest(content) != key:
        raise SnapshotMismatch(f'scene variant object {key} has changed')
    return content


def _variant_payload(entry):
    return {key: (value if key == 'profile' else json.loads(_variant_text(value))) for key, value in entry.items()}


def director_variant(*, mounts):
    table = _variant_binding(versions.CURRENT_DIRECTOR_VERSION)
    key = ''.join(str(int(flag)) for flag in mounts)
    entry = table['directors'].get(key)
    if entry is None:
        raise SnapshotUnavailable('Requested current mounting combination is not frozen')
    return _variant_payload(entry)


def review(review_version=versions.CURRENT_REVIEW_VERSION, snapshot_version=None):
    versions.require_current_version(versions.CURRENT_DIRECTOR_VERSION if snapshot_version is None else snapshot_version)
    if review_version != versions.CURRENT_REVIEW_VERSION:
        raise ValueError('Historical reviewer versions are read-only')
    return snapshot().review


def clear_cache():
    snapshot.cache_clear()
    _scene_variants.cache_clear()
    _variant_text.cache_clear()
    _auxiliary.cache_clear()
    _check_runtime_sources.cache_clear()
