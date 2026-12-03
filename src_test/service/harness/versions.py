"""The one executable development version; history is not a runtime target."""
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
RELEASE_FILE = Path('src_test/service/harness/current_release.json')


def load_release(root=REPO_ROOT):
    root = Path(root).resolve()
    release = json.loads((root / RELEASE_FILE).read_text(encoding='utf-8'))
    if release.get('schema') != 'harness-release-1':
        raise ValueError('Unsupported Harness release registry')
    for key in ('current', 'previous'):
        entry = release[key]
        for field in ('version', 'review_version', 'storage_version'):
            if type(entry[field]) is not int or entry[field] < 0:
                raise ValueError('Invalid release version')
        path = Path(entry['package'])
        if path.is_absolute() or '..' in path.parts or not (root / path).resolve().is_relative_to(root):
            raise ValueError('Release package must stay inside the repository')
    if release['previous']['version'] >= release['current']['version']:
        raise ValueError('Previous release must precede current')
    return release


RELEASE = load_release()
CURRENT_DIRECTOR_VERSION = RELEASE['current']['version']
PREVIOUS_DIRECTOR_VERSION = RELEASE['previous']['version']
CURRENT_REVIEW_VERSION = RELEASE['current']['review_version']
CURRENT_STORAGE_VERSION = RELEASE['current']['storage_version']
ACTIVE_PACKAGE = REPO_ROOT / RELEASE['current']['package']
SAVEPOINT_STORAGE_VERSION = 31
SUPPORTED_DIRECTOR_VERSIONS = (CURRENT_DIRECTOR_VERSION,)
RETAINED_DIRECTOR_VERSIONS = (PREVIOUS_DIRECTOR_VERSION, CURRENT_DIRECTOR_VERSION)
BUDGET_MULTIPLIERS = (1, 2)
DEFAULT_BUDGET_MULTIPLIER = 2

# Source-format boundaries describe saved data, not executable old versions.
SCENE_PACKAGE_FROM = 31
SCENE_CONNECTIONS_FROM = 28
CONDITION_AGENT_FROM = 31
ENDPOINT_ONLY_FROM = 35


def require_current_version(version):
    if type(version) is not int or version != CURRENT_DIRECTOR_VERSION:
        raise ValueError(f"This development build only runs Harness v{CURRENT_DIRECTOR_VERSION}; historical work is read-only")
    return version


def review_version_for(director_version):
    require_current_version(director_version)
    return CURRENT_REVIEW_VERSION


def tool_contracts_v2_for(director_version):
    require_current_version(director_version)
    return True


def storage_version_for(director_version):
    require_current_version(director_version)
    return CURRENT_STORAGE_VERSION


def savepoint_versions():
    return SUPPORTED_DIRECTOR_VERSIONS


def supported_savepoint_source(version):
    # Existing immutable scene savepoints can supply facts to a new current-version clone.
    return type(version) is int and SCENE_PACKAGE_FROM <= version <= CURRENT_DIRECTOR_VERSION
