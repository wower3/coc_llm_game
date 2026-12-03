"""Render the harness version table from the frozen manifests.

The table is not authored by hand: every row comes from
``src_test/service/harness/assembled/v<N>/manifest.json`` and the mapping
columns come from ``src_test/service/harness/versions.py``.  ``--check`` is what
``tests/test_version_table.py`` runs, so the document cannot drift away from
the code or from the snapshots.

    python scripts/version_table.py                 # print the table
    python scripts/version_table.py --write docs/版本管理表.md
    python scripts/version_table.py --check docs/版本管理表.md
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src_test.service.harness import versions  # noqa: E402

ASSEMBLED = versions.ACTIVE_PACKAGE
BEGIN = "<!-- versions:begin -->"
END = "<!-- versions:end -->"
HEADER = ("| 版本 | 快照 tag | 审阅 | 工具 | 技能 | 条件 Agent | 存储 | 提示词字数 |\n"
          "| --- | --- | --- | --- | --- | --- | --- | --- |\n")


def condition_label(version, manifest):
    if not manifest.get("scene_condition"):
        return "—"
    # 31-34 ran the full-path v3 condition pass; 35 went back to the original
    # v2 behaviour of judging only the real origin and destination.
    return "v2 仅端点" if version >= versions.ENDPOINT_ONLY_FROM else "v3 全路径"


def collect(directory=ASSEMBLED):
    """One row for the executable current version."""
    rows = []
    for path in sorted(Path(directory).glob("v*/manifest.json"),
                       key=lambda item: int(item.parent.name[1:])):
        manifest = json.loads(path.read_text(encoding="utf-8"))
        version = manifest["version"]
        if version != versions.CURRENT_DIRECTOR_VERSION:
            continue
        director = manifest["director"]
        rows.append({
            "version": version,
            "tag": director.get("prompt_hash_tag") or "—",
            "review": manifest["review_version"],
            "tools": director["tools_count"],
            "skills": director.get("skills_count", 0),
            "condition": condition_label(version, manifest),
            "storage": versions.storage_version_for(version),
            "chars": director["prompt_chars"],
        })
    return rows


def render(rows):
    lines = [HEADER.rstrip("\n")]
    for row in rows:
        lines.append("| v{version} | {tag} | {review} | {tools} | {skills} | {condition} | {storage} | {chars} |".format(**row))
    return "\n".join(lines)


def block(rows=None):
    return f"{BEGIN}\n{render(rows if rows is not None else collect())}\n{END}"


def replace(document, replacement):
    """Swap the marked block, leaving the surrounding prose untouched."""
    start, end = document.find(BEGIN), document.find(END)
    if start < 0 or end < 0:
        raise SystemExit(f"missing {BEGIN} / {END} in the document")
    return document[:start] + replacement + document[end + len(END):]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Render or check the harness version table.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--write", type=Path, help="rewrite the marked block in this document")
    group.add_argument("--check", type=Path, help="fail if the marked block is out of date")
    args = parser.parse_args(argv)
    if args.write:
        document = args.write.read_text(encoding="utf-8")
        args.write.write_text(replace(document, block()), encoding="utf-8", newline="\n")
        print(f"wrote {args.write}")
        return 0
    if args.check:
        document = args.check.read_text(encoding="utf-8")
        expected = replace(document, block())
        if expected != document:
            print(f"{args.check} is out of date; run scripts/version_table.py --write {args.check}")
            return 1
        print(f"{args.check}: up to date")
        return 0
    print(block())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
