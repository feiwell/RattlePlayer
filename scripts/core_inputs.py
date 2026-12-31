"""Sync the WSL build copy and bind a successful test to its inputs and ELF."""
from hashlib import sha256
from pathlib import Path
import os
import re
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
TREES = ('src', 'specs', 'proofs', 'lemmas', 'verified')
CONFIG = ('.bazelrc', 'BUILD.bazel', 'MODULE.bazel')


def inputs(root):
    for name in CONFIG:
        yield Path(name)
    for name in TREES:
        for path in (root/name).rglob('*'):
            if path.is_symlink():
                raise SystemExit(f'Unexpected link in build inputs: {path}')
            if path.is_file() and (path.suffix in ('.rs', '.rt', '.antt') or path.name == 'BUILD.bazel'):
                yield path.relative_to(root)


def proof_status(work, files, binary):
    """Inventory for the project's simple .rt style, not a proof checker."""
    tags = clauses = pre = 0
    print('Source                                   total fn   ensures   requires')
    for path in sorted(p for p in files if p.suffix == '.rt'):
        source = (work/path).read_text(encoding='utf-8')
        # A #[total] on a Drop implementation/struct is not a function.
        n = len(re.findall(r'#\[total\]\s+(?:pub\s+)?fn\s+', source))
        e = len(re.findall(r'^\s*ensures\b', source, re.M))
        r = len(re.findall(r'^\s*requires\b', source, re.M))
        if not n and not e and not r:
            continue
        print(f'{path.as_posix():<40}{n:>9}{e:>10}{r:>11}')
        tags += n
        clauses += e
        pre += r
    print(f'Inventory: {tags} total functions, {clauses} ensures, {pre} requires.')
    print('Counts cover explicitly annotated functions, not correctness of the entire player.')
    print('Tested ELF SHA-256:', sha256(binary).hexdigest())


# Only the ELF regressions run by this script and their local dependencies.
# Host-only Rust tests, GUI assets, generators and interop benchmarks stay out.
SUITES = ('tests/check.py', 'tests/terminal.py')
HELPERS = ('tests/hevc_slice_invalid.py', 'scripts/terminal.py', 'scripts/playlist.py')
DEMOS = {'Twilight-High.mp4', 'Twilight-10-Tracks.mkv', 'Twilight-B-Tracks.mkv',
         'Twilight-HEVC-Tracks.mkv'}


def regression_inputs(root):
    for name in (*SUITES, *HELPERS):
        yield Path(name)
    for path in (root/'tests').glob('*_vectors.py'):
        yield path.relative_to(root)
    fixtures = root/'tests/fixtures'
    for path in fixtures.rglob('*'):
        if path.parent == fixtures and path.name in DEMOS:
            continue
        if path.suffix.lower() in ('.mp4', '.mkv', '.zlib', '.json') and path.is_file():
            yield path.relative_to(root)


def stage(work, target, mode, prepare):
    expected = set(inputs(ROOT))
    stale = set(inputs(work)) - expected
    if prepare:
        # Remove only superseded build-copy files, e.g. bits.rs after migration
        # to bits.rt. Leaving both in the same crate makes module lookup ambiguous.
        for rel in stale:
            (work/rel).unlink()
    elif stale:
        raise SystemExit(f'Stale WSL source files: {sorted(stale)}')
    # A performance build can coexist with stale verdicts in bazel-bin.
    # Select the artifact explicitly, never by looking for a verdict file.
    digest = sha256(target.encode('ascii') + b'\0')
    for rel in sorted(expected):
        data = (ROOT/rel).read_bytes()
        dest = work/rel
        if not dest.is_file() or dest.read_bytes() != data:
            if not prepare:
                raise SystemExit(f'Stale WSL build: {rel}. Run scripts/wsl.sh {mode} first.')
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        if not prepare:
            digest.update(rel.as_posix().encode() + b'\0' + sha256(data).digest())
    return digest, expected


def fingerprint(work, target, mode, checked):
    digest, expected = stage(work, target, mode, False)
    for rel in sorted(regression_inputs(ROOT)):
        path = ROOT/rel
        if path.is_symlink() or not path.is_file():
            raise SystemExit(f'Missing or linked regression input: {rel}')
        digest.update(rel.as_posix().encode() + b'\0' + sha256(path.read_bytes()).digest())
    output = work/'bazel-bin'
    if not (output/target).is_file():
        raise SystemExit(f'Missing {target}. Run scripts/wsl.sh {mode} first.')
    binary = (output/target).read_bytes()
    suffix = '.verdict' if checked else '.unproved'
    artifact = output/(target + suffix)
    if not binary.startswith(b'\x7fELF') or not artifact.is_file() or binary != artifact.read_bytes():
        raise SystemExit(f'The current core does not match {artifact.name}')
    digest.update(binary)
    artifacts = []
    if checked:
        artifacts.append(Path(target + '.theorem'))
        for path in sorted(expected):
            if path.name == 'BUILD.bazel' and path.parts[0] == 'verified':
                artifacts.append(path.parent/(path.parent.name+'.theorem'))
    for artifact in artifacts:
        path = output/artifact
        if not path.is_file() or not path.stat().st_size:
            raise SystemExit(f'Missing theorem: {artifact}. Run scripts/wsl.sh proof-test first.')
        digest.update(sha256(path.read_bytes()).digest())
    return digest.hexdigest(), expected, binary, len(artifacts)


def run_regressions(binary):
    # Imported helpers must come from the just-hashed sources even after a
    # same-size edit within one second. Also cover terminal.py's subprocess.
    with tempfile.TemporaryDirectory() as cache:
        env = dict(os.environ, PYTHONOPTIMIZE='0', PYTHONDONTWRITEBYTECODE='1',
                   PYTHONPYCACHEPREFIX=cache)
        for suite in SUITES:
            subprocess.run([sys.executable, ROOT/suite, binary], env=env, check=True)


def sync(action, work, *, checked=False):
    if action not in ('prepare', 'begin', 'test', 'verify', 'status') or work.name != 'player' or work == ROOT:
        raise SystemExit('Expected prepare, begin, test, verify or status and the WSL player copy')
    target = 'rattleplayer.checked' if checked else 'rattleplayer'
    mode = 'proof-test' if checked else 'test'
    receipt = '.tested-core.checked' if checked else '.tested-core'
    stamp = work/receipt
    if stamp.is_symlink():
        raise SystemExit(f'Unexpected link in the build copy: {receipt}')
    # Invalidate this target before staging or building. A failed rebuild or
    # rerun must not leave a previous success available for export.
    if action in ('begin', 'test'):
        stamp.unlink(missing_ok=True)
    if not (work/'vendor/rattle').is_symlink():
        raise SystemExit('Missing upstream link in the WSL player copy')
    for name in (*TREES, *CONFIG):
        if (work/name).is_symlink():
            raise SystemExit(f'Unexpected link in the build copy: {name}')
    if action in ('prepare', 'begin'):
        stage(work, target, mode, True)
        return
    if action == 'test':
        before = fingerprint(work, target, mode, checked)[0]
        run_regressions(work/'bazel-bin'/target)
    digest, expected, binary, count = fingerprint(work, target, mode, checked)
    if action == 'test':
        if digest != before:
            raise SystemExit('Build, executable or regression inputs changed during testing')
        stamp.write_text(digest, encoding='ascii')
    elif not stamp.is_file() or stamp.read_text(encoding='ascii') != digest:
        raise SystemExit(f'Current sources, executable or regressions have not passed scripts/wsl.sh {mode}')
    if action == 'status':
        if checked:
            print(f'Optional checked build: verdict and {count} theorem files match.')
            proof_status(work, expected, binary)
        else:
            print('Tested performance build: unproved. No formal proofs checked.')
            print('Tested ELF SHA-256:', sha256(binary).hexdigest())


if __name__ == '__main__':
    if len(sys.argv) != 3 and not (len(sys.argv) == 4 and sys.argv[3] == '--checked'):
        raise SystemExit('Usage: core_inputs.py prepare|begin|test|verify|status WORK [--checked]')
    sync(sys.argv[1], Path(sys.argv[2]).resolve(), checked=len(sys.argv) == 4)
