"""
Tests for skyway_watchdog: it measures spending without counting the
projected walltime cost twice, acts only at the stop threshold, stops rather
than terminates by default, honours --confirm/--instance/--dry-run, and
closes the session's ledger row with the actual cost.

All against a temporary PKL and a fake cloud; nothing touches a real account.
"""
import importlib.machinery
import importlib.util
import logging
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import pandas as pd

from skyway.cloud.core import Cloud, USAGE_COLUMNS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_loader = importlib.machinery.SourceFileLoader('skyway_watchdog', os.path.join(ROOT, 'skyway_watchdog'))
_spec = importlib.util.spec_from_loader('skyway_watchdog', _loader)
watchdog = importlib.util.module_from_spec(_spec)
_loader.exec_module(watchdog)

FMT = '%Y-%m-%dT%H:%M:%S.%f%z'
PRICE = 1.0  # $/hr


class FakeInstance:
    def __init__(self, name, iid):
        self.name, self.id = name, iid
        self.stopped = self.terminated = False


class FakeAccount(Cloud):
    """Spending comes from the real Cloud.get_spending over a temp PKL."""

    def __init__(self, pkl, budget, instances, starts):
        super().__init__({}, {})
        self.usage_history = pkl
        self.users = {'alice': {'budget': budget}}
        self.account = {'protected_nodes': []}
        self.instances = instances
        self.starts = starts

    def get_budget(self, user_name=None, verbose=True):
        return self.users[user_name]['budget']

    def get_warning_threshold(self):
        return 0.90

    def get_cost_and_usage_from_db(self, user_name):
        df = pd.read_pickle(self.usage_history)
        cost = df.loc[df['User'] == user_name].astype({'Cost': float})['Cost'].sum()
        return cost, self.users[user_name]['budget'] - cost

    def get_running_sessions(self, user_name):
        now = datetime.now(timezone.utc)
        return [{'id': i.id, 'start': self.starts[i.id],
                 'cost': (now - self.starts[i.id]).total_seconds() / 3600 * PRICE, 'row': []}
                for i in self.instances if not (i.stopped or i.terminated)]

    def get_instance_user_name(self, instance):
        return 'alice'

    def get_unit_price_instance(self, instance):
        return PRICE


class WatchdogTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pkl = os.path.join(self.tmp.name, 'usage.pkl')
        now = datetime.now(timezone.utc)
        self.start_a = now - timedelta(hours=10)
        self.start_b = now - timedelta(hours=10)
        # finished history $70; two running sessions each projected to $20
        # (10 h spent so far, 10 h reserved).  Spent = 70 + 10 + 10 = 90.
        rows = [
            ['alice', 'a', 'g2', self.start_a.strftime(FMT), (now + timedelta(hours=10)).strftime(FMT), 20.0, 0.0],
            ['alice', 'b', 'g2', self.start_b.strftime(FMT), (now + timedelta(hours=10)).strftime(FMT), 20.0, 0.0],
            ['alice', 'old', 'g2', '2026-01-01T00:00:00.000000+0000', '2026-01-02T00:00:00.000000+0000', 70.0, 30.0],
        ]
        pd.DataFrame(rows, columns=USAGE_COLUMNS).to_pickle(self.pkl)
        self.a, self.b = FakeInstance('node-a', 'a'), FakeInstance('node-b', 'b')
        self.account = FakeAccount(self.pkl, 100.0, [self.a, self.b],
                                   {'a': self.start_a, 'b': self.start_b})

    def tearDown(self):
        self.tmp.cleanup()

    def run_watchdog(self, **kw):
        def iter_running(account, vendor):
            for i in account.instances:
                if not (i.stopped or i.terminated):
                    yield i, i.name, i.id, 'g2', account.starts[i.id]
        with mock.patch.object(watchdog, '_make_account', return_value=self.account), \
             mock.patch.object(watchdog, '_iter_running', side_effect=iter_running), \
             mock.patch.object(watchdog, '_stop', side_effect=lambda acc, v, inst, n: setattr(inst, 'stopped', True)), \
             mock.patch.object(watchdog, '_terminate', side_effect=lambda acc, v, inst, n: setattr(inst, 'terminated', True)):
            watchdog.check_account('acct', 'gcp', logger=logging.getLogger('test'), **kw)

    def test_projection_not_double_counted(self):
        # spent is 90%; recorded + live would be 130% and trip a 1.0 threshold
        self.run_watchdog(stop_threshold=1.0)
        self.assertFalse(self.a.stopped or self.b.stopped)

    def test_below_stop_threshold_only_warns(self):
        self.run_watchdog(stop_threshold=0.98)
        self.assertFalse(self.a.stopped or self.b.stopped)

    def test_stops_at_threshold_and_closes_rows(self):
        self.run_watchdog(stop_threshold=0.85)
        self.assertTrue(self.a.stopped and self.b.stopped)
        self.assertFalse(self.a.terminated or self.b.terminated)
        df = pd.read_pickle(self.pkl)
        self.assertEqual(len(df), 3)  # closed in place, no new rows
        for iid in ('a', 'b'):
            cost = float(df.loc[df['InstanceID'] == iid, 'Cost'].iloc[0])
            self.assertAlmostEqual(cost, 10.0, places=1)  # actual, not projected $20
            end = pd.to_datetime(df.loc[df['InstanceID'] == iid, 'End'].iloc[0], utc=True)
            self.assertLess(end, pd.Timestamp.now(tz='UTC') + pd.Timedelta(seconds=5))

    def test_terminate_flag(self):
        self.run_watchdog(stop_threshold=0.85, terminate=True)
        self.assertTrue(self.a.terminated and self.b.terminated)

    def test_dry_run_changes_nothing(self):
        before = pd.read_pickle(self.pkl)
        self.run_watchdog(stop_threshold=0.85, dry_run=True)
        self.assertFalse(self.a.stopped or self.b.stopped)
        pd.testing.assert_frame_equal(before, pd.read_pickle(self.pkl))

    def test_instance_filter(self):
        self.run_watchdog(stop_threshold=0.85, only_instances=['node-b'])
        self.assertFalse(self.a.stopped)
        self.assertTrue(self.b.stopped)

    def test_confirm_asks_per_instance(self):
        with mock.patch('sys.stdin') as stdin, \
             mock.patch('builtins.input', side_effect=['n', 'y']) as ask:
            stdin.isatty.return_value = True
            self.run_watchdog(stop_threshold=0.85, confirm=True)
        self.assertEqual(ask.call_count, 2)
        self.assertFalse(self.a.stopped)
        self.assertTrue(self.b.stopped)

    def test_confirm_without_terminal_does_nothing(self):
        with mock.patch('sys.stdin') as stdin:
            stdin.isatty.return_value = False
            self.run_watchdog(stop_threshold=0.85, confirm=True)
        self.assertFalse(self.a.stopped or self.b.stopped)

    def test_session_without_row_gets_one(self):
        c = FakeInstance('node-c', 'c')
        self.account.instances.append(c)
        self.account.starts['c'] = datetime.now(timezone.utc) - timedelta(hours=2)
        self.run_watchdog(stop_threshold=0.85, only_instances=['node-c'])
        df = pd.read_pickle(self.pkl)
        self.assertTrue(c.stopped)
        self.assertAlmostEqual(float(df.loc[df['InstanceID'] == 'c', 'Cost'].iloc[0]), 2.0, places=1)

    def test_user_filter_skips_other_users(self):
        self.run_watchdog(stop_threshold=0.85, only_users=['bob'])
        self.assertFalse(self.a.stopped or self.b.stopped)

    def test_user_filter_acts_on_named_user(self):
        self.run_watchdog(stop_threshold=0.85, only_users=['alice'])
        self.assertTrue(self.a.stopped and self.b.stopped)

    def test_unknown_user_is_reported(self):
        with self.assertLogs('test', level='WARNING') as logs:
            self.run_watchdog(stop_threshold=0.98, only_users=['alcie'])
        self.assertTrue(any('--user alcie is not a user' in m for m in logs.output))

    def test_fractional_percent_threshold(self):
        self.assertAlmostEqual(watchdog._as_fraction(98.5, 1.0), 0.985)
        self.assertAlmostEqual(watchdog._as_fraction(0.985, 1.0), 0.985)

    def test_threshold_as_percentage(self):
        self.assertAlmostEqual(watchdog._as_fraction(98, 1.0), 0.98)
        self.assertAlmostEqual(watchdog._as_fraction('0.98', 1.0), 0.98)
        self.assertEqual(watchdog._as_fraction(None, 1.0), 1.0)


if __name__ == '__main__':
    unittest.main()
