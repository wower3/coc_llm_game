"""Validate/export the one current frozen prompt package, without historical assembly."""
import argparse
import json
from pathlib import Path
import shutil
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from src_test.service.harness import prompt_source, versions
from scripts.snapshot_variants import verify as verify_variants

def verify(folder):
    with patch.object(prompt_source, 'ROOT', Path(folder)):
        prompt_source.clear_cache()
        try:
            frozen = prompt_source.snapshot()
            variants = verify_variants(Path(folder) / 'variants')
            for key in ('0000', '0001', '0010', '0011', '0100', '0101', '0110', '0111',
                        '1000', '1001', '1010', '1011', '1100', '1101', '1110', '1111'):
                prompt_source.director_variant(mounts=tuple(flag == '1' for flag in key))
            return {'version': frozen.version, 'review': frozen.review_version, **variants}
        finally:
            prompt_source.clear_cache()

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--verify', type=Path)
    action.add_argument('--write', type=Path, help='export unchanged package to a new directory')
    args = parser.parse_args(argv)
    if args.write:
        verify(prompt_source.ROOT)
        args.write.mkdir(parents=True, exist_ok=False)
        shutil.copytree(prompt_source.ROOT / f'v{versions.CURRENT_DIRECTOR_VERSION}',
                        args.write / f'v{versions.CURRENT_DIRECTOR_VERSION}')
        shutil.copytree(prompt_source.ROOT / 'variants', args.write / 'variants')
        if (prompt_source.ROOT / 'candidate.json').is_file():
            shutil.copy2(prompt_source.ROOT / 'candidate.json', args.write / 'candidate.json')
    print(json.dumps(verify(args.write or args.verify)))
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
