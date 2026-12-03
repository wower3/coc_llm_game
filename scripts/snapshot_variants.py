"""Verify/export the current frozen mounting data. Historical generation is offline."""
import argparse
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from src_test.service.harness import prompt_source, versions

OUTPUT = prompt_source.ROOT / 'variants'

def verify(folder=OUTPUT):
    folder = Path(folder)
    table = json.loads((folder / 'index.json').read_text(encoding='utf-8'))
    assert table['schema'] == 'harness-current-variants-1'
    assert table['version'] == versions.CURRENT_DIRECTOR_VERSION
    assert set(table['directors']) == {''.join(flags) for flags in product('01', repeat=4)}
    manifest = prompt_source.ROOT / f'v{versions.CURRENT_DIRECTOR_VERSION}/manifest.json'
    assert table['source_manifest'] == sha256(manifest.read_text(encoding='utf-8').encode()).hexdigest()
    keys = {entry[name] for entry in table['directors'].values() for name in ('prompt', 'tools', 'skills')}
    for key in keys:
        content = (folder / 'objects' / (key + '.json')).read_text(encoding='utf-8')
        assert sha256(content.encode()).hexdigest() == key, key
        json.loads(content)
    assert {p.stem for p in (folder / 'objects').glob('*.json')} == keys
    return {'version': table['version'], 'directors': len(table['directors']), 'objects': len(keys)}

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--verify', type=Path)
    action.add_argument('--write', type=Path, help='export unchanged current data to a new directory')
    args = parser.parse_args(argv)
    if args.write:
        verify()
        shutil.copytree(OUTPUT, args.write)
    print(json.dumps(verify(args.write or args.verify)))
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
