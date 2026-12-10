"""Check preserved study bytes against the pre-audit repository revision."""
import hashlib
import json
import subprocess
from pathlib import Path


def main():
    baseline = json.loads(Path('evals/evidence/audit/baseline.json').read_text())['commit']
    paths = subprocess.check_output(['git', 'ls-tree', '-r', '--name-only', baseline,
                                    'evals/evidence', 'evals/scenarios', 'evals/replay.py'], text=True).splitlines()
    for path in paths:
        assert Path(path).read_bytes() == subprocess.check_output(['git','show',f'{baseline}:{path}']), path
    original = subprocess.check_output(['git','show',f'{baseline}:docs/evaluation_report.md'])
    assert Path('docs/evaluation_report.md').read_bytes().startswith(original)
    print(f'Immutable evidence check: {len(paths)}/{len(paths)} tracked archive, scenario and original replay files match baseline byte-for-byte.')
    print('Original evaluation report preserved verbatim; audit appended.')
    Path('evals/evidence/audit/immutable-hashes.json').write_text(json.dumps(
        {p:hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in paths},indent=2)+'\n')

if __name__ == '__main__': main()
