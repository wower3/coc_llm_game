"""Read one harness version from the frozen snapshot under ``assembled/``.

The version ladder inside :mod:`director_runner` and :mod:`semantic_reviewer` composes every
prompt and identity in code.  A snapshot directory holds the same result, frozen to disk by
``scripts/snapshot_prompts.py``.  Both sources coexist until the ladder is removed, and
``HARNESS_PROMPT_SOURCE`` decides which one a process reads:

    code       (default) compose in code, exactly as before this module existed
    snapshot   read the frozen directory; composing code is never executed

Two kinds of digest live in each ``manifest.json`` and they are not interchangeable:

* ``*_sha256`` -- over the file text, recomputable at any time, proves the file was not edited;
* ``prompt_hash`` / ``tools_hash`` / ``schema_hash`` / ``configuration_hash`` -- the identity the
  room recorded when it opened.  For v31+ that identity can be recomputed from the files, but
  older versions chain the previous revision's digest into the next one, so it is only ever
  read back from the manifest.

Files are read in text mode on purpose: the writer stores LF, and universal-newline reading
turns a CRLF checkout back into LF, so ``git`` line-ending settings cannot change the digests.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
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
    value = (os.environ.get(MODE_ENV) or "code").strip().lower()
    if value not in ("code", "snapshot"):
        raise ValueError(f"{MODE_ENV} must be 'code' or 'snapshot', not {value!r}")
    return value


def using_snapshot():
    return mode() == "snapshot"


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
    _announce(version)
    directory = ROOT / f"v{version}"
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
    """Frozen versions on disk, ascending. Cheap enough for error messages."""
    if not ROOT.is_dir():
        return ()
    return tuple(sorted(int(path.name[1:]) for path in ROOT.iterdir()
                        if path.is_dir() and path.name[:1] == "v" and path.name[1:].isdigit()))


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
def version_for_profile(prompt_hash, tools_hash, schema_hash, configuration_hash):
    """The frozen version whose recorded identity matches this profile, or None.

    Four hashes, not the prompt hash alone: a prompt is often unchanged across versions that only
    added a tool or a schema, so the prompt hash names a family. Reads each manifest's recorded
    values instead of loading every snapshot -- this runs on the resume path, and verifying 36
    versions file by file to answer one question would cost more than the ladder it replaced.
    """
    wanted = (prompt_hash, tools_hash, schema_hash, configuration_hash)
    for version in available():
        path = ROOT / f"v{version}" / "manifest.json"
        if not path.is_file():
            continue
        director = json.loads(path.read_text(encoding="utf-8")).get("director", {})
        if (director.get("prompt_hash"), director.get("tools_hash"), director.get("schema_hash"),
                director.get("configuration_hash")) == wanted:
            return version
    return None


def clear_cache():
    snapshot.cache_clear()
    version_for_profile.cache_clear()
