# Copyright (c) 2019-2026 The University of Chicago.
# Part of skyway, released under the BSD 3-Clause License.

"""
Unit tests for UsageLedger, the lock on the usage-history PKL.
"""
import contextlib
import io
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest

import pandas as pd
from skyway.cloud.core import (UsageLedger, USAGE_COLUMNS, _lock_holder_pid,
                               describe_lock_holder)

# try to take the lock from another process; prints 'free' or 'locked'
_PROBE = """
import fcntl, sys
f = open(sys.argv[1], 'r+b')
try:
    fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    print('free')
except OSError:
    print('locked')
"""

# hold the lock through UsageLedger, say 'held', then wait for stdin to close
_HOLDER = """
import sys
sys.path.insert(0, sys.argv[2])
from skyway.cloud.core import UsageLedger
ledger = UsageLedger(sys.argv[1]).acquire()
print('held', flush=True)
sys.stdin.read()
ledger.release()
"""

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _proc_state(pid):
    with open('/proc/%d/stat' % pid) as fh:
        return fh.read().rsplit(')', 1)[1].split()[0]


class TestUsageLedger(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, 'usage-test.pkl')
        pd.DataFrame([['u', 'id-1', 't', 's', 'e', 1.0, 9.0]],
                     columns=USAGE_COLUMNS).to_pickle(self.path)

    def tearDown(self):
        for name in os.listdir(self.dir):
            os.remove(os.path.join(self.dir, name))
        os.rmdir(self.dir)

    def _probe(self):
        return subprocess.run([sys.executable, '-c', _PROBE, self.path],
                              capture_output=True, text=True).stdout.strip()

    def test_lock_excludes_other_processes_until_released(self):
        ledger = UsageLedger(self.path).acquire()
        self.assertEqual(self._probe(), 'locked')
        ledger.release()
        self.assertEqual(self._probe(), 'free')

    def test_read_and_write_keep_the_lock(self):
        with UsageLedger(self.path) as ledger:
            df = ledger.read()
            df = pd.concat([pd.DataFrame([['u', 'id-2', 't', 's', 'e', 2.0, 7.0]],
                                         columns=USAGE_COLUMNS), df], ignore_index=True)
            ledger.write(df)
            self.assertEqual(self._probe(), 'locked')
        self.assertEqual(list(pd.read_pickle(self.path)['InstanceID']), ['id-2', 'id-1'])

    def test_write_replaces_the_contents(self):
        with UsageLedger(self.path) as ledger:
            ledger.write(ledger.read().iloc[0:0])
        self.assertTrue(pd.read_pickle(self.path).empty)

    def test_missing_file_reads_empty_and_write_creates_it(self):
        os.remove(self.path)
        with UsageLedger(self.path) as ledger:
            self.assertTrue(ledger.read().empty)
            ledger.write(pd.DataFrame([['u', 'id-1', 't', 's', 'e', 1.0, 9.0]],
                                      columns=USAGE_COLUMNS))
        self.assertEqual(len(pd.read_pickle(self.path)), 1)

    # -- Ctrl-Z ------------------------------------------------------------

    def test_ctrl_z_ignored_while_held_and_restored_after(self):
        before = signal.getsignal(signal.SIGTSTP)
        with UsageLedger(self.path):
            self.assertEqual(signal.getsignal(signal.SIGTSTP), signal.SIG_IGN)
        self.assertEqual(signal.getsignal(signal.SIGTSTP), before)

    def test_ctrl_z_restores_a_custom_handler(self):
        handler = lambda signum, frame: None
        old = signal.signal(signal.SIGTSTP, handler)
        try:
            with UsageLedger(self.path):
                pass
            self.assertIs(signal.getsignal(signal.SIGTSTP), handler)
        finally:
            signal.signal(signal.SIGTSTP, old)

    def test_missing_file_leaves_ctrl_z_alone(self):
        os.remove(self.path)
        before = signal.getsignal(signal.SIGTSTP)
        with UsageLedger(self.path):
            self.assertEqual(signal.getsignal(signal.SIGTSTP), before)

    def _start_holder(self, script_name='skyway_holder'):
        script = os.path.join(self.dir, script_name)
        with open(script, 'w') as fh:
            fh.write(_HOLDER)
        p = subprocess.Popen([sys.executable, script, self.path, REPO],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.assertEqual(p.stdout.readline().strip(), 'held')
        return p

    def _stop_holder(self, p):
        p.stdin.close()
        p.wait(timeout=10)
        p.stdout.close()

    def test_holder_process_survives_sigtstp_and_keeps_running(self):
        p = self._start_holder()
        try:
            os.kill(p.pid, signal.SIGTSTP)
            time.sleep(0.3)
            self.assertNotIn(_proc_state(p.pid), ('T', 't'))
        finally:
            self._stop_holder(p)
        self.assertEqual(p.returncode, 0)
        self.assertEqual(self._probe(), 'free')

    # -- who holds the lock --------------------------------------------------

    def test_lock_holder_pid_reports_the_other_process(self):
        p = self._start_holder()
        try:
            with open(self.path, 'rb') as f:
                self.assertEqual(_lock_holder_pid(f), p.pid)
        finally:
            self._stop_holder(p)
        with open(self.path, 'rb') as f:
            self.assertIsNone(_lock_holder_pid(f))

    def test_waiting_message_names_the_holder(self):
        p = self._start_holder()
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                # release the holder shortly after acquire() starts waiting
                import threading
                threading.Timer(0.5, p.stdin.close).start()
                with UsageLedger(self.path):
                    pass
        finally:
            p.wait(timeout=10)
            p.stdout.close()
        text = out.getvalue()
        self.assertIn('Waiting for another launch', text)
        self.assertIn('PID %d' % p.pid, text)
        self.assertIn('skyway_holder', text)
        self.assertIn('Ctrl-C', text)

    def _fake_proc(self, pid, argv, state):
        base = os.path.join(self.dir, 'proc', str(pid))
        os.makedirs(base)
        with open(os.path.join(base, 'cmdline'), 'wb') as fh:
            fh.write(b'\0'.join(a.encode() for a in argv) + b'\0')
        with open(os.path.join(base, 'stat'), 'w') as fh:
            fh.write('%d (python) %s 1 1 1 0 -1' % (pid, state))
        return os.path.join(self.dir, 'proc')

    def _rmtree_proc(self):
        import shutil
        shutil.rmtree(os.path.join(self.dir, 'proc'), ignore_errors=True)

    def test_describe_stopped_skyway_holder(self):
        proc = self._fake_proc(4242, ['python', '/software/x/skyway_batch', 'job.sh'], 'T')
        try:
            line, stopped = describe_lock_holder(4242, proc=proc)
        finally:
            self._rmtree_proc()
        self.assertTrue(stopped)
        self.assertIn('PID 4242', line)
        self.assertIn('skyway_batch job.sh', line)
        self.assertNotIn('/software/x/', line)
        self.assertIn('kill -9 4242', line)

    def test_describe_running_skyway_holder_has_no_kill_hint(self):
        proc = self._fake_proc(4243, ['python', '/s/skyway_interactive', '-c', 'a2'], 'S')
        try:
            line, stopped = describe_lock_holder(4243, proc=proc)
        finally:
            self._rmtree_proc()
        self.assertFalse(stopped)
        self.assertIn('skyway_interactive -c a2', line)
        self.assertNotIn('kill', line)

    def test_describe_unrelated_or_missing_pid_means_another_node(self):
        proc = self._fake_proc(4244, ['/usr/bin/vim', 'notes.txt'], 'T')
        try:
            line, stopped = describe_lock_holder(4244, proc=proc)
            self.assertFalse(stopped)
            self.assertIn('another login node', line)
            line, stopped = describe_lock_holder(99999, proc=proc)
            self.assertIn('another login node', line)
        finally:
            self._rmtree_proc()


if __name__ == '__main__':
    unittest.main()
