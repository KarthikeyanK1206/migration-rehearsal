"""Build and verify a source snapshot, excluding secrets and local runtime state."""
import hashlib
import json
from pathlib import Path
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parents[1]

def main():
    files = subprocess.check_output(['git', 'ls-files', '--cached', '--others', '--exclude-standard', '-z'], cwd=ROOT).decode().split('\0')
    files += ['submission/demo.mp4', 'submission/demo-previous.mp4', 'submission/demo-original.mp4']
    files = sorted({name for name in files if name and (ROOT / name).is_file()
                    and not (ROOT / name).is_symlink()
                    and not name.startswith(('evals/results/', '.gstack/', '.env'))
                    and not name.endswith('.zip')})
    files.append('.env.example')
    required = {'submission/demo.mp4', 'slides/migration-rehearsal.pptx',
                'docs/evaluation_report.md', 'evals/replay_current.py', 'evals/audit.py',
                'evals/replay_audit.py', 'tests/test_coverage.py', 'tests/test_replay_audit.py',
                'PROCESS_LOG.md', 'docs/implementation_notes.md',
                'submission/demo-captions.srt', 'evals/evidence/completion/completion-receipt.json',
                'evals/evidence/completion/demo-2026-12-10-receipt.json', 'submission/demo-previous.mp4',
                'evals/evidence/completion/study-manifest.json'}
    assert required <= set(files), f'Missing deliverables: {required - set(files)}'
    manifest = {'base_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
                'identity': 'working source snapshot; hashes include uncommitted work',
                'personal_reflection': 'written by the student, 2026-12-10',
                'video': 'current interface live demo, 8m18s, recorded 2026-12-10, edited with part cards, highlights and zooms; December 7 demo retained as demo-previous.mp4, original as demo-original.mp4',
                'sha256': {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in files}}
    output = ROOT / 'submission/migration-rehearsal-improved-source.zip'
    temporary = output.with_suffix('.tmp')
    with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name in files:
            archive.write(ROOT / name, name)
        archive.writestr('SOURCE_MANIFEST.json', json.dumps(manifest, indent=2) + '\n')
    with zipfile.ZipFile(temporary) as archive:
        assert archive.testzip() is None
        for name, expected in manifest['sha256'].items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == expected, name
        assert 'evals/replay_current.py' in archive.namelist()
        assert 'tests/test_coverage.py' in archive.namelist()
        assert '.env' not in archive.namelist()
    temporary.replace(output)
    print(f'Verified {len(files)} files: {output.name}')

if __name__ == '__main__':
    main()
