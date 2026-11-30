"""Room-scoped model aliases reconstructed in committed event order."""

import re


FULL_EVENT_REFERENCE = re.compile(r"\boccurrence-[0-9a-f]{64}\b")
HISTORY_REFERENCE = re.compile(r"H[1-9][0-9]{0,2}(?:\.[1-9][0-9]{0,2})?")


def history_reference_aliases(turns):
    """Bind each displayed history label to one committed occurrence."""
    aliases = {}
    for index, row in enumerate(turns, 1):
        refs = row["refs"]
        for part, ref in enumerate(refs, 1):
            label = f"H{index}" if len(refs) == 1 else f"H{index}.{part}"
            aliases[label] = ref
    return aliases


def event_reference_aliases(event_ids):
    aliases = {}
    for event_id in dict.fromkeys(event_ids):
        if not FULL_EVENT_REFERENCE.fullmatch(event_id):
            continue
        length = 12
        candidate = event_id[:len("occurrence-") + length]
        while candidate in aliases:
            length += 4
            candidate = event_id[:len("occurrence-") + length]
        aliases[candidate] = event_id
    return aliases


def project_event_references(value, aliases):
    """Use aliases in program-supplied material while preserving source prose."""
    by_id = {event_id: alias for alias, event_id in aliases.items()}

    def project(item):
        if isinstance(item, str):
            return FULL_EVENT_REFERENCE.sub(lambda match: by_id.get(match[0], match[0]), item)
        if isinstance(item, dict):
            return {key: content if key in {"untrusted_player_input", "original_material_not_history"} else project(content)
                    for key, content in item.items()}
        if isinstance(item, (tuple, list)):
            return [project(content) for content in item]
        return item

    return project(value)


def resolve_event_references(value, aliases):
    if isinstance(value, str):
        if value in aliases:
            return aliases[value]
        collection, separator, ref = value.partition("/")
        if collection == "occurrence" and separator and ref in aliases:
            return collection + separator + aliases[ref]
        return value
    if isinstance(value, dict):
        return {key: resolve_event_references(content, aliases) for key, content in value.items()}
    if isinstance(value, (tuple, list)):
        return [resolve_event_references(content, aliases) for content in value]
    return value
