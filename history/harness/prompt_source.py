"""Read one harness version from the frozen snapshot under ``assembled/``.

The historical generators in ``legacy_*_assembly`` produce prompts and identities for
independent verification and compatibility. Snapshot directories hold those frozen results;
scene supplements add mounting variants and recovery maps. ``HARNESS_PROMPT_SOURCE`` selects:

    auto       (default) scene versions read frozen data; legacy/unversioned work keeps its adapter
    code       explicit historical generator / compatibility comparison
    snapshot   explicitly read the frozen directory, including supported legacy snapshots

Two kinds of digest live in each ``manifest.json`` and they are not interchangeable:

* ``*_sha256`` -- over the file text, recomputable at any time, proves the file was not edited;
* ``prompt_hash`` / ``tools_hash`` / ``schema_hash`` -- the static composition identity.
  For v31+ the prompt/tools identities can be recomputed from the files, but older versions
  chain previous revisions into them and retain the recorded values.
* ``configuration_hash`` -- the model configuration used by the snapshot-generation fixture.
  It is historical sample metadata, never the running adapter's configuration identity.
  Runners use their actual model configuration and verify it separately when resuming work.

Files are read in text mode on purpose: the writer stores LF, and universal-newline reading
turns a CRLF checkout back into LF, so ``git`` line-ending settings cannot change the digests.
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

ROOT = Path(__file__).with_name("assembled")
SCHEMA = "harness-prompt-snapshot-1"
MODE_ENV = "HARNESS_PROMPT_SOURCE"
_ANNOUNCED = False


class SnapshotUnavailable(RuntimeError):
    """The requested version has not been frozen yet."""


class SnapshotMismatch(RuntimeError):
    """A frozen file no longer matches the digest recorded beside it."""


def mode():
    value = (os.environ.get(MODE_ENV) or "auto").strip().lower()
    if value not in ("auto", "code", "snapshot"):
        raise ValueError(f"{MODE_ENV} must be 'auto', 'code' or 'snapshot', not {value!r}")
    return value


def using_snapshot(version=None):
    source = mode()
    from src_test.service.harness.versions import RETAINED_DIRECTOR_VERSIONS
    # Old protocol simulations use code fixtures, never discarded release packages.
    return (source == "snapshot" or source == "auto") and version in RETAINED_DIRECTOR_VERSIONS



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
def snapshot(version: int) -> Snapshot:
    """Load one version, verifying every file against the digests beside it."""
    from src_test.service.harness.versions import RETAINED_DIRECTOR_VERSIONS
    if version not in RETAINED_DIRECTOR_VERSIONS:
        raise SnapshotUnavailable(f'v{version}: release retired; only current and previous are retained')
    _announce(version)
    from src_test.service.harness import versions as active_versions
    directory = ROOT / f"v{version}"
    if ROOT == Path(__file__).with_name('assembled'):
        release = active_versions.RELEASE
        entry = next(item for item in (release['current'], release['previous']) if item['version'] == version)
        directory = active_versions.REPO_ROOT / entry['package'] / f'v{version}'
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
    from src_test.service.harness.versions import RETAINED_DIRECTOR_VERSIONS
    return RETAINED_DIRECTOR_VERSIONS



@lru_cache(maxsize=None)
def _scene_variants():
    path = ROOT / 'variants' / 'index.json'
    if not path.is_file():
        raise SnapshotUnavailable('scene mounting variants are missing; generate them with scripts/snapshot_variants.py')
    table = json.loads(path.read_text(encoding='utf-8'))
    if table.get('schema') != 'harness-scene-variants-1':
        raise SnapshotMismatch('unsupported scene mounting variant schema')
    return table


def _variant_binding(version):
    table = _scene_variants()
    path = ROOT / f'v{version}' / 'manifest.json'
    if not path.is_file() or _digest(path.read_text(encoding='utf-8')) != table['source_manifests'].get(str(version)):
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


def director_variant(version, *, progress, contracts, mounts):
    table = _variant_binding(version)
    key = f'{version}:{int(progress)}:{int(contracts)}:' + ''.join(str(int(flag)) for flag in mounts)
    entry = table['directors'].get(key)
    if entry is None:
        raise SnapshotUnavailable(f'v{version}: requested scene mounting combination was not frozen')
    return _variant_payload(entry)


def review_variant(review_version, guidance, snapshot_version):
    table = _scene_variants()
    version = snapshot_version
    if version is None:
        candidates = [int(v) for v in table['source_manifests'] if snapshot(int(v)).review_version == review_version]
        if not candidates:
            raise SnapshotUnavailable(f'no scene variant for reviewer {review_version}')
        version = max(candidates)
    _variant_binding(version)
    entry = table['reviews'].get(f'{review_version}:{int(guidance)}')
    if entry is None or snapshot(version).review_version != review_version:
        raise SnapshotUnavailable(f'v{version}: reviewer {review_version} variant was not frozen')
    return _variant_payload(entry)


def scene_options_for_profile(profile, *, prefer_mounts):
    """Locate a saved scene composition; prefer its unchanged instance mounting flags.

    Some original scene identities did not distinguish the sharing flag. Those records
    need their original instance options, rather than a guessed new mounting policy.
    """
    table = _scene_variants()
    wanted = {name: getattr(profile, name) for name in ('prompt_hash', 'tools_hash', 'schema_hash')}
    matches = [(key.split(':'), entry) for key, entry in table['directors'].items() if entry['profile'] == wanted]
    if len({parts[0] for parts, _ in matches}) != 1:
        return None
    same = [(parts, entry) for parts, entry in matches if tuple(char == '1' for char in parts[3]) == prefer_mounts]
    matches = same or [(parts, entry) for parts, entry in matches if parts[3] == '1110']
    if not matches:
        return None
    # Progress is cleared by scene profiles; prefer the normal runtime construction.
    parts, _ = max(matches, key=lambda item: (item[0][2] == '1', item[0][1] == '1'))
    version = int(parts[0])
    _variant_binding(version)
    return {'version': version, 'progress': parts[1] == '1', 'contracts': parts[2] == '1',
            'mounts': tuple(char == '1' for char in parts[3])}


@lru_cache(maxsize=None)
def review(review_version: int, snapshot_version: int | None = None) -> ReviewSnapshot:
    """The reviewer side, either pinned to a directory or looked up by reviewer version.

    Directories are numbered by director version and the reviewer version is derived from it, so
    one reviewer version can appear in several directories. Usually they agree, and the lookup
    asserts that. v9 is the exception: it enables tool-contract guidance at a reviewer version
    where the neighbours do not, so reviewer version 6 alone cannot say which payload it means.
    Callers that know the director version pass it and skip the guesswork.
    """
    if snapshot_version is not None:
        return snapshot(snapshot_version).review
    matches = [version for version in available() if snapshot(version).review_version == review_version]
    if not matches:
        raise SnapshotUnavailable(f"review version {review_version} has no frozen snapshot under {ROOT}")
    chosen = snapshot(matches[0]).review
    for version in matches[1:]:
        if snapshot(version).review != chosen:
            raise SnapshotMismatch(
                f"review version {review_version} differs between v{matches[0]} and v{version}；"
                "请传入 director 版本（snapshot_version）以确定用哪一份")
    return chosen


@lru_cache(maxsize=None)
def version_for_profile(prompt_hash, tools_hash, schema_hash, configuration_hash, *, model_configuration_hash):
    """Resolve static composition only after validating the actual running model configuration.

    The manifest's configuration hash belongs to the generation fixture, not a player's model.
    The caller supplies both the stored configuration and the current adapter's configuration;
    a changed configuration is refused before looking at static identities. Prompt/tools/schema
    jointly locate one version; ambiguous identities are not guessed. The selected snapshot is
    fully checked when its runner is reconstructed.
    """
    if configuration_hash != model_configuration_hash:
        return None
    wanted = (prompt_hash, tools_hash, schema_hash)
    matches = []
    for version in available():
        path = ROOT / f"v{version}" / "manifest.json"
        if not path.is_file():
            continue
        director = json.loads(path.read_text(encoding="utf-8")).get("director", {})
        if (director.get("prompt_hash"), director.get("tools_hash"), director.get("schema_hash")) == wanted:
            matches.append(version)
    return matches[0] if len(matches) == 1 else None


def clear_cache():
    snapshot.cache_clear()
    review.cache_clear()
    version_for_profile.cache_clear()
    _scene_variants.cache_clear()
    _variant_text.cache_clear()
