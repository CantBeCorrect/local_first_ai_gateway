"""Run independent published-gateway regressions with bounded parallelism.

Each suite receives a private copy of the exact published binary tree, its own
scratch directory and a separate process group. In particular, operations tests
write a .release-version marker; the original release artifact is never changed.
Linux CI only; individual suites remain directly runnable elsewhere.
"""
import argparse
import concurrent.futures
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass

TEST_DIR = Path(__file__).resolve().parent

# Longest suites first to avoid leaving one slow test at the end of the run.
# Retain the former per-suite timeout limits; no automatic retries.
SUITES = (
    ('voice_dedup_http_regression.py', 180),
    ('eventually_http_regression.py', 300),
    ('gaming_eviction_http_regression.py', 180),
    ('voice_streaming_http_regression.py', 180),
    ('voice_performance_http_regression.py', 180),
    ('v16_integration_http_regression.py', 180),
    ('dynamic_privacy_http_regression.py', 180),
    ('private_chat_http_regression.py', 180),
    ('handover_http_regression.py', 300),
    ('hybrid_regression.py', 300),
    ('deferred_http_regression.py', 300),
    ('voice_calibration_http_regression.py', 180),
    ('allocation_http_regression.py', 180),
    ('cloud_stream_http_regression.py', 180),
    ('management_regression.py', 300),
    ('usage_http_regression.py', 300),
    ('resource_http_regression.py', 180),
    ('history_http_regression.py', 300),
    ('queue_displacement_http_regression.py', 180),
    ('operations_http_regression.py', 300),
    ('model_library_http_regression.py', 300),
    ('power_http_regression.py', 300),
    ('logs_http_regression.py', 180),
    ('http_regression.py', 300),
)


@dataclass(frozen=True)
class Result:
    name: str
    code: int
    seconds: float
    log: str


def kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait()


def run_one(exe, script, timeout, stop):
    started = time.monotonic()
    name = script.name
    if stop.is_set():
        return Result(name, 130, 0, 'Cancelled before dispatch.')
    try:
        with tempfile.TemporaryDirectory(prefix='gateway-http-') as scratch:
            scratch = Path(scratch)
            publish = scratch / 'publish'
            # Never share mutable application files between tests. GNU cp uses
            # copy-on-write where supported, otherwise makes a normal private copy.
            subprocess.run(['cp', '-a', '--reflink=auto', str(exe.parent), str(publish)], check=True)
            private_exe = publish / exe.name
            tmp = scratch / 'tmp'
            tmp.mkdir()
            env = dict(os.environ, TMPDIR=str(tmp), PYTHONUNBUFFERED='1')
            with (scratch / 'suite.log').open('w+b') as log:
                proc = subprocess.Popen([sys.executable, str(script), str(private_exe)],
                    cwd=TEST_DIR.parent, env=env, stdout=log, stderr=subprocess.STDOUT,
                    start_new_session=True)
                deadline = time.monotonic() + timeout
                reason = ''
                try:
                    while True:
                        if stop.is_set():
                            reason = 'Cancelled.'; code = 130; break
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            reason = f'Timed out after {timeout} seconds.'; code = 124; break
                        try:
                            code = proc.wait(timeout=min(remaining, 0.25)); break
                        except subprocess.TimeoutExpired:
                            pass
                finally:
                    # Even a failed fixture can leave behind a gateway child.
                    # Its isolated process group contains no other suite.
                    kill_group(proc)
                log.seek(0)
                output = log.read().decode('utf-8', errors='replace')
                return Result(name, code, time.monotonic()-started, output + ('\n'+reason if reason else ''))
    except Exception as error:
        return Result(name, 1, time.monotonic()-started, f'Fixture launch error: {error!r}')


def run_all(exe, suites, workers, stop, emit=print):
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(run_one, exe, script, timeout, stop): script for script, timeout in suites}
        for future in concurrent.futures.as_completed(futures):
            result = future.result()
            results.append(result)
            status = 'PASS' if result.code == 0 else 'FAIL'
            emit(f'::group::{status} {result.name} ({result.seconds:.1f}s)\n{result.log}\n::endgroup::')
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('gateway', type=Path)
    parser.add_argument('--workers', type=int, default=3, choices=range(1, 5))
    args = parser.parse_args()
    if os.name != 'posix' or not sys.platform.startswith('linux'):
        parser.error('This parallel harness requires Linux; run individual fixtures directly on other platforms.')
    exe = args.gateway.resolve()
    if not exe.is_file() or not os.access(exe, os.X_OK):
        parser.error(f'Published gateway executable is missing or not executable: {exe}')
    suites = [(TEST_DIR / name, timeout) for name, timeout in SUITES]
    if len({script for script, _ in suites}) != len(suites) or any(not script.is_file() for script, _ in suites):
        parser.error('A regression fixture is duplicated or missing.')
    stop = threading.Event()
    def cancel(*_): stop.set()
    signal.signal(signal.SIGTERM, cancel)
    signal.signal(signal.SIGINT, cancel)
    started = time.monotonic()
    print(f'Running {len(suites)} HTTP suites with {args.workers} workers.', flush=True)
    results = run_all(exe, suites, args.workers, stop, lambda s: print(s, flush=True))
    failed = [r for r in results if r.code != 0]
    for r in sorted(results, key=lambda x: x.name):
        print(f'{"PASS" if r.code == 0 else "FAIL"} {r.name}: {r.seconds:.1f}s (exit {r.code})')
    print(f'{len(results)-len(failed)}/{len(results)} passed in {time.monotonic()-started:.1f}s.')
    if failed:
        print('Failed: ' + ', '.join(r.name for r in failed), file=sys.stderr)
    return 130 if stop.is_set() else 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
