"""Static current-input identities, for refusing old continuation offers."""
from itertools import product

from . import prompt_source


def supports_profile(role, profile):
    if not isinstance(profile, dict):
        return False
    keys = ('prompt_hash', 'tools_hash', 'schema_hash')
    identity = tuple(profile.get(key) for key in keys)
    if role == 'director':
        return any(identity == tuple(prompt_source.director_variant(mounts=flags)['profile'][key] for key in keys)
                   for flags in product((False, True), repeat=4))
    if role == 'semantic-review':
        frozen = prompt_source.snapshot().review
        return identity == tuple(frozen.identity[key] for key in keys)
    raise ValueError('unsupported role')
