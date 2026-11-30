"""Validate a draft package. Does not approve content or advance any game."""

import argparse
import json
from pathlib import Path
import sys

from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src_test.infrastructure.content.scenario_loader import SourceVerificationError, load_scenario_draft


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    try:
        package = load_scenario_draft(args.path, source_root=ROOT)
    except ValidationError as exc:
        # Do not echo source bodies or private draft inputs in validation output.
        errors = [{"location": item["loc"], "type": item["type"], "message": item["msg"]}
                  for item in exc.errors(include_input=False, include_url=False)]
        print(json.dumps({"valid": False, "errors": errors}, ensure_ascii=True))
        return 1
    except SourceVerificationError as exc:
        print(json.dumps({"valid": False, "error_type": type(exc).__name__, "message": str(exc)}, ensure_ascii=True))
        return 1
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        print(json.dumps({"valid": False, "error_type": type(exc).__name__}))
        return 1
    print(json.dumps({"valid": True, "scenario_id": package.scenario_id,
                      "version": package.version, "status": package.status,
                      "package_kind": package.package_kind, "phases": len(package.phases),
                      "events": len(package.events), "sources_checked": True,
                      "human_confirmation": "not_performed"}, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
