"""Compile the test-only Rust adapter with the same executable code as Rattle.

The small .rt modules use ordinary Rust bodies and single-line proof clauses.
Keep all executable lines verbatim. Anything outside this narrow convention
must either compile as Rust or fail the host build. No production input is
modified and the Rattle build never consumes this test projection.
"""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
ANNOTATION = re.compile(
    r'#!\[(?:dialect|targets)\(.*\)\]|#\[(?:total|never_panics|derive\(Drop\))\]|'
    r'ghost \w+:\s*\{.*\},|'
    r'(?:requires|ensures)(?:\s+\w+)?\s*\{.*\}|ghost \{ from .* use .* \};|prove! \{.*\};'
)


def project(source, dest):
    lines = source.read_text(encoding='utf-8').splitlines(keepends=True)
    dest.write_text(''.join('\n' if ANNOTATION.fullmatch(line.strip()) else line for line in lines),
                    encoding='utf-8')


def compile_host(out, *, unit=False, simd=False):
    with tempfile.TemporaryDirectory() as folder:
        stage = Path(folder)
        for module in (ROOT/'src').glob('*.rt'):
            if module.name != 'main.rt':
                project(module, stage/(module.stem+'.rs'))
        args = ['rustc', '--edition=2021']
        externs = []
        for name in re.findall(r'"//verified/(\w+)"', (ROOT/'BUILD.bazel').read_text(encoding='utf-8')):
            source = stage/(name+'.rs')
            project(ROOT/'verified'/name/'src/lib.rt', source)
            lib = stage/('lib'+name+'.rlib')
            subprocess.run([*args, '--crate-type=rlib', source, '-o', lib], check=True)
            externs.extend(['--extern', f'{name}={lib}'])
        env = dict(os.environ, RATTLEPLAYER_MODULES=str(stage))
        # Stable rustc runs the scalar fallback. An optional nightly run
        # exercises the same vector kernels as the performance executable.
        features = ['--cfg', 'feature="simd"'] if simd else []
        subprocess.run([*args, *externs, *features, *(['--test'] if unit else []),
                        ROOT/'tests/host.rs', '-o', out], env=env, check=True)


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: python tests/rust_host.py OUTPUT')
    compile_host(Path(sys.argv[1]))
