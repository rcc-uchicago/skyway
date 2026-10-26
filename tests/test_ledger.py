# Copyright (c) 2019-2026 The University of Chicago.
# Part of skyway, released under the BSD 3-Clause License.

"""
Unit tests for UsageLedger, the lock on the usage-history PKL.
"""
import os
import subprocess
import sys
import tempfile
import unittest

import pandas as pd
from skyway.cloud.core import UsageLedger, USAGE_COLUMNS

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


if __name__ == '__main__':
    unittest.main()
