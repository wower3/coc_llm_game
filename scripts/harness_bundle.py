"""One entry for current Harness build, verification, comparison and activation."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from src_test.service.harness import bundle_builder as bundles


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    build = actions.add_parser('build')
    build.add_argument('--output', type=Path, required=True)
    build.add_argument('--version', type=int, help='default: next; current is reproduction only')
    for name in ('verify', 'diff', 'activate'):
        sub = actions.add_parser(name)
        sub.add_argument('candidate', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == 'build':
            result = bundles.build(ROOT, args.output, version=args.version)
        elif args.action == 'verify':
            result = bundles.verify(args.candidate, root=ROOT, fresh=True)
        elif args.action == 'diff':
            result = bundles.compare(ROOT, args.candidate)
        else:
            result = bundles.activate(ROOT, args.candidate)
    except (ValueError, RuntimeError, OSError, KeyError) as exc:
        parser.exit(1, f'{type(exc).__name__}: {exc}\n')
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
