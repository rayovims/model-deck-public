"""The Mac helper's GPU readings: a mean between two samples of counters, and a reader that can only fail alone.

IOReport and the system controller are the outside here, so they answer with what two Macs were recorded to say."""
import contextlib
import copy
import io
import json
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

import support  # noqa: F401  (the run's process guard: tests/support.py)
import deck_mac
import mac_gpu
import mac_memory

# Read about 3 seconds apart under macOS 27 on a Mac Studio M5 Ultra and a Mac Studio M3 Ultra, both with their GPU in use.
M5 = [(220862.141, {'GPU Energy': (2259657871208057, 'nJ'),
                    'GPUPH': {'OFF': 2856701745854, 'P1': 205805616978, 'P2': 66469254300, 'P3': 1087894478715, 'P4': 63290786347,
                              'P5': 68222741512, 'P6': 84859413131, 'P7': 93311817589, 'P8': 96269512847, 'P9': 95866710708,
                              'P10': 87278463883, 'P11': 80313529757, 'P12': 56297303153, 'P13': 357811347137, 'P14': 0, 'P15': 0}}),
      (220865.147, {'GPU Energy': (2259705814581721, 'nJ'),
                    'GPUPH': {'OFF': 2856731519921, 'P1': 205807278206, 'P2': 66469254300, 'P3': 1087894532489, 'P4': 63291463087,
                              'P5': 68225074482, 'P6': 84862358153, 'P7': 93313241293, 'P8': 96274068418, 'P9': 95870947935,
                              'P10': 87282423186, 'P11': 80318944583, 'P12': 56302630972, 'P13': 357821153551, 'P14': 0, 'P15': 0}})]
M3 = [(220864.224, {'GPU Energy': (273894636438881, 'nJ'),
                    'GPUPH': {'OFF': 5111473965308, 'P1': 2248771391, 'P2': 0, 'P3': 55804764611, 'P4': 0, 'P5': 258463523, 'P6': 0,
                              'P7': 232818770, 'P8': 0, 'P9': 248543298, 'P10': 0, 'P11': 368469466, 'P12': 0, 'P13': 129851824210,
                              'P14': 0, 'P15': 0}}),
      (220867.235, {'GPU Energy': (273937613863754, 'nJ'),
                    'GPUPH': {'OFF': 5111484463996, 'P1': 2249189348, 'P2': 0, 'P3': 55804764611, 'P4': 0, 'P5': 258463523, 'P6': 0,
                              'P7': 232818770, 'P8': 0, 'P9': 248543298, 'P10': 0, 'P11': 368469466, 'P12': 0, 'P13': 129913180868,
                              'P14': 0, 'P15': 0}})]
UNREADABLE = -2**63  # What IOReport answers for a counter it cannot read.


def after(sample, seconds, joules, busy):
    """A recorded sample as it would read some seconds later, with the GPU busy for that share of them."""
    at, rows = copy.deepcopy(sample)
    ticks = round(seconds * 24_000_000)
    rows['GPU Energy'] = (rows['GPU Energy'][0] + round(joules * 1e9), 'nJ')
    rows['GPUPH']['P13'] += round(ticks * busy)
    rows['GPUPH']['OFF'] += ticks - round(ticks * busy)
    return at + seconds, rows


class Clock:
    def __init__(self):
        self.now, self.slept = 0.0, []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(round(seconds, 3))


class MeanTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.last = Path(folder.name) / 'mac_gpu.json'

    def call(self, *samples):
        """One call of the reader while IOReport answers with these samples, in order: what it reports and how long it waited."""
        clock, answers = Clock(), list(samples)

        class Recorded:
            def read(self):
                clock.now, rows = answers.pop(0)
                return rows

        with patch.object(mac_gpu, 'LAST', self.last), patch.object(mac_gpu, 'time', clock), patch.object(mac_gpu, 'IOReport', Recorded):
            values = mac_gpu.power_and_use()
        self.assertEqual(answers, [], 'every recorded sample is read')
        return values, clock.slept

    def test_the_mean_covers_everything_since_the_last_call_without_waiting(self):
        for name, (first, second), expected in (('M5 Ultra', M5, {'powerWatts': 15.9, 'gpuUtilization': 58.7}),
                                                ('M3 Ultra', M3, {'powerWatts': 14.3, 'gpuUtilization': 85.5})):
            with self.subTest(name):
                self.last.unlink(missing_ok=True)
                values, slept = self.call(first, after(first, 0.25, 5, 0.5))
                self.assertEqual((values, slept), ({'powerWatts': 20.0, 'gpuUtilization': 50.0}, [0.25]), 'the first call measures itself')
                self.call(after(first, -10, 0, 0), first)
                self.assertEqual(self.call(second), (expected, []))

    def test_a_kept_sample_that_cannot_start_a_mean_is_replaced_by_a_short_measurement(self):
        now = M3[1]
        kept = {'at': now[0] - 5, 'joules': 273937.0, 'ticks': 5300000000000, 'running': 180000000000}
        for name, text in {'nothing kept': None,
                           'too old': json.dumps({**kept, 'at': now[0] - 60.5}),
                           'from before a restart': json.dumps({**kept, 'at': now[0] + 90000}),
                           'the energy counter went backwards': json.dumps({**kept, 'joules': 273937.7}),
                           'the clock of the states went backwards': json.dumps({**kept, 'ticks': 9300000000000}),
                           'other counters than now': json.dumps({'at': now[0] - 5, 'joules': 273937.0}),
                           'cut short': '{"at": 2208',
                           'another shape': '[1, 2]',
                           'text for a number': json.dumps({**kept, 'joules': '273937'})}.items():
            with self.subTest(name):
                self.last.unlink(missing_ok=True)
                if text is not None: self.last.write_text(text)
                values, slept = self.call(now, after(now, 0.25, 30, 1))
                self.assertEqual((values, slept), ({'powerWatts': 120.0, 'gpuUtilization': 100.0}, [0.25]))
                self.assertEqual(self.call(after(now, 3.25, 60, 1))[0], {'powerWatts': 10.0, 'gpuUtilization': 100.0}, 'and the next call starts there')
        self.last.write_text(json.dumps({**kept, 'at': now[0] - 59}))
        self.assertEqual(self.call(now)[1], [], 'a sample up to a minute old still counts')

    def test_a_call_right_after_another_waits_instead_of_dividing_by_an_instant(self):
        self.call(M5[0], after(M5[0], 0.25, 5, 0.5))
        just_after = after(M5[0], 0.26, 5.2, 0.5)
        values, slept = self.call(just_after, after(M5[0], 0.5, 15, 1))
        self.assertEqual(slept, [0.24])
        self.assertEqual(values['powerWatts'], 40.0)

    def test_energy_is_read_in_the_unit_its_channel_names(self):
        for unit, per_joule in (('mJ', 10**3), ('uJ', 10**6), ('nJ', 10**9)):
            with self.subTest(unit):
                self.last.unlink(missing_ok=True)
                (at, first), (later, second) = copy.deepcopy(M3[0]), after(M3[0], 0.25, 0, 0.5)
                first['GPU Energy'], second['GPU Energy'] = (7000 * per_joule, unit), (7010 * per_joule, unit)
                self.assertEqual(self.call((at, first), (later, second))[0], {'powerWatts': 40.0, 'gpuUtilization': 50.0})
        first['GPU Energy'], second['GPU Energy'] = (7000, 'kWh'), (7010, 'kWh')
        self.last.unlink()
        self.assertEqual(self.call((at, first), (later, second))[0], {'gpuUtilization': 50.0}, 'an unknown unit is not guessed')

    def test_a_channel_that_is_missing_or_unreadable_leaves_out_only_its_own_figure(self):
        first, second = M3[0], after(M3[0], 0.25, 10, 0.5)

        def without(change):
            pair = copy.deepcopy([first, second])
            for _, rows in pair: change(rows)
            self.last.unlink(missing_ok=True)
            return self.call(*pair)[0]

        self.assertEqual(without(lambda rows: rows.pop('GPU Energy')), {'gpuUtilization': 50.0})
        self.assertEqual(without(lambda rows: rows.pop('GPUPH')), {'powerWatts': 40.0})
        self.assertEqual(without(lambda rows: rows['GPUPH'].pop('OFF')), {'powerWatts': 40.0}, 'without an idle state, use is unknown and not 100%')
        unreadable = (first[0], {**first[1], 'GPU Energy': (UNREADABLE, 'nJ')})
        self.last.unlink()
        self.assertEqual(self.call(unreadable, second)[0], {'gpuUtilization': 50.0}, 'a counter that becomes readable did not just use all it shows')

    def test_an_energy_counter_that_stands_still_is_not_zero_watts(self):
        self.assertEqual(self.call(M3[0], after(M3[0], 0.25, 0, 0.9))[0], {'gpuUtilization': 90.0}, 'the GPU ran, so its counter is frozen')
        self.last.unlink()
        self.assertEqual(self.call(M3[0], after(M3[0], 0.25, 0, 0))[0], {'powerWatts': 0.0, 'gpuUtilization': 0.0}, 'the GPU was off')

    def test_a_folder_that_cannot_be_written_still_gives_a_reading(self):
        self.last = self.last.parent / 'gone' / 'mac_gpu.json'
        with contextlib.redirect_stderr(io.StringIO()) as said:
            values, slept = self.call(M5[0], after(M5[0], 0.25, 5, 0.5))
        self.assertEqual((values, slept), ({'powerWatts': 20.0, 'gpuUtilization': 50.0}, [0.25]))
        self.assertIn('was not kept', said.getvalue())

    def test_calls_at_the_same_time_all_answer_and_leave_one_whole_sample(self):
        folder = self.last.parent
        (folder / 'call.py').write_text(
            'import sys, time\n'
            f'sys.path.insert(0, {str(Path(mac_gpu.__file__).parent)!r})\n'
            'import mac_gpu\n'
            'from pathlib import Path\n'
            'class Steady:\n'  # 50 W and half busy, by the clock every process on a machine shares.
            '    def read(self):\n'
            '        ticks = round(time.monotonic() * 24_000_000)\n'
            "        return {'GPU Energy': (round(time.monotonic() * 50e9), 'nJ'), 'GPUPH': {'OFF': ticks // 2, 'P13': ticks - ticks // 2}}\n"
            "mac_gpu.LAST, mac_gpu.IOReport = Path(sys.argv[1]), Steady\n"
            "mac_gpu.temperature = lambda: {'temperature': 56.1}\n"
            'mac_gpu.main()\n')
        for _ in range(3):
            calls = [subprocess.Popen([sys.executable, str(folder / 'call.py'), str(self.last)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                     for _ in range(8)]
            for call in calls:
                out, err = call.communicate(timeout=30)
                power, warmth = map(json.loads, out.splitlines())
                self.assertAlmostEqual(power['powerWatts'], 50, delta=1)
                self.assertAlmostEqual(power['gpuUtilization'], 50, delta=1)
                self.assertEqual((warmth, err), ({'temperature': 56.1}, ''))
            self.assertEqual(sorted(json.loads(self.last.read_text())), ['at', 'joules', 'running', 'ticks'])
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ['call.py', 'mac_gpu.json'])

    def test_a_missing_library_costs_only_the_readings_that_need_it(self):
        def lines(**missing):
            with patch.multiple(mac_gpu, LAST=self.last, **missing), contextlib.redirect_stdout(io.StringIO()) as out, \
                 contextlib.redirect_stderr(io.StringIO()) as said:
                mac_gpu.main()
            return [json.loads(line) for line in out.getvalue().splitlines()], said.getvalue()

        gone = '/nonexistent/library.dylib'
        answered, said = lines(IOREPORT=gone, temperature=lambda: {'temperature': 56.1})
        self.assertEqual(answered, [{'temperature': 56.1}])
        self.assertIn('power_and_use', said)
        answered, said = lines(IOKIT=gone, power_and_use=lambda: {'powerWatts': 14.3})
        self.assertEqual(answered, [{'powerWatts': 14.3}])
        self.assertIn('temperature', said)


class TelemetryTests(unittest.TestCase):
    """The memory reading decides whether a model may load, so nothing the GPU reader does may cost it."""
    MEMORY = {'online': True, 'memoryTotalGiB': 256.0, 'memoryAvailableGiB': 163.4}

    def telemetry(self, reader, seconds=10):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'mac_gpu.py'
            if reader is not None: path.write_text(reader)
            with patch.object(mac_memory, 'GPU_READER', path), patch.object(mac_memory, 'GPU_SECONDS', seconds), \
                 patch.object(mac_memory, 'available_gib', return_value=163.41), \
                 patch.object(mac_memory.subprocess, 'check_output', return_value='274877906944\n'):
                return mac_memory.telemetry()

    def test_the_gpu_figures_join_the_memory_in_one_answer(self):
        reader = 'print(\'{"powerWatts": 14.3, "gpuUtilization": 85.5}\')\nprint(\'{"temperature": 56.1}\')\n'
        expected = {**self.MEMORY, 'powerWatts': 14.3, 'gpuUtilization': 85.5, 'temperature': 56.1}
        self.assertEqual(self.telemetry(reader), expected)
        with patch.object(deck_mac, 'telemetry', lambda: self.telemetry(reader)), patch.object(deck_mac, 'stopped_runtimes', return_value=[]), \
             patch.object(sys, 'argv', ['deck_mac.py', 'telemetry']), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(deck_mac.main(), 0)
        self.assertEqual(json.loads(out.getvalue()), {**expected, 'stoppedRuntimes': []})

    def test_a_reader_that_crashes_leaves_the_memory_and_what_it_had_read(self):
        crash = 'import os, signal\nprint(\'{"powerWatts": 14.3}\', flush=True)\nos.kill(os.getpid(), signal.SIGKILL)\n'
        self.assertEqual(self.telemetry(crash), {**self.MEMORY, 'powerWatts': 14.3})

    def test_a_reader_that_hangs_is_stopped_and_leaves_the_memory_and_what_it_had_read(self):
        hang = 'import time\nprint(\'{"powerWatts": 14.3}\', flush=True)\ntime.sleep(60)\n'
        started = time.monotonic()
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', ResourceWarning)  # The stopped reader is not waited for, on purpose.
            self.assertEqual(self.telemetry(hang, seconds=1), {**self.MEMORY, 'powerWatts': 14.3})
        self.assertLess(time.monotonic() - started, 10)

    def test_a_reader_that_is_absent_or_prints_something_else_leaves_the_memory(self):
        self.assertEqual(self.telemetry(None), self.MEMORY)
        self.assertEqual(self.telemetry('print("dyld: warning")\n'), self.MEMORY)

    def test_a_reader_cannot_replace_the_memory_reading(self):
        self.assertEqual(self.telemetry('print(\'{"online": false, "memoryAvailableGiB": 900}\')\n'), self.MEMORY)


if __name__ == '__main__':
    unittest.main()
