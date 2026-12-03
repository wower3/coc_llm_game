"""The single table of harness versions.

Every question of the form "which version is current", "which review version
belongs to this director version", "which storage line does it live in" is
answered here and nowhere else.  ``docs/版本管理表.md`` renders the same table
for humans and ``scripts/version_table.py --check`` keeps the two in step.

Two things this module deliberately does *not* do:

* It does not own the identity hashes.  A run is recognised by its
  ``profile`` (prompt / tools / schema / configuration hashes), never by a
  version number; see ``prompt_source`` for the frozen side.
* It does not decide which versions still work.  Older versions stay
  reachable through the launcher for comparison, even though assembly for
  them is being folded into the frozen snapshots.
"""

# The version new work starts from: the formal scene package, the worker's
# default assembly and the launcher's default all read this value.
CURRENT_DIRECTOR_VERSION = 35

# What `playtest.py --harness-version` accepts: the legacy contract line (9)
# plus the current chain (17 and up).  Gaps are deliberate -- 10-16 were
# internal revisions that never got a frozen directory.
from src_test.service.harness.versions import RETAINED_DIRECTOR_VERSIONS
SUPPORTED_DIRECTOR_VERSIONS = RETAINED_DIRECTOR_VERSIONS

# v9 predates the v2 tool contracts, yet it is the version the old
# DIRECTOR_SEMANTIC_VERSION constant carried and it must keep them.  Keeping
# it as data (rather than as a "is this current" sentinel) is what let the
# constant go away without changing v9 behaviour.
LEGACY_TOOL_CONTRACT_VERSIONS = (9,)
TOOL_CONTRACTS_V2_FROM = 29

# The scene condition agent only exists from 31; from 35 on it judges just the
# real origin and destination instead of every scene on the path.
CONDITION_AGENT_FROM = 31
ENDPOINT_ONLY_FROM = 35

# Scene packages (and the connections they install) start earlier than the
# condition agent and are a separate boundary even though 31 is shared.
SCENE_CONNECTIONS_FROM = 28
SCENE_PACKAGE_FROM = 31

# Storage is not one database per director version: 17-30 share the v17 room
# storage and 31+ share the v31 one.  The launcher builds its namespace from
# this, so crossing a line means a room is no longer visible.
STORAGE_LADDER = ((31, 31), (17, 17))

# (director floor, review version, when) in ascending order; the last match
# wins.  "default" means review tools are off, "single" additionally means the
# single-review-feedback channel is on, "any" ignores both flags.
REVIEW_LADDER = (
    (17, 7, "any"),
    (18, 8, "default"),
    (19, 9, "default"),
    (20, 10, "default"),
    (21, 11, "default"),
    (21, 13, "single"),
    (26, 14, "single"),
    (28, 15, "single"),
    (30, 16, "single"),
    (31, 20, "any"),
    (33, 21, "any"),
    (35, 22, "any"),
)

# Launcher-side execution budgets.  The multiplier scales every integer limit
# (including the summary limits printed inside the context prompt), so it is
# part of the namespace as well.
BUDGET_MULTIPLIERS = (1, 2)
DEFAULT_BUDGET_MULTIPLIER = 2


def review_version_for(director_version, *, review_tools=False, single_review_feedback=True):
    """Map a director version to the review version that judges it."""
    if director_version < REVIEW_LADDER[0][0]:
        return min(6, max(4, director_version - 1))
    version = REVIEW_LADDER[0][1]
    for floor, candidate, when in REVIEW_LADDER:
        if director_version < floor:
            continue
        if when == "default" and review_tools:
            continue
        if when == "single" and (review_tools or not single_review_feedback):
            continue
        version = candidate
    return version


def tool_contracts_v2_for(director_version):
    """Whether this version speaks the v2 tool contracts."""
    return director_version in LEGACY_TOOL_CONTRACT_VERSIONS or director_version >= TOOL_CONTRACTS_V2_FROM


def storage_version_for(director_version):
    """The storage line a version writes into; distinct from the version itself."""
    for floor, storage in STORAGE_LADDER:
        if director_version >= floor:
            return storage
    return director_version


def savepoint_versions():
    """Scene profiles compatible with the savepoint storage line.

    A newer prompt version can use existing savepoints on the same storage
    line. A new storage line needs an explicit migration before cloning.
    """
    storage = storage_version_for(SCENE_PACKAGE_FROM)
    return tuple(version for version in SUPPORTED_DIRECTOR_VERSIONS
                 if version >= SCENE_PACKAGE_FROM and storage_version_for(version) == storage)
