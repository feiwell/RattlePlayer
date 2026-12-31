"""Offline Windows x64 bundle builder. Run after `wsl -d Ubuntu -e bash scripts/wsl.sh test`."""
from hashlib import sha256
from importlib import metadata
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import wave
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / 'build'
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))


def copy(source, dest):
    dest.parent.mkdir(exist_ok=True, parents=True)
    shutil.copyfile(source, dest)


def pack_python(runtime, licenses):
    import tkinter
    if sys.version_info[:2] != (3, 14) or sys.maxsize < 2**32 or tkinter.TkVersion != 9.0:
        raise RuntimeError('This profile needs Windows x64 CPython 3.14 with embedded Tcl/Tk 9.')
    base = Path(sys.base_prefix)
    for file in ['python.exe', 'pythonw.exe', 'python314.dll', 'python3.dll',
                 'vcruntime140.dll', 'vcruntime140_1.dll']:
        copy(base / file, runtime / file)
    copy(base / 'LICENSE.txt', licenses / 'Python.txt')
    for file in ('_tkinter.pyd', 'tcl90.dll', 'tcl9tk90.dll', 'libtommath.dll', 'zlib1.dll',
                 '_ctypes.pyd', 'libffi-8.dll', '_queue.pyd', 'select.pyd', '_socket.pyd',
                 'unicodedata.pyd', '_decimal.pyd', '_bz2.pyd', '_lzma.pyd', '_zstd.pyd',
                 '_elementtree.pyd', 'pyexpat.pyd', '_uuid.pyd', '_wmi.pyd'):
        copy(base / 'DLLs' / file, runtime / file)
    # Only CPython modules. No .pth files, site hooks, pip config or user data.
    lib = base / 'Lib'
    excluded = {'site-packages', 'ensurepip', 'idlelib', 'venv', 'test', 'turtledemo',
                'pydoc_data', '__pycache__', 'unittest', 'sqlite3'}
    with ZipFile(runtime / 'python314.zip', 'w', ZIP_DEFLATED) as archive:
        for source in sorted(lib.rglob('*.py')):
            relative = source.relative_to(lib)
            if not excluded.intersection(relative.parts):
                archive.write(source, relative.as_posix())
    # This isolated path file is read by python314.dll before any app code.
    (runtime / 'python314._pth').write_text('python314.zip\n.\npackages\napp\n', encoding='ascii')
    binary = runtime / 'app/core/rattleplayer'
    versions = ['RattlePlayer 0.12 performance build (unproved, O3, whole program, SIMD)',
                f'Core ELF SHA-256 {sha256(binary.read_bytes()).hexdigest()}',
                f'CPython {sys.version.split()[0]}', f'Tcl/Tk {tkinter.TkVersion}']
    for package, allowed in [('numpy', ('numpy', 'numpy.libs')), ('pillow', ('PIL',))]:
        dist = metadata.distribution(package)
        versions.append(package + ' ' + dist.version)
        for item in dist.files or []:
            if '..' in item.parts or item.is_absolute():
                continue
            if 'licenses' in item.parts and item.parts[0].endswith('.dist-info'):
                copy(dist.locate_file(item), licenses / package / Path(*item.parts[2:]))
            elif item.parts[0] in allowed and 'tests' not in item.parts and item.suffix in ('.py', '.pyd', '.dll'):
                copy(dist.locate_file(item), runtime / 'packages' / item)
    (licenses / 'versions.txt').write_text('\n'.join(versions) + '\n', encoding='utf-8')


def pack_app(out):
    from desktop.art import default_art
    from flac_vectors import silent_flac
    from mp3_vectors import silent_mp3
    app = out / 'runtime' / 'app'
    (app / 'core').mkdir(parents=True)
    for name in ('__init__', 'app', 'art', 'color', 'drop', 'media', 'session', 'subtitles', 'tracks', 'transport', 'video', 'view', 'win_audio'):
        copy(ROOT / 'desktop' / (name+'.py'), app / 'desktop' / (name+'.py'))
    copy(ROOT / 'scripts/playlist.py', app / 'scripts/playlist.py')
    copy(ROOT / 'scripts/portable_smoke.py', app / 'portable_smoke.py')
    copy(ROOT / 'RattlePlayer.pyw', app / 'RattlePlayer.pyw')
    copy(ROOT / 'docs/MP3-WINDOW.md', out / 'licenses/MP3-WINDOW.md')
    copy(ROOT / 'docs/AAC-TABLES.md', out / 'licenses/AAC-TABLES.md')
    copy(ROOT / 'docs/CABAC.md', out / 'licenses/CABAC.md')
    copy(ROOT / 'docs/AC3-TABLES.md', out / 'licenses/AC3-TABLES.md')
    copy(ROOT / 'docs/HEVC-TABLES.md', out / 'licenses/HEVC-TABLES.md')
    for name in ('Color-PQ.mp4', 'Color-HLG.mkv'):
        copy(ROOT / 'tests/fixtures/color' / name, out / name)
    for name in ('AVC-709-Full.mp4', 'AVC-709-Limited.mkv'):
        copy(ROOT / 'tests/fixtures/avc-color' / name, out / name)
    for name in ('Twilight-Slices10.mp4', 'Twilight-Slices10.mkv'):
        copy(ROOT / 'tests/fixtures/hevc-slices' / name, out / name)
    copy(ROOT / 'tests/fixtures/hevc10/Twilight-10.mp4', out / 'Twilight-10.mp4')
    copy(ROOT / 'tests/fixtures/Twilight-10-Tracks.mkv', out / 'Twilight-10-Tracks.mkv')
    copy(ROOT / 'tests/fixtures/hevc-b/Twilight-B.mp4', out / 'Twilight-B.mp4')
    copy(ROOT / 'tests/fixtures/Twilight-B-Tracks.mkv', out / 'Twilight-B-Tracks.mkv')
    copy(ROOT / 'tests/fixtures/hevc/Twilight-HEVC.mp4', out / 'Twilight-HEVC.mp4')
    copy(ROOT / 'tests/fixtures/Twilight-HEVC-Tracks.mkv', out / 'Twilight-HEVC-Tracks.mkv')
    copy(ROOT / 'tests/fixtures/Twilight.mp4', out / 'Twilight.mp4')
    copy(ROOT / 'tests/fixtures/Twilight-High.mp4', out / 'Twilight-High.mp4')
    copy(ROOT / 'tests/fixtures/Twilight-Slices.mp4', out / 'Twilight-Slices.mp4')
    copy(ROOT / 'tests/fixtures/Twilight.mkv', out / 'Twilight-MKV.mkv')
    for name in ('Twilight-MKV.srt', 'Twilight-English.ass', 'Twilight-Tracks.mkv'):
        copy(ROOT / 'tests/fixtures' / name, out / name)
    copy(ROOT / 'docs/PORTABLE.md', out / '使用说明.txt')
    subprocess.run(['wsl.exe', '-d', 'Ubuntu', '-e', 'bash', 'scripts/export-core.sh',
                    out.relative_to(ROOT).as_posix()], cwd=ROOT, check=True)
    samples = app / 'samples'
    samples.mkdir()
    copy(ROOT / 'tests/fixtures/avc-parallel/slices4.mp4', samples / 'slices4.mp4')
    copy(ROOT / 'tests/fixtures/hevc-wpp/rows10.mp4', samples / 'rows10.mp4')
    with wave.open(str(samples/'silence.wav'), 'wb') as wav:
        wav.setparams((2, 2, 48000, 48000, 'NONE', 'NONE'))
        wav.writeframes(bytes(192000))
    (samples/'silence.flac').write_bytes(silent_flac())
    (samples/'silence.mp3').write_bytes(silent_mp3())
    from video_demo import demo
    (out/'Twilight.avi').write_bytes(demo())
    ico = out.parent / 'RattlePlayer.ico'
    default_art().save(ico, sizes=[(n,n) for n in (16, 24, 32, 48, 64, 128, 256)])
    csc = Path(os.environ['SystemRoot']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
    subprocess.run([str(csc), '/nologo', '/target:winexe', '/platform:x64', '/optimize+',
                    '/codepage:65001', '/reference:System.Windows.Forms.dll', '/win32icon:'+str(ico),
                    '/out:'+str(out/'RattlePlayer.exe'), str(ROOT/'scripts/Launcher.cs')], check=True)


def smoke(out):
    # Neither the current working directory nor PATH should have to name the project.
    env = dict(os.environ, PYTHONPATH='Z:\\nonexistent', PYTHONHOME='Z:\\nonexistent',
               PATH=os.pathsep.join([str(Path(os.environ['SystemRoot'])/'System32'), os.environ['SystemRoot']]))
    test = subprocess.run([str(out/'RattlePlayer.exe'), '--self-test'], cwd=out.parent, env=env,
                          capture_output=True, timeout=75)
    print(test.stdout.decode('utf-8', errors='replace'), flush=True)
    if test.returncode:
        raise RuntimeError(test.stderr.decode('utf-8', errors='replace') or f'self-test exit {test.returncode}')
    # Also exercise direct inheritance, which preserves case-duplicate keys.
    subprocess.run([str(out/'RattlePlayer.exe'), '--self-test'], cwd=out.parent,
                   timeout=75, check=True)


def build():
    BUILD.mkdir(exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix='portable-', dir=BUILD))
    out = stage / 'RattlePlayer'
    print('Staging:', out, flush=True)
    pack_app(out)
    pack_python(out / 'runtime', out / 'licenses')
    smoke(out)
    bundle = stage / 'RattlePlayer-Performance-0.12-Windows-x64-WSL2.zip'
    with ZipFile(bundle, 'w', ZIP_DEFLATED, compresslevel=5) as archive:
        for path in sorted(out.rglob('*')):
            if path.is_file():
                archive.write(path, path.relative_to(stage).as_posix())
    with tempfile.TemporaryDirectory(prefix='便携版 验证 & ', dir=BUILD) as other:
        with ZipFile(bundle) as archive:
            archive.extractall(other)
        installed = Path(other)/'RattlePlayer'
        for source in out.rglob('*'):
            if source.is_file() and (installed/source.relative_to(out)).read_bytes() != source.read_bytes():
                raise RuntimeError(f'Extracted file differs from staging copy: {source.name}')
        smoke(installed)
    print('Verified:', bundle, bundle.stat().st_size, 'bytes')
    print('ZIP SHA-256:', sha256(bundle.read_bytes()).hexdigest())


if __name__ == '__main__':
    build()
