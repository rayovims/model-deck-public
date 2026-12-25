"""The job runner on a machine of the fleet: what it takes in, how it runs, stops and loses a program, and what it hands back.
Its commands run as they do over SSH, as processes of their own, from a copy in a folder of the test."""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import support
import deck_jobs as runner
from model_deck_server.job_files import relative

JOB = 'a1' * 12
POSIX = unittest.skipIf(os.name == 'nt', 'POSIX shells and process groups')

# Stands in for Blender: says its version, or runs the runner's script with a bpy of its own that writes each frame.
BLENDER = '''#!{python}
import os, re, sys, time, types
if '--version' in sys.argv:
    print('Blender 5.2.4 LTS'); sys.exit()
scene_file, script = next(a for a in sys.argv if a.endswith('.blend')), sys.argv[sys.argv.index('--python') + 1]
# Saved version, engine, movie or image, missing files, first frame, last frame, and words for what else the scene has.
facts = open(scene_file).read().split('|') + ['']
work, has, paths = os.getcwd(), facts[6].split(), [p for p in facts[3].split(',') if p]
def noted(what):
    with open(os.path.join(os.path.dirname(script), 'noted'), 'a') as file: file.write(what + '\\n')
class Obj(types.SimpleNamespace): pass
render = Obj(engine=facts[1], is_movie_format=facts[2] == 'movie', filepath='', use_file_extension=False, use_overwrite=False, use_placeholder=True)
scene = Obj(name='Scene', render=render, frame_start=int(facts[4]), frame_end=int(facts[5]), frame_step=1, frame_current=0,
            cycles=Obj(device='CPU', shading_system='osl' in has))
def frame_set(frame): scene.frame_current = frame; noted('set %d' % frame)
scene.frame_set = frame_set
handlers = Obj(render_write=[], render_stats=[])
def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as file: file.write(text)
class Draw:
    def get_rna_type(self): return Obj(properties=['animation', 'write_still'] + ([] if 'old' in has else ['frame_start', 'frame_end']))
    def __call__(self, write_still=False, animation=False, frame_start=None, frame_end=None):
        first, last = (scene.frame_start if frame_start is None else frame_start), (scene.frame_end if frame_end is None else frame_end)
        path = render.filepath
        if 'old' not in has:
            if re.search('(?<!{{){{(?!{{)', path.replace('{{{{', '')): raise RuntimeError('Error: Parse errors in path ' + path)
            path = path.replace('{{{{', '{{').replace('}}}}', '}}')
        noted('drew %s of %d-%d on %s' % ('%d-%d' % (first, last) if animation else 'a still', scene.frame_start, scene.frame_end, scene.cycles.device))
        for each in handlers.render_stats: each('Fra: 1 | Sample 4/8', None)
        for frame in range(first, last + 1) if animation else [scene.frame_current]:
            scene.frame_current = frame
            number = '%04d' % frame if animation else ''
            if 'passes' in has: write(os.path.join(work, 'passes', 'depth%s.exr' % (number or ('%04d' % frame if 'old' in has else ''))), 'depth %d' % frame)
            if render.is_movie_format:
                for each in handlers.render_write: each(scene)
            elif render.use_overwrite or not os.path.exists(path + number + '.png'):
                write(path + number + '.png', 'frame %d' % frame)
            if 'stuck%d' % frame in has: noted('stuck'); time.sleep(300)
        if render.is_movie_format:
            if '#' in os.path.basename(path): os.abort()
            write('%s%04d-%04d.mp4' % (path, first, last), 'video')
def search(directory):
    noted('searched ' + directory)
    for folder, _, names in os.walk(directory):
        for name in names:
            for library in libraries:
                if library.filepath.endswith('/' + name): library.filepath = os.path.join(folder, name)
            paths[:] = [os.path.join(folder, name) if p.endswith('/' + name) else p for p in paths]
def loaded(library):
    noted('reloaded ' + os.path.relpath(library.filepath, work)); library.is_missing = False; paths.append('/Users/owner/bark.png')
libraries = [Obj(filepath=p, is_missing=True, parent=None) for p in paths if p.endswith('.blend')]
for library in libraries: library.reload = lambda library=library: loaded(library)
class Cards(Obj):
    def __setattr__(self, name, value):
        if name == 'compute_device_type' and value != ('OPTIX' if 'optix' in has else 'CUDA'): raise TypeError(value)
        super().__setattr__(name, value)
cards = [Obj(name='RTX 5090', type='OPTIX' if 'optix' in has else 'CUDA', use=False), Obj(name='A processor', type='CPU', use=True)]
bpy = types.ModuleType('bpy')
bpy.context = Obj(scene=scene, preferences=Obj(addons=dict(cycles=Obj(preferences=Cards(devices=cards, get_devices=lambda: None)))))
bpy.app = Obj(version=(4, 2, 0) if 'old' in has else (5, 2, 4), version_string='5.2.4 LTS', handlers=handlers)
bpy.data = Obj(version=tuple(map(int, facts[0].split('.'))), filepath=scene_file, scenes=[scene], images=[], libraries=libraries)
bpy.path = Obj(abspath=lambda path, library=None: path)
bpy.utils = Obj(blend_paths=lambda absolute, packed, local: list(paths))
bpy.ops = Obj(render=Obj(render=Draw()), file=Obj(find_missing_files=search))
sys.modules['bpy'] = bpy
sys.argv = ['blender'] + sys.argv[sys.argv.index('--'):]
exec(compile(open(script).read(), script, 'exec'), {{'__name__': '__main__'}})
'''


def packed(files, **member):
    """A tar stream of names and contents, or of one member as given."""
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w') as tar:
        for name, content in files.items():
            entry = tarfile.TarInfo(name)
            entry.size, entry.mtime, entry.mode = len(content), 1_700_000_000, 0o644
            for key, value in member.items(): setattr(entry, key, value)
            tar.addfile(entry, io.BytesIO(content))
    return stream.getvalue()


class Names(unittest.TestCase):
    def test_a_name_stays_inside_the_folder(self):
        self.assertEqual(runner.safe('./textures/wood.png'), 'textures/wood.png')
        for name in ('/etc/passwd', '../x', 'a/../../x', 'a//b', '', '.', './', 'C:/x', 'c:x', '\\\\host\\x', 'a\nb', 'a\0b'):
            with self.subTest(name), self.assertRaises(runner.Problem): runner.safe(name)

    def test_windows_refuses_what_it_cannot_store(self):
        for name in ('aux.c', 'textures/CON', 'nul', 'a/com1.png', 'a.', 'a ', 'a:b', 'a\\b', 'what?.png'):
            with self.subTest(name):
                self.assertRaises(runner.Problem, runner.safe, name, windows=True)
        self.assertEqual(runner.safe('src/aux.c', windows=False), 'src/aux.c')
        self.assertEqual(runner.safe('console/common.png', windows=True), 'console/common.png')

    def test_only_a_name_every_computer_can_store_travels(self):
        for name in ('a\nb.txt', 'a\\b.txt', 'a\x7f', 'half\udce9.txt', 'c:x', '\u5b57' * 86, 'a/' * 600 + 'b', '\u5b57/' * 499 + '\u5b57' * 9):
            with self.subTest(name[:20]): self.assertFalse(runner.travels(name))
        for name in ('caf\u00e9/\u5b57.png', 'a b/#1 {x}.png', 'src/aux.c', 'x' * 255):
            with self.subTest(name[:20]):
                self.assertTrue(runner.travels(name))
                self.assertEqual(relative(name), name)


class OnWindows(unittest.TestCase):
    """What the runner prepares for Windows, prepared here."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.job = Path(folder.name)
        (self.job / 'work').mkdir()
        windows = mock.patch.object(runner, 'WINDOWS', True)
        windows.start()
        self.addCleanup(windows.stop)

    def test_one_line_is_given_to_the_shell_as_it_is(self):
        command = runner.shell_command(self.job, ' for %i in (*.png) do echo %i\n', {'PATH': ''})
        self.assertTrue(command.endswith(' /d /s /c "for %i in (*.png) do echo %i"'), command)

    def test_several_lines_become_a_batch_file(self):
        for name in ('build.cmd', 'tool.exe'):
            (self.job / 'work' / name).write_text('')
            (self.job / 'work' / name).chmod(0o755)
        command = runner.shell_command(self.job, 'rem caf\u00e9\nset X=1\n\nbuild.cmd %X% && "build.cmd" "a && build.cmd"\ntool.exe\n', {'PATH': ''})
        self.assertTrue(command.endswith(f' /d /c call "{self.job / "command.cmd"}"'), command)
        self.assertEqual((self.job / 'command.cmd').read_bytes().decode().split('\r\n'), [
            '@echo off', 'chcp 65001 >nul', 'rem caf\u00e9', 'set X=1', 'call build.cmd %X% && call "build.cmd" "a && build.cmd"', 'tool.exe', ''])

    def test_python_prints_utf_8(self):
        with mock.patch.dict(os.environ, clear=False):
            os.environ.pop('PYTHONIOENCODING', None)
            self.assertEqual(runner.environment()['PYTHONIOENCODING'], 'utf-8')


class Frames(unittest.TestCase):
    def test_ranges_and_single_frames(self):
        self.assertEqual(runner.frame_list('1-4'), [1, 2, 3, 4])
        self.assertEqual(runner.frame_list('1, 5,9-11,10'), [1, 5, 9, 10, 11])
        self.assertIsNone(runner.frame_list(''))
        self.assertIsNone(runner.frame_list(None))
        for text in ('9-1', '1-', 'a', '1,,2', ',', '1-2-3', '-5'):
            with self.subTest(text), self.assertRaises(runner.Problem): runner.frame_list(text)


class Reading(unittest.TestCase):
    def read(self, *pieces, blender=False):
        progress = runner.Progress(blender)
        reached = []
        for piece in pieces:
            progress.read(piece)
            reached.append(progress.value and progress.value['fraction'])
        self.assertEqual(reached, sorted(reached, key=lambda f: -1 if f is None else f))
        return progress.value

    def test_ffmpeg_tells_its_clock(self):
        value = self.read('  Duration: 00:01:00.00, start: 0\n', 'frame=1 time=N/A\r', 'frame=9 time=00:00:15.', '00 bitrate=1\rframe')
        self.assertEqual(value, {'done': 15.0, 'total': 60.0, 'unit': 'seconds', 'fraction': .25})
        self.assertEqual(self.read('Duration: 00:00:10.00\n', 'time=00:00:12.00 \r')['fraction'], 1)

    def test_a_count_must_rise_before_it_is_progress(self):
        self.assertIsNone(self.read('loaded 12/12 plugins\n', 'built 12/25/2026 at 1/2\n', 'see http://x/3/40\n'))
        self.assertEqual(self.read('Rendered 10/300\n', 'Rendered 75/300\n'), {'done': 75, 'total': 300, 'unit': 'steps', 'fraction': .25})

    def test_percent_yields_to_a_count(self):
        self.assertEqual(self.read('10%\r', '20.5%\r')['unit'], 'percent')
        self.assertEqual(self.read(' 10%| 1/10 [\r', ' 20%| 2/10 [\r')['unit'], 'steps')

    def test_what_was_reached_is_never_taken_back(self):
        self.assertEqual(self.read('5/10\n', '9/10\n', '1/500\n', '2/500\n', '140%\n')['fraction'], .9)

    def test_blender_counts_frames_and_samples_within_one(self):
        value = self.read('[deck] Rendering 4 frames (0/4)\n', '[deck] Sample 8/16\n', '[deck] Frame 1 took 0.6 s (1/4)\n', '[deck] Sample 0/16\n', blender=True)
        self.assertEqual(value, {'done': 1, 'total': 4, 'unit': 'frames', 'fraction': .25})
        value = self.read('[deck] Rendering 1 frames (0/1)\n', '[deck] Sample 16/16\n', blender=True)
        self.assertEqual((value['done'], value['fraction']), (0, .99))


@POSIX
class Runner(unittest.TestCase):
    """The commands themselves, in a copy of the helper with a jobs folder of its own."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.script = self.root / 'deck_jobs.py'
        shutil.copy(runner.__file__, self.script)
        self.job = self.root / 'jobs' / JOB
        self.work = self.job / 'work'
        programs = self.root / 'bin'
        programs.mkdir()
        (programs / 'blender').write_text(BLENDER.format(python=sys.executable))
        (programs / 'blender').chmod(0o755)
        # Only this folder in PATH: no user systemd is asked for a unit, and no real Blender is found.
        self.env = {**os.environ, 'PATH': str(programs)}

    def ask(self, *args, data=b''):
        done = subprocess.run([sys.executable, str(self.script), *args], input=data, capture_output=True, env=self.env, timeout=60)
        self.assertEqual(done.stderr, b'')
        return done.stdout if args[0] == 'send' and not done.returncode else json.loads(done.stdout)

    def begin(self, files=None, **spec):
        self.assertNotIn('error', self.ask('receive', JOB, data=packed(files or {'in.txt': b'one'})))
        spec = {'id': JOB, 'kind': 'command', 'command': '', 'blender': None, 'memoryLimitGiB': None, 'done': [], **spec}
        self.assertEqual(self.ask('start', JOB, data=json.dumps(spec).encode() + b'\n'), {'started': True})

    def until(self, ready, seconds=30):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            state = self.ask('state', JOB)
            if ready(state): return state
            time.sleep(.1)
        self.fail(f'Not reached: {state}')

    def ended(self): return self.until(lambda state: state['status'] != 'running')

    def end(self):
        self.ask('stop', JOB)
        self.ended()

    def test_files_arrive_as_sent(self):
        self.assertEqual(self.ask('receive', JOB, data=packed({'./a/run.sh': b'echo hi'}, mode=0o755)), {'files': 1, 'bytes': 7})
        self.assertTrue(os.access(self.work / 'a/run.sh', os.X_OK))
        self.assertEqual(self.ask('receive', JOB, data=packed({'b.txt': b'x'}, mode=0o4666)), {'files': 1, 'bytes': 1})
        self.assertEqual([p.name for p in self.work.iterdir()], ['b.txt'])
        self.assertEqual((self.work / 'b.txt').stat().st_mode & 0o7777, 0o644)
        self.assertEqual(self.ask('state', JOB)['status'], 'none')

    def test_nothing_lands_outside_or_stands_for_something_else(self):
        for files, member in (({'../out.txt': b'x'}, {}), ({'/tmp/out.txt': b'x'}, {}), ({'a/../../out.txt': b'x'}, {}),
                              ({'link': b''}, {'type': tarfile.SYMTYPE, 'linkname': '/etc'}), ({'hard': b''}, {'type': tarfile.LNKTYPE, 'linkname': 'a'}),
                              ({'pipe': b''}, {'type': tarfile.FIFOTYPE}), ({'disk': b''}, {'type': tarfile.BLKTYPE})):
            with self.subTest(files=files):
                self.assertIn('error', self.ask('receive', JOB, data=packed(files, **member)))
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ['bin', 'deck_jobs.py', 'jobs'])
        self.assertIn('error', self.ask('receive', '../../x', data=packed({'a': b'x'})))

    def test_a_copy_cut_off_is_refused(self):
        refused = self.ask('receive', JOB, data=packed({'a': b'x' * 50_000})[:20_000])
        self.assertIn('cut off', refused['error'])
        self.assertNotIn('never', refused)

    def test_names_this_machine_cannot_store_are_refused_for_good(self):
        (self.root / 'Case').touch()
        if not (self.root / 'case').exists():
            self.skipTest('This disk tells capitals apart.')
        for files in ({'Wood.png': b'1', 'wood.png': b'2'}, {'tex': b'1', 'Tex/wood.png': b'2'}, {'Tex/wood.png': b'1', 'tex': b'2'}):
            with self.subTest(files):
                refused = self.ask('receive', JOB, data=packed(files))
                self.assertIn('tell capitals apart', refused['error'])
                self.assertTrue(refused['never'])
        with self.assertRaises(runner.Unfit): runner.safe('a:b', windows=True)

    def test_a_command_runs_in_its_folder_and_hands_back_what_it_wrote(self):
        self.begin({'in.txt': b'one', 'same.txt': b'as sent'}, command='mkdir -p out node_modules/x; tr a-z A-Z <in.txt >out/big.txt; '
                   'echo more >>in.txt; touch node_modules/x/y .DS_Store; ln -s /etc/hosts out/link; echo "caf\u00e9 5/10"')
        state = self.ended()
        self.assertEqual((state['status'], state['exitCode'], state['error'], state['log']), ('done', 0, None, 'caf\u00e9 5/10\n'))
        self.assertEqual([(r['path'], r['size'], r['final']) for r in state['results']], [('in.txt', 8, True), ('out/big.txt', 3, True)])
        self.assertLessEqual(state['startedAt'], state['finishedAt'])
        stream = self.ask('send', JOB, data=b'{"paths": ["out/big.txt", "in.txt"]}\n')
        with tarfile.open(fileobj=io.BytesIO(stream)) as tar:
            self.assertEqual([(m.name, tar.extractfile(m).read()) for m in tar], [('out/big.txt', b'ONE'), ('in.txt', b'onemore\n')])
        self.assertEqual(self.ask('remove', JOB), {'removed': True})
        self.assertFalse(self.job.exists())

    def test_what_cannot_be_sent_is_left_out_of_the_copy(self):
        self.begin(command='mkdir out; echo 1 >out/a.txt; echo 2 >secret.txt; chmod 000 secret.txt; echo 3 >z.txt; ln -s /etc/hosts link; ln -s /etc etc')
        self.ended()
        paths = ['gone.txt', 'out/a.txt', 'secret.txt', 'link', 'etc/hosts', '../../../deck_jobs.py', '/etc/hosts', 'out', 'z.txt']
        done = subprocess.run([sys.executable, str(self.script), 'send', JOB], input=json.dumps({'paths': paths}).encode() + b'\n', capture_output=True, env=self.env)
        self.assertEqual((done.returncode, done.stderr), (0, b''))
        with tarfile.open(fileobj=io.BytesIO(done.stdout)) as tar:
            self.assertEqual([(m.name, tar.extractfile(m).read()) for m in tar], [('out/a.txt', b'1\n'), ('z.txt', b'3\n')])

    def test_a_sent_folder_written_in_two_ways_is_no_result(self):
        self.begin({'Tex/wood.png': b'1', 'tex/metal.png': b'2'}, command='true')
        self.assertEqual(self.ended()['results'], [])

    def test_a_file_cut_short_while_it_is_sent_keeps_the_copy_whole(self):
        self.ask('receive', JOB, data=packed({'big.bin': b'x' * 4 * runner.BLOCK, 'z.txt': b'last'}))

        class Cutting(io.BytesIO):
            def write(stream, piece):
                os.truncate(self.work / 'big.bin', 0)
                return super().write(piece)
        stream = Cutting()
        with mock.patch.object(runner, 'ROOT', self.root / 'jobs'):
            runner.send(JOB, ['big.bin', 'z.txt'], stream)
        with tarfile.open(fileobj=io.BytesIO(stream.getvalue())) as tar:
            self.assertEqual([(m.name, len(tar.extractfile(m).read())) for m in tar], [('big.bin', 4 * runner.BLOCK), ('z.txt', 4)])

    def test_names_that_cannot_travel_are_told_apart_from_the_results(self):
        self.begin(command="echo 1 >good.txt; echo 2 >$'line\\nfeed.txt'; echo 3 >'back\\slash.txt'; echo 4 >secret.txt; chmod 000 secret.txt; mkdir -m 000 shut")
        self.addCleanup(lambda: (self.work / 'shut').chmod(0o755))
        state = self.ended()
        self.assertEqual([r['path'] for r in state['results']], ['good.txt'])
        self.assertEqual(state['leftBehind'], ['back\\slash.txt', 'line\ufffdfeed.txt', 'secret.txt', 'shut/'])
        self.assertEqual(state['leftBehindCount'], 4)
        for n in range(30): (self.work / f'more\\{n}').touch()
        state = self.ask('state', JOB)
        self.assertEqual((len(state['leftBehind']), state['leftBehindCount']), (20, 34))

    def test_the_log_is_read_on_from_an_offset(self):
        self.begin(command="printf 'caf\u00e9'")
        self.ended()
        first = self.ask('state', JOB, '2')
        self.assertEqual((first['log'], first['logNext'], first['logSize']), ('f\u00e9', 5, 5))
        (self.job / 'log.txt').write_bytes(b'x' * (runner.LOG_PIECE - 1) + '\u00e9 end'.encode())
        first = self.ask('state', JOB, '0')
        self.assertEqual((first['logNext'], first['log'][-1]), (runner.LOG_PIECE - 1, 'x'))
        self.assertEqual(self.ask('state', JOB, str(first['logNext']))['log'], '\u00e9 end')

    def test_a_failure_says_what_the_program_said_last(self):
        self.begin(command='echo working; echo "no such codec" >&2; exit 7')
        state = self.ended()
        self.assertEqual((state['status'], state['exitCode']), ('failed', 7))
        self.assertEqual(state['error'], 'The program ended with exit code 7. The last thing it printed: no such codec')

    def test_stop_ends_the_program_and_all_it_started(self):
        self.begin(command='sleep 300 & echo $! >pids; echo $$ >>pids; echo half >half.txt; wait')
        self.until(lambda state: any(r['path'] == 'half.txt' for r in state['results']))
        self.assertIn('still running', self.ask('remove', JOB)['error'])
        self.assertIn('still running', self.ask('receive', JOB, data=packed({'a': b'x'}))['error'])
        self.assertEqual(self.ask('stop', JOB), {'stopping': True})
        state = self.ended()
        self.assertEqual((state['status'], state['error']), ('stopped', None))
        for pid in (self.work / 'pids').read_text().split():
            self.assertFalse(self.lives(int(pid)))
        self.assertTrue(all(r['final'] for r in state['results']))

    def lives(self, pid):
        out = subprocess.run(['/bin/ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True).stdout.strip()
        return bool(out) and not out.startswith('Z')

    def test_a_second_start_starts_nothing(self):
        self.begin(command='echo run >>runs; sleep 300')
        self.addCleanup(self.end)
        self.until(lambda state: state['results'])
        self.assertEqual(self.ask('start', JOB, data=b'{"kind": "command", "command": "echo run >>runs"}\n'), {'started': True})
        self.assertEqual((self.work / 'runs').read_text(), 'run\n')

    def test_a_job_that_ended_is_not_run_again(self):
        self.begin(command='echo run >>runs')
        ended = self.ended()
        self.assertEqual(self.ask('start', JOB, data=b'{"kind": "command", "command": "echo again >>runs"}\n'), {'started': True})
        self.assertEqual(self.run_directly(), 0)
        self.assertEqual((self.work / 'runs').read_text(), 'run\n')
        self.assertEqual(self.ask('state', JOB), ended)

    def run_directly(self):
        return subprocess.run([sys.executable, str(self.script), 'run', JOB], env=self.env, timeout=30).returncode

    def test_two_starts_at_once_run_a_job_once(self):
        self.ask('receive', JOB, data=packed({'in.txt': b'one'}))
        spec = b'{"kind": "command", "command": "echo run >>runs"}\n'
        starts = [subprocess.Popen([sys.executable, str(self.script), 'start', JOB], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=self.env) for _ in range(4)]
        for each in starts: each.stdin.write(spec); each.stdin.close()
        for each in starts:
            self.assertEqual(json.loads(each.stdout.read()), {'started': True})
            each.stdout.close()
            each.wait()
        self.ended()
        time.sleep(1)  # A second supervisor would have taken the lock by now.
        self.assertEqual((self.work / 'runs').read_text(), 'run\n')

    def test_a_stopped_program_has_time_to_finish_its_file(self):
        self.begin({'slow.sh': b"trap 'sleep 1; echo whole >video.txt; exit' TERM; echo up >up; while :; do sleep .1; done"}, command='cd . && /bin/bash slow.sh')
        self.until(lambda state: any(r['path'] == 'up' and r['size'] for r in state['results']))
        asked = time.monotonic()
        self.ask('stop', JOB)
        self.assertEqual(self.ended()['status'], 'stopped')
        self.assertLess(time.monotonic() - asked, runner.STOP_SECONDS - 2)
        self.assertEqual((self.work / 'video.txt').read_text(), 'whole\n')

    # Its child leaves the program's session, as a browser's or a server's helpers do.
    LEAVES = "import os, time\nif os.fork() == 0:\n    os.setsid()\n    open('pid', 'w').write(str(os.getpid()) + ' ')\ntime.sleep(300)\n"

    def leaving(self):
        self.until(lambda state: (self.work / 'pid').exists() and (self.work / 'pid').read_text().endswith(' '))
        return int((self.work / 'pid').read_text())

    def test_stop_reaches_a_child_in_a_session_of_its_own(self):
        self.begin({'leaves.py': self.LEAVES.encode()}, command=f'{sys.executable} leaves.py; true')
        pid = self.leaving()
        self.assertTrue(self.lives(pid))
        self.end()
        self.assertFalse(self.lives(pid))

    def test_remove_reaches_it_too_when_the_supervisor_is_gone(self):
        self.ask('receive', JOB, data=packed({'leaves.py': self.LEAVES.encode()}))
        (self.job / 'spec.json').write_text(json.dumps({'kind': 'command', 'command': f'{sys.executable} leaves.py; true'}))
        supervisor = subprocess.Popen([sys.executable, str(self.script), 'run', JOB], env=self.env)
        pid = self.leaving()
        self.until(lambda state: json.loads((self.job / 'state.json').read_text()).get('program'))
        supervisor.kill()
        supervisor.wait()
        self.assertTrue(self.lives(pid))
        self.assertEqual(self.ask('remove', JOB), {'removed': True})
        self.assertFalse(self.lives(pid))

    def test_a_supervisor_that_fails_ends_its_program(self):
        self.begin(command='echo $$ >pid; exec sleep 300')
        self.until(lambda state: any(r['size'] for r in state['results']))
        pid = int((self.work / 'pid').read_text())
        self.job.chmod(0o500)  # It can't write how far the job is any more.
        self.addCleanup(self.job.chmod, 0o700)
        deadline = time.monotonic() + 10
        while self.lives(pid) and time.monotonic() < deadline: time.sleep(.1)
        self.assertFalse(self.lives(pid))
        self.assertEqual(self.ask('state', JOB)['status'], 'lost')

    def test_folders_marked_read_only_are_removed_and_nothing_a_link_points_to_is_touched(self):
        outside = self.root / 'outside.txt'
        outside.touch()
        outside.chmod(0o444)
        self.begin(command=f'mkdir -p deep/er; touch deep/er/x; ln -s {outside} deep/er/link; ln -s {self.root} deep/up; chmod 555 deep/er deep; chmod 000 deep/er/x')
        self.ended()
        self.assertEqual(self.ask('remove', JOB), {'removed': True})
        self.assertFalse(self.job.exists())
        self.assertEqual(outside.stat().st_mode & 0o777, 0o444)

    def test_files_a_power_cut_left_empty_do_not_block_a_job(self):
        self.begin(command='echo $PWD')
        self.ended()
        for content in (b'', b'\0' * 40):
            (self.job / 'state.json').write_bytes(content)
            (self.job / 'received.json').write_bytes(content)
            (self.root / 'jobs/programs.json').write_bytes(content)
            self.assertEqual(self.ask('state', JOB)['status'], 'none')
            self.assertEqual(self.ask('look')['programs']['blender'], '5.2.4')
        self.assertEqual(self.ask('receive', JOB, data=packed({'a': b'x'}))['files'], 1)
        (self.job / 'state.json').write_bytes(b'')
        self.assertEqual(self.ask('remove', JOB), {'removed': True})

    def test_asking_twice_at_once_does_not_look_like_a_supervisor(self):
        self.job.mkdir(parents=True)
        with runner.hold(self.job, shared=True):
            self.assertFalse(runner.alive(self.job))
        with runner.hold(self.job):
            self.assertTrue(runner.alive(self.job))

    def test_a_job_whose_supervisor_is_gone_is_lost(self):
        self.ask('receive', JOB, data=packed({'in.txt': b'one'}))
        (self.job / 'spec.json').write_text(json.dumps({'kind': 'command', 'command': 'echo $$ >pid; exec sleep 300'}))
        supervisor = subprocess.Popen([sys.executable, str(self.script), 'run', JOB], env=self.env)
        self.until(lambda state: (json.loads((self.job / 'state.json').read_text()).get('program') and any(r['size'] for r in state['results'])))
        self.assertEqual(self.ask('state', JOB)['status'], 'running')
        supervisor.kill()
        supervisor.wait()
        state = self.ask('state', JOB)
        self.assertEqual(state['status'], 'lost')
        self.assertIn('no longer running', state['error'])
        pid = int((self.work / 'pid').read_text())
        self.assertTrue(self.lives(pid))
        self.assertEqual(self.ask('remove', JOB), {'removed': True})
        self.assertFalse(self.lives(pid))

    def test_a_picture_is_final_once_it_settles_and_anything_else_at_the_end(self):
        self.begin(command='touch new.png video.mp4; touch -t 202001010000 old.png old.mp4; sleep 300')
        self.addCleanup(self.end)
        state = self.until(lambda state: len(state['results']) == 4 and any(r['path'] == 'old.mp4' and r['mtime'] < 1.6e9 for r in state['results']))
        self.assertEqual({r['path']: r['final'] for r in state['results']}, {'new.png': False, 'old.mp4': False, 'old.png': True, 'video.mp4': False})

    def test_look(self):
        found = self.ask('look')
        self.assertEqual(found['programs']['blender'], '5.2.4')
        self.assertEqual(found['runner'], hashlib.sha256(self.script.read_bytes()).hexdigest())
        self.assertEqual((found['jobs'], found['idleSeconds'], found['cores']), ([], None, os.cpu_count()))
        self.assertGreater(found['memory']['totalGiB'], found['memory']['availableGiB'])
        self.assertGreater(found['disk']['totalGiB'], found['disk']['freeGiB'])
        self.assertTrue(0 <= found['load'] <= 100)
        self.assertNotIn('no-such-program', self.ask('look', 'no-such-program')['programs'])

    # ---------- Blender ----------

    def render(self, scene='5.2.4|CYCLES|image||1|3', frames='', output='', **spec):
        self.begin({'shots/tower.blend': scene.encode()}, kind='blender', blender={'file': 'shots/tower.blend', 'frames': frames, 'output': output}, **spec)
        return self.ended()

    def test_blender_renders_the_scenes_frames(self):
        state = self.render()
        self.assertEqual((state['status'], state['error']), ('done', None))
        self.assertEqual([r['path'] for r in state['results']], [f'renders/tower/000{n}.png' for n in (1, 2, 3)])
        self.assertEqual(state['progress'], {'done': 3, 'total': 3, 'unit': 'frames', 'fraction': 1})
        self.assertIn('Cycles on RTX 5090 (CUDA)', state['log'])
        self.assertIn('[deck] Sample 4/8\n', state['log'])

    def test_blender_skips_the_frames_the_head_has(self):
        state = self.render(frames='1,4-6', output='out/', done=['out/0001.png', 'out/0005.png', 'other/0004.png'])
        self.assertEqual([r['path'] for r in state['results']], ['out/0004.png', 'out/0006.png'])
        self.assertEqual([line for line in (self.job / 'noted').read_text().splitlines() if line.startswith('set')], ['set 1', 'set 4', 'set 5', 'set 6'])
        state = self.render(done=[f'renders/tower/000{n}.png' for n in (1, 2, 3)])
        self.assertEqual((state['status'], state['results'], state['progress']['fraction']), ('done', [], 1))

    def drawn(self):
        return [line for line in (self.job / 'noted').read_text().splitlines() if line.startswith('drew')]

    def test_the_scenes_own_range_stays_so_that_a_simulation_goes_on(self):
        self.render(frames='2-3')
        self.assertEqual(self.drawn(), ['drew 2-2 of 1-3 on GPU', 'drew 3-3 of 1-3 on GPU'])
        self.assertEqual([r['path'] for r in self.render('4.2.0|CYCLES|image||1|2|old')['results']], ['renders/tower/0001.png', 'renders/tower/0002.png'])
        self.assertEqual(self.drawn(), ['drew a still of 1-2 on GPU'] * 2)

    def test_what_the_compositor_writes_belongs_to_its_frame(self):
        for has in ('passes', 'passes old'):
            state = self.render('4.2.0|CYCLES|image||1|2|' + has)
            self.assertEqual([r['path'] for r in state['results']], ['passes/depth0001.exr', 'renders/tower/0001.png', 'passes/depth0002.exr', 'renders/tower/0002.png'])

    def test_only_whole_frames_are_final(self):
        self.begin({'shots/tower.blend': b'5.2.4|CYCLES|image||1|3|passes stuck2'}, kind='blender', blender={'file': 'shots/tower.blend', 'frames': '', 'output': ''})
        self.until(lambda state: 'stuck' in (self.job / 'noted').read_text() if (self.job / 'noted').exists() else False)
        whole = {'passes/depth0001.exr': True, 'renders/tower/0001.png': True, 'passes/depth0002.exr': False, 'renders/tower/0002.png': False}
        self.assertEqual({r['path']: r['final'] for r in self.ask('state', JOB)['results']}, whole)
        (self.work / 'passes/depth0001.exr').write_text('written over by a later frame')
        self.assertFalse(next(r['final'] for r in self.ask('state', JOB)['results'] if r['path'] == 'passes/depth0001.exr'))
        self.end()
        self.assertEqual({r['path']: r['final'] for r in self.ask('state', JOB)['results']}, {**whole, 'passes/depth0001.exr': False})

    def test_a_frame_that_was_sent_along_is_rendered_again(self):
        self.begin({'tower.blend': b'5.2.4|CYCLES|image||1|1', 'renders/tower/0001.png': b'an old picture'}, kind='blender', blender={'file': 'tower.blend', 'frames': '', 'output': ''})
        self.assertEqual([(r['path'], r['size']) for r in self.ended()['results']], [('renders/tower/0001.png', 7)])

    def test_names_blender_would_read_as_patterns(self):
        for name, movie, written in (('shot {v2}', 'image', 'renders/shot {v2}/0001.png'), ('shot {v2} #1', 'movie', 'renders/shot {v2} #1/shot {v2} _1-0001-0001.mp4')):
            self.begin({name + '.blend': f'5.2.4|CYCLES|{movie}||1|1'.encode()}, kind='blender', blender={'file': name + '.blend', 'frames': '', 'output': ''})
            state = self.ended()
            self.assertEqual((state['error'], [r['path'] for r in state['results']]), (None, [written]))

    def test_the_output_goes_to_the_folder_that_was_sent_whatever_its_capitals(self):
        self.begin({'shots/tower.blend': b'5.2.4|CYCLES|image||1|2|stuck2'}, kind='blender', blender={'file': 'shots/tower.blend', 'frames': '', 'output': 'Shots/Out'})
        self.addCleanup(self.end)
        state = self.until(lambda state: len(state['results']) == 2)
        self.assertEqual([(r['path'], r['final']) for r in state['results']], [('shots/Out/0002.png', False), ('shots/Out/0001.png', True)])

    def test_an_output_folder_that_is_never_copied_back_is_refused(self):
        state = self.render(output='renders/target')
        self.assertEqual((state['status'], state['results']), ('failed', []))
        self.assertIn('Nothing in a folder called target is copied back', state['error'])
        self.assertFalse((self.job / 'noted').exists())

    def test_blender_without_a_card(self):
        self.assertIn('Cycles on the processor.', self.render(card='none')['log'])

    def test_open_shading_language_stays_on_the_processor_unless_optix_runs_it(self):
        self.assertIn('Cycles on the processor: only OptiX', self.render('5.2.4|CYCLES|image||1|1|osl')['log'])
        self.assertEqual(self.drawn(), ['drew 1-1 of 1-1 on CPU'])
        self.assertIn('Cycles on RTX 5090 (OPTIX)', self.render('5.2.4|CYCLES|image||1|1|osl optix')['log'])
        self.assertEqual(self.drawn(), ['drew 1-1 of 1-1 on GPU'])

    def test_a_library_that_is_found_again_is_loaded_with_the_files_it_uses(self):
        files = {'tower.blend': b'5.2.4|CYCLES|image|/Users/owner/tree.blend|1|1', 'lib/tree.blend': b'', 'tex/bark.png': b''}
        self.begin(files, kind='blender', blender={'file': 'tower.blend', 'frames': '', 'output': ''})
        self.assertEqual(self.ended()['error'], None)
        self.assertEqual((self.job / 'noted').read_text().count('reloaded lib/tree.blend\n'), 1)
        del files['tex/bark.png']
        self.begin(files, kind='blender', blender={'file': 'tower.blend', 'frames': '', 'output': ''})
        self.assertIn('not in the folder that was sent: bark.png.', self.ended()['error'])

    def test_a_missing_file_with_several_of_its_name_is_not_guessed(self):
        files = {'tower.blend': b'5.2.4|CYCLES|image|/Users/owner/wood/diffuse.png|1|1', 'wood/diffuse.png': b'brown', 'metal/diffuse.png': b'grey'}
        self.begin(files, kind='blender', blender={'file': 'tower.blend', 'frames': '', 'output': ''})
        state = self.ended()
        self.assertEqual((state['status'], state['results']), ('failed', []))
        self.assertIn('has 2 different files of that name', state['error'])
        self.begin({**files, 'metal/diffuse.png': b'brown'}, kind='blender', blender={'file': 'tower.blend', 'frames': '', 'output': ''})
        self.assertEqual(self.ended()['status'], 'done')

    def test_blender_stops_at_missing_files_with_their_names(self):
        state = self.render('5.2.4|CYCLES|image|/Users/owner/wood.png,/x/cache_fluid,C:\\art\\brick.png,<builtin>|1|3')
        self.assertEqual((state['status'], state['results']), ('failed', []))
        self.assertTrue(state['error'].startswith('2 files the scene uses are not in the folder that was sent: wood.png, brick.png. '), state['error'])
        self.assertEqual((self.job / 'noted').read_text(), f'searched {self.work}/\n')

    def test_blender_refuses_a_file_newer_than_itself(self):
        self.assertIn('saved in Blender 6.0', self.render('6.0.1|CYCLES|image||1|3')['error'])

    def test_a_scene_that_writes_a_video_is_one_range(self):
        state = self.render('5.2.4|CYCLES|movie||1|3', frames='2-5')
        self.assertEqual([(r['path'], r['final']) for r in state['results']], [('renders/tower/tower-0002-0005.mp4', True)])
        self.assertIn('one range of frames', self.render('5.2.4|CYCLES|movie||1|3', frames='1,5')['error'])

    def test_a_blender_job_that_cannot_begin(self):
        self.begin(kind='blender', blender={'file': 'tower.blend', 'frames': '', 'output': ''})
        self.assertIn('not among the files', self.ended()['error'])
        self.assertIn('Write the frames as', self.render(frames='9-1')['error'])
        self.assertIn('does not stay inside', self.render(output='../out')['error'])


if __name__ == '__main__':
    unittest.main()
