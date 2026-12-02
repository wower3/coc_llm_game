"""Summarised materials: authored text that stands in place of the pinned excerpt.

A material has two possible sources. Most are quotations: the body is copied from
the transcript line by line and checked byte for byte. A few cannot be. The ending
is the first of them: the book only remarks, in three separate places, on how the
case might close, so a verbatim copy leaves the keeper with too little to judge
against. For those materials a human writes a summary that replaces the quotation,
and the summary is bound to the material the same way any other body text is.

This module reads one Markdown file whose sections are addressed by material key
and turns each section into an ordinary source excerpt, so every reader (first
packet, directory lookup, review packet) keeps working through one path. The file
carries its own document hash, so a release pins whichever text it was built from,
and the quoted excerpts stay in the release beside it as the verbatim layer.
"""

from hashlib import sha256
import re
from typing import NamedTuple


MATERIAL_DOCUMENT_ID = "src_summary"
MATERIAL_KIND = "synthetic"
SECTION = re.compile(r"^##[ \t]*\[(?P<key>[a-z][a-z0-9_.-]{0,95})\][ \t]*(?P<title>\S.*)?$", re.MULTILINE)


class MaterialSection(NamedTuple):
    material_key: str
    title: str
    body: str


class MaterialText(NamedTuple):
    document_id: str
    text: str
    file_sha256: str
    text_sha256: str
    sections: tuple[MaterialSection, ...]


def normalize(text):
    """Material files may be authored on Windows; excerpts must match byte-wise afterwards."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def parse_sections(text):
    """Split on ``## [material_key] title`` headings; anything before the first heading is commentary."""
    normalized = normalize(text)
    headings = list(SECTION.finditer(normalized))
    sections = []
    for index, heading in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(normalized)
        body = normalized[heading.end():end].strip()
        if not body:
            raise ValueError("material section has no body: " + heading.group("key"))
        sections.append(MaterialSection(material_key=heading.group("key"),
                                        title=(heading.group("title") or "").strip() or heading.group("key"),
                                        body=body))
    return tuple(sections)


def read_source(raw):
    """Build the source snapshot from the file bytes so the release can pin it."""
    text = normalize(raw.decode("utf-8-sig"))
    sections = parse_sections(text)
    if not sections:
        raise ValueError("material file has no [material] sections")
    return MaterialText(document_id=MATERIAL_DOCUMENT_ID, text=text,
                        file_sha256=sha256(raw).hexdigest(), text_sha256=sha256(text.encode()).hexdigest(),
                        sections=sections)


def build_excerpts(sections, *, titles=None, document_id=MATERIAL_DOCUMENT_ID):
    """One excerpt per section, numbered per material so refs stay readable and stable."""
    titles = titles or {}
    counts, excerpts, refs = {}, [], {}
    for section in sections:
        counts[section.material_key] = counts.get(section.material_key, 0) + 1
        ref = f"{section.material_key}_summary_{counts[section.material_key]}"
        excerpts.append({"id": ref, "document_id": document_id,
                         "locator": f"{titles.get(section.material_key, section.material_key)} · {section.title}",
                         "text": section.body})
        refs.setdefault(section.material_key, []).append(ref)
    return tuple(excerpts), {key: tuple(value) for key, value in refs.items()}


def check_materials(refs, known):
    """A section addressed to a material the scenario does not have is a typo, not content."""
    unknown = sorted(set(refs) - set(known))
    if unknown:
        raise ValueError("material section refers to unknown material: " + ", ".join(unknown))
    return refs


def apply_replacement(materials, refs_by_material):
    """Give each summarised material its summary as body text, dropping the quoted refs.

    The quoted excerpts are not removed from the release: they stay as the verbatim
    layer, so a reader can still tell what the book itself said.
    """
    for key, refs in refs_by_material.items():
        materials[key] = materials[key].model_copy(update={"refs": tuple(refs)})
    return materials
