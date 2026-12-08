"""Exercise the Linux parallel harness without .NET or a real gateway."""
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import run_http_regressions as runner


class ParallelHarness(unittest.TestCase):
    def test_runs_every_suite_concurrently_even_when_one_fails(self):
        lock = threading.Lock()
        barrier = threading.Barrier(3, timeout=5)
        seen = []
        active = peak = 0
        def fake(exe, script, timeout, stop):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(active, peak)
                seen.append(script.name)
            if script.name in ('first.py', 'second.py', 'third.py'):
                barrier.wait()
            with lock:
                active -= 1
            return runner.Result(script.name, int(script.name == 'first.py'), 0.1, 'fixture output')
        names = ('first.py', 'second.py', 'third.py', 'fourth.py')
        with patch.object(runner, 'run_one', side_effect=fake):
            logs = []
            results = runner.run_all(Path('gateway'), [(Path(n), 10) for n in names], 3, threading.Event(), logs.append)
        self.assertCountEqual(seen, names)
        self.assertEqual(peak, 3)
        self.assertEqual([r.name for r in results if r.code], ['first.py'])
        self.assertEqual(len(logs), len(names))
        self.assertTrue(any('FAIL first.py' in log for log in logs))

    def test_real_processes_have_private_publish_copies_and_report_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            publish = root / 'publish'; publish.mkdir()
            exe = publish / 'gateway'; exe.write_text('original executable')
            marker = publish / '.release-version'; marker.write_text('original marker')
            scripts = []
            for i in range(3):
                script = root / f'fixture{i}.py'
                script.write_text('''from pathlib import Path
import sys, time
exe = Path(sys.argv[1])
marker = exe.parent / '.release-version'
assert marker.read_text() == 'original marker'
marker.write_text(str(__file__))
time.sleep(.1)
assert marker.read_text() == str(__file__)
print('private fixture output')
''' + f'raise SystemExit({int(i==1)})\n')
                scripts.append((script, 10))
            logs = []
            results = runner.run_all(exe, scripts, 3, threading.Event(), logs.append)
            self.assertEqual(marker.read_text(), 'original marker')
            self.assertEqual(exe.read_text(), 'original executable')
            self.assertEqual([r.name for r in results if r.code], ['fixture1.py'])
            self.assertTrue(all('private fixture output' in r.log for r in results))

    def test_timeout_and_cancelled_dispatch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); publish = root / 'publish'; publish.mkdir()
            exe = publish / 'gateway'; exe.touch()
            script = root / 'hang.py'; script.write_text('import time\ntime.sleep(30)\n')
            stop = threading.Event()
            result = runner.run_one(exe, script, .2, stop)
            self.assertEqual(result.code, 124)
            self.assertIn('Timed out', result.log)
            stop.set()
            self.assertEqual(runner.run_one(exe, script, 30, stop).code, 130)


if __name__ == '__main__':
    unittest.main(verbosity=2)
