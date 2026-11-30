"""Copy MISP's MispQL conformance suite into tests/conformance/.

    python tools/sync_conformance.py MISP_CHECKOUT [--rev REV]

MISP owns the suite (app/Test/MispQL); mispql keeps a copy that tests/test_conformance.py
replays. The copy is taken from a commit, not from the working tree, and ORIGIN in the
copy names that commit. REV defaults to the checkout's HEAD. The previous copy is replaced
as a whole, so cases MISP removed go too.
"""
import argparse
import io
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path, PurePosixPath

REPO = Path(__file__).resolve().parent.parent
COPY = REPO / 'tests' / 'conformance'
SUITE = 'app/Test/MispQL'


def git(checkout, *arguments):
    try:
        done = subprocess.run(['git', '-C', str(checkout), *arguments], capture_output=True, check=True)
    except subprocess.CalledProcessError as e:
        sys.exit(f'sync_conformance.py: git {" ".join(arguments)}: {e.stderr.decode(errors="replace").strip()}')
    return done.stdout


def extract(archive, into):
    """The suite's files from a `git archive` of it, written under `into`; their count."""
    count = 0
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for member in tar:
            if not member.isfile():
                continue  # directories, and the archive's pax header
            path = PurePosixPath(member.name).relative_to(SUITE)
            if '..' in path.parts:
                sys.exit(f'sync_conformance.py: unexpected path in the archive: {member.name}')
            target = into.joinpath(*path.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(tar.extractfile(member).read())
            count += 1
    return count


def main():
    arguments = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    arguments.add_argument('misp', type=Path, help='a MISP checkout')
    arguments.add_argument('--rev', default='HEAD', help='the commit to copy from (default: HEAD)')
    options = arguments.parse_args()

    commit = git(options.misp, 'rev-parse', '--verify', f'{options.rev}^{{commit}}').decode().strip()
    if not git(options.misp, 'ls-tree', commit, f'{SUITE}/VERSION'):
        sys.exit(f'sync_conformance.py: {commit} has no {SUITE}/VERSION')
    archive = git(options.misp, 'archive', '--format=tar', commit, SUITE)

    if COPY.exists() and any(COPY.iterdir()) and not (COPY / 'ORIGIN').is_file():
        sys.exit(f'sync_conformance.py: {COPY} holds files but no ORIGIN: not a copy this script made')
    staging = COPY.with_name(COPY.name + '.new')
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir()
    try:
        count = extract(archive, staging)
        (staging / 'ORIGIN').write_text(f'MISP {commit} {SUITE}\n', encoding='utf-8')
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    shutil.rmtree(COPY, ignore_errors=True)
    staging.rename(COPY)
    print(f'{COPY.relative_to(REPO)}: {count} files from MISP {commit}')
    print('Next: .venv/bin/pytest tests/test_conformance.py')


if __name__ == '__main__':
    main()
