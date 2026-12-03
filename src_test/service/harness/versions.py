"""The one executable development version; history is not a runtime target."""
CURRENT_DIRECTOR_VERSION = 35
PREVIOUS_DIRECTOR_VERSION = 34
CURRENT_REVIEW_VERSION = 22
CURRENT_STORAGE_VERSION = 31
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
