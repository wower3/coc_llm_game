"""Export a confirmed local Kimball bundle or an operator-supplied opening snapshot."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src_test.infrastructure.content.confirmed_scenario import save_confirmed_bundle
from src_test.infrastructure.content.kimball_opening import (
    KimballOpeningInputs, build_kimball_opening, load_kimball_rules,
)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="kind", required=True)
    bundle_cmd = modes.add_parser("bundle")
    bundle_cmd.add_argument("--output", type=Path)
    opening_cmd = modes.add_parser("opening")
    opening_cmd.add_argument("inputs", type=Path)
    opening_cmd.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.kind == "bundle":
            bundle, _ = load_kimball_rules(ROOT)
            version, bundle_hash = bundle.definition.version, bundle.bundle_hash
            if args.output is not None:
                save_confirmed_bundle(bundle, args.output)
        else:
            if args.inputs.stat().st_size > 200000:
                raise ValueError("opening inputs are too large")
            inputs = KimballOpeningInputs.model_validate_json(args.inputs.read_bytes())
            spec = build_kimball_opening(ROOT, inputs)
            version, bundle_hash = spec.scenario_version, spec.bundle_hash
            if args.output is not None:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                with args.output.open("x", encoding="utf-8", newline="\n") as stream:
                    stream.write(spec.model_dump_json(indent=2) + "\n")
    except (ValueError, OSError, KeyError) as error:
        print(json.dumps({"valid": False, "error_type": type(error).__name__}))
        return 1
    print(json.dumps({"valid": True, "version": version, "bundle_hash": bundle_hash,
                      "exported": args.output is not None, "database_mutated": False}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
