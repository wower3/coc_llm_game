"""Load the bundled, trusted Skill files for a Director configuration."""

from hashlib import sha256
from pathlib import Path
import re

import yaml


SKILL_ROOT = Path(__file__).with_name("skills")
ATOMIC_SKILL_ROOT = Path(__file__).with_name("skills_v10")
STABLE_SKILL_ROOT = Path(__file__).with_name("skills_v11")
SCRIPT_SKILL_ROOT = Path(__file__).with_name("skills_v12")
RESOURCE_LINK = re.compile(r"\]\(((?:references|scripts)/[^)\s]+)\)")


def load_skill_packages(directory_root=None):
    packages = {}
    root = (SKILL_ROOT if directory_root is None else directory_root).resolve()
    for candidate in sorted(root.glob("*/SKILL.md")):
        name = candidate.parent.name
        directory = candidate.parent.resolve()
        if not directory.is_relative_to(root):
            raise ValueError(f"Skill directory escapes the bundled root: {name}")
        entry = (directory / "SKILL.md").resolve()
        if not entry.is_relative_to(directory):
            raise ValueError(f"Skill {name} entrypoint escapes its directory")
        source = entry.read_text(encoding="utf-8")
        first, _, remainder = source.partition("\n")
        frontmatter, separator, instructions = remainder.partition("\n---\n")
        if first != "---" or not separator or not instructions.strip():
            raise ValueError(f"Skill {name} requires YAML frontmatter and Markdown instructions")
        fields = yaml.safe_load(frontmatter)
        if not isinstance(fields, dict) or fields.get("name") != name or not re.fullmatch(
            r"[a-z0-9]+(?:-[a-z0-9]+)*", name
        ) or len(name) > 64:
            raise ValueError(f"Skill {name} requires a standard name matching its directory")
        description = fields.get("description")
        if not isinstance(description, str) or not 1 <= len(description.strip()) <= 1024:
            raise ValueError(f"Skill {name} requires a short description")
        references, scripts = {}, {}
        for ref in dict.fromkeys(RESOURCE_LINK.findall(instructions)):
            if not re.fullmatch(r"(?:references/[a-z0-9-]+\.md|scripts/[a-z0-9_]+\.py)", ref):
                raise ValueError(f"Skill {name} contains an unsupported resource link")
            path = (directory / ref).resolve()
            if not path.is_relative_to(directory):
                raise ValueError(f"Skill {name} resource escapes its directory")
            if ref.startswith("references/"):
                text = path.read_text(encoding="utf-8").strip()
                if not 1 <= len(text) <= 6000:
                    raise ValueError(f"Skill {name} reference must have 1 to 6000 characters")
                references[ref] = text
            else:
                scripts[ref] = sha256(path.read_bytes()).hexdigest()
        packages[name.replace("-", "_")] = {
            "name": name, "description": description.strip(), "instructions": instructions.strip(),
            "references": references, "scripts": scripts,
        }
    if not packages:
        raise ValueError("No bundled Director Skills found")
    return packages


def atomic_skill_packages(previous):
    packages = {key: package for key, package in previous.items() if key != "resources"}
    packages.update(load_skill_packages(ATOMIC_SKILL_ROOT))
    return packages


def dsh_skill_packages(previous):
    return {key: {**package, "instructions": package["instructions"].replace("`run_skill_action`", "`run_action`")}
            for key, package in previous.items()}
