"""Check the source/ELF test receipts with a temporary build tree and fake outputs."""
from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import py_compile
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import core_inputs


class BuildModeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.project = root/'project'
        self.work = root/'player'
        self.output = self.work/'bazel-bin'
        self.output.mkdir(parents=True)
        self.project.mkdir()
        for name in core_inputs.CONFIG:
            (self.project/name).write_bytes(b'test')
        (self.project/'src').mkdir()
        (self.project/'src/main.rt').write_bytes(b'fn main() {}')
        (self.project/'verified/unit').mkdir(parents=True)
        (self.project/'verified/unit/BUILD.bazel').write_bytes(b'test')
        for name in (*core_inputs.SUITES, *core_inputs.HELPERS,
                     'tests/flac_vectors.py', 'tests/fixtures/hevc-slices/reference.json',
                     'tests/fixtures/hevc-wpp/rows10.mp4', 'tests/fixtures/baseline.s16.zlib'):
            path = self.project/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'# stub\n')
        # Windows accounts may lack permission to create a directory link.
        # Only the presence of the upstream link is simulated.
        original = Path.is_symlink
        link = self.work/'vendor/rattle'
        self.enterContext(patch.object(Path,'is_symlink',lambda p: p == link or original(p)))
        self.enterContext(patch.object(core_inputs,'ROOT',self.project))
        self.sync('prepare')
        self.fake_elf('rattleplayer', '.unproved')

    def sync(self, action, checked=False):
        core_inputs.sync(action, self.work, checked=checked)

    def fake_elf(self, name, suffix, contents=b'example'):
        for ending in ('',suffix):
            (self.output/(name+ending)).write_bytes(b'\x7fELF'+contents)

    def test_performance_accepts_no_theorems_and_ignores_old_verdict(self):
        (self.output/'rattleplayer.verdict').write_bytes(b'old')
        with self.assertRaisesRegex(SystemExit,'not passed'):
            self.sync('verify')
        self.sync('test')
        out = StringIO()
        with redirect_stdout(out):
            self.sync('status')
        self.assertIn('unproved',out.getvalue())
        self.assertFalse((self.work/'.tested-core.checked').exists())
        with self.assertRaisesRegex(SystemExit,'proof-test'):
            self.sync('verify',True)

    def test_output_must_match_artifact_and_receipt(self):
        self.sync('test')
        (self.output/'rattleplayer.unproved').unlink()
        with self.assertRaisesRegex(SystemExit,'unproved'):
            self.sync('verify')
        self.fake_elf('rattleplayer','.unproved',b'changed')
        with self.assertRaisesRegex(SystemExit,'not passed'):
            self.sync('verify')
        (self.output/'rattleplayer').write_bytes(b'not an ELF')
        with self.assertRaisesRegex(SystemExit,'does not match'):
            self.sync('test')

    def test_stale_copy_or_new_source_cannot_reuse_test(self):
        self.sync('test')
        (self.work/'src/extra.rs').write_bytes(b'unexpected')
        with self.assertRaisesRegex(SystemExit,'Stale WSL source'):
            self.sync('verify')
        (self.project/'src/new.rs').write_bytes(b'new')
        self.sync('prepare')
        self.assertFalse((self.work/'src/extra.rs').exists())
        self.assertTrue((self.work/'src/new.rs').exists())
        with self.assertRaisesRegex(SystemExit,'not passed'):
            self.sync('verify')
        self.sync('test')
        (self.project/'BUILD.bazel').write_bytes(b'changed config')
        with self.assertRaisesRegex(SystemExit,'Stale WSL build'):
            self.sync('verify')

    def test_failed_build_or_rerun_cannot_reuse_success(self):
        self.sync('test')
        self.sync('prepare')
        self.sync('verify')
        self.sync('begin')
        with self.assertRaisesRegex(SystemExit, 'not passed'):
            self.sync('verify')
        for failed in (0, 1):
            self.sync('test')
            result = [None]*failed + [subprocess.CalledProcessError(1, 'suite')]
            with patch.object(subprocess, 'run', side_effect=result) as launch:
                with self.assertRaises(subprocess.CalledProcessError):
                    self.sync('test')
            self.assertEqual(launch.call_count, failed + 1)
            with self.assertRaisesRegex(SystemExit, 'not passed'):
                self.sync('verify')
        with self.assertRaises(SystemExit):
            self.sync('record')

    def test_regressions_and_terminal_dependencies_bind_receipt(self):
        self.sync('test')
        for name in ('tests/check.py', 'tests/terminal.py', 'tests/hevc_slice_invalid.py',
                     'tests/flac_vectors.py', 'scripts/terminal.py', 'scripts/playlist.py',
                     'tests/fixtures/hevc-wpp/rows10.mp4', 'tests/fixtures/baseline.s16.zlib',
                     'tests/fixtures/hevc-slices/reference.json'):
            path = self.project/name
            before = path.stat()
            path.write_bytes(b'# edit\n')
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            with self.subTest(name=name), self.assertRaisesRegex(SystemExit, 'not passed'):
                self.sync('verify')
            path.write_bytes(b'# stub\n')
        self.sync('verify')
        for name in ('tests/avc_parallel_vectors.py', 'tests/fixtures/avc-parallel/rows.mp4'):
            path = self.project/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'new')
            with self.assertRaisesRegex(SystemExit, 'not passed'):
                self.sync('verify')
            path.unlink()
        for name in ('tests/decode_bench.py', 'tests/audio_bench.py', 'tests/host.rs',
                     'tests/fixtures/Twilight-English.ass', 'tests/fixtures/Twilight-High.mp4',
                     'desktop/video.py'):
            path = self.project/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'irrelevant')
        self.sync('verify')

    def test_inputs_must_match_across_the_suite(self):
        def swap_binary(binary):
            self.fake_elf('rattleplayer', '.unproved', b'replaced')

        def swap_test(binary):
            (self.project/'tests/flac_vectors.py').write_bytes(b'# edit\n')

        def swap_fixture(binary):
            (self.project/'tests/fixtures/hevc-wpp/rows10.mp4').write_bytes(b'replaced')

        def swap_source(binary):
            for root in (self.project, self.work):
                (root/'src/main.rt').write_bytes(b'fn main(){ }')

        for change in (swap_binary, swap_test, swap_fixture, swap_source):
            self.sync('test')
            with self.subTest(change=change.__name__), patch.object(core_inputs, 'run_regressions', change):
                with self.assertRaisesRegex(SystemExit, 'changed during testing'):
                    self.sync('test')
                with self.assertRaisesRegex(SystemExit, 'not passed'):
                    self.sync('verify')

    def test_assertions_and_fresh_python_sources(self):
        helper = self.project/'tests/flac_vectors.py'
        helper.write_bytes(b'value = 1\n')
        before = helper.stat()
        py_compile.compile(str(helper), doraise=True, optimize=0,
                           invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
        helper.write_bytes(b'value = 2\n')
        os.utime(helper, ns=(before.st_atime_ns, before.st_mtime_ns))
        for suite in core_inputs.SUITES:
            (self.project/suite).write_bytes(
                b'from flac_vectors import value\nif not __debug__ or value != 2: raise SystemExit(1)\n')
        with patch.dict(os.environ, PYTHONOPTIMIZE='1'):
            self.sync('test')
        self.sync('verify')

    @unittest.skipUnless(sys.platform.startswith('linux'), 'WSL/Linux bash wrapper')
    def test_wrapper_dispatch(self):
        # Only exercise shell routing. Neither the compiler nor Bazel runs.
        wrapper = Path(core_inputs.__file__).with_name('wsl.sh')
        base = self.work.parent
        for name, body in (
                ('bin/bazel', 'exit 0'), ('upstream/rattle/build/rattle', 'exit 1'),
                ('bin/python3', '[[ ! -v PYTHONOPTIMIZE ]] || exit 7\nprintf "step %s %s\\n" "$2" "${4:-default}"')):
            file = base/name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(('#!/bin/bash\n'+body+'\n').encode())
            file.chmod(0o755)
        env = dict(os.environ, RATTLEPLAYER_HOME=str(base), PYTHONOPTIMIZE='1')
        for command, expected in (('build-status', ['step status default']),
                                  ('proof-status', ['step status --checked']),
                                  ('test', ['step begin default', 'step test default']),
                                  ('proof-test', ['step begin --checked', 'step test --checked']),
                                  ('analyze', ['step prepare default'])):
            run = subprocess.run(['bash', wrapper, command], env=env, text=True,
                                 capture_output=True, timeout=10)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual([line for line in run.stdout.splitlines() if line.startswith('step ')],
                             expected, command)

    def test_receipts_are_independent(self):
        self.sync('test')
        self.fake_elf('rattleplayer.checked','.verdict')
        (self.output/'rattleplayer.checked.theorem').write_bytes(b'example')
        with self.assertRaisesRegex(SystemExit,'Missing theorem'):
            self.sync('test',True)
        theorem = self.output/'verified/unit/unit.theorem'
        theorem.parent.mkdir(parents=True)
        theorem.write_bytes(b'example')
        self.sync('test',True)
        self.sync('verify',True)
        self.sync('begin')
        self.sync('verify',True)
        self.sync('test')
        self.sync('begin',True)
        self.sync('verify')
        with self.assertRaisesRegex(SystemExit, 'not passed'):
            self.sync('verify',True)
        self.sync('test',True)
        theorem.write_bytes(b'changed')
        with self.assertRaisesRegex(SystemExit,'not passed'):
            self.sync('verify',True)
        self.sync('verify')


if __name__ == '__main__':
    unittest.main()
