"""Repair double-escaped paragraph breaks in player prose after tool JSON decoding."""
import re


# Never decode the whole string a second time. Backslashes can be part of a
# clue, code, Markdown, a file path or an intentional example of an escape.
_BREAKS = re.compile(r"(?<!\\)(?:(?:\\r)?\\n){2,}")
_MARKER = re.compile(r"`+|~{3,}")
_PATH = re.compile(r"(?:[A-Za-z]:\\|\\\\|\.{1,2}\\|https?://)[^\s，。！？；：“”<>]*")
_DIALOGUE = re.compile(r'(?<!\\)\\"([^"\\\n]+[。！？…!?])\\"')


def _protected_spans(text):
    """Keep inline code, fenced blocks (including unfinished ones), and paths intact."""
    for path in _PATH.finditer(text):
        yield path.span()
    delimiter = ""
    for marker in _MARKER.finditer(text):
        token = marker[0]
        if not delimiter:
            start, delimiter = marker.start(), token
        elif token == delimiter or (len(delimiter) >= 3 and token.startswith(delimiter)):
            yield start, marker.end()
            delimiter = ""
    if delimiter:
        yield start, len(text)


def normalize_player_reply(text: str) -> str:
    if not _BREAKS.search(text):
        return text
    protected = bytearray(len(text))
    for start, end in _protected_spans(text):
        protected[start:end] = b"\x01" * (end - start)

    edits = []
    for match in _BREAKS.finditer(text):
        start, end = match.span()
        if start == 0 or end == len(text) or any(protected[start:end]):
            continue
        if text[start - 1] + text[end] in ('""', "''", "“”", "‘’"):
            continue
        if text[start - 1].isspace() and text[end].isspace():
            continue
        edits.append((start, end, "\n" * match[0].count("n")))
    if not edits:
        return text

    # Only repair paired dialogue quotes alongside an actual paragraph repair.
    for match in _DIALOGUE.finditer(text):
        start, end = match.span()
        if not any(protected[start:end]):
            edits.append((start, end, '"' + match[1] + '"'))

    parts = []
    offset = 0
    for start, end, replacement in sorted(edits):
        parts.extend((text[offset:start], replacement))
        offset = end
    parts.append(text[offset:])
    return "".join(parts)
