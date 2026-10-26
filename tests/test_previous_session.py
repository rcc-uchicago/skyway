# Copyright (c) 2019-2026 The University of Chicago.
# Part of skyway, released under the BSD 3-Clause License.

"""
Unit tests for recording the last session of a stopped instance before it is
restarted or destroyed (Cloud.close_previous_session and its AWS/GCP callers).
Cloud APIs are mocked; the usage history is a temporary PKL file.
"""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pandas as pd

from skyway.cloud.aws import AWS
from skyway.cloud.core import Cloud, is_projected_cost
from skyway.cloud.gcp import GCP

COLUMNS = ['User', 'InstanceID', 'InstanceType', 'Start', 'End', 'Cost', 'Balance']
FMT = '%Y-%m-%dT%H:%M:%S.%f%z'
PRICE = 1.2

# session 2 of instance i-1: started at 10:00 with a 4 h walltime, stopped at 11:30
START = datetime(2026, 10, 1, 10, 0, tzinfo=timezone.utc)
STOP = datetime(2026, 10, 1, 11, 30, tzinfo=timezone.utc)
EARLIER_START = datetime(2026, 9, 30, 8, 0, tzinfo=timezone.utc)


def _row(start, end, cost, iid='i-1'):
    return ['testuser', iid, 'c5.large', start.strftime(FMT), end.strftime(FMT), cost, 0.0]


class StubCloud(Cloud):
    """A Cloud whose session start and stop time are set by the test."""

    def __init__(self, usage_history, session_start=START, stop_time=STOP):
        super().__init__({}, {})
        self.usage_history = usage_history
        self.users = {'testuser': {'budget': 100.0}}
        self._session_start = session_start
        self._stop_time = stop_time

    def get_session_start_time(self, node):
        return self._session_start

    def get_last_stop_time(self, node):
        if isinstance(self._stop_time, Exception):
            raise self._stop_time
        return self._stop_time


class PKLTestCase(unittest.TestCase):

    def setUp(self):
        fd, self.pkl = tempfile.mkstemp(suffix='.pkl')
        os.close(fd)

    def tearDown(self):
        os.remove(self.pkl)

    def write(self, rows):
        pd.DataFrame(rows, columns=COLUMNS).to_pickle(self.pkl)

    def read(self):
        return pd.read_pickle(self.pkl)


class TestIsProjectedCost(unittest.TestCase):

    def test_whole_minutes_are_a_projection(self):
        self.assertTrue(is_projected_cost(4 * PRICE, PRICE))
        self.assertTrue(is_projected_cost(PRICE * 31 / 60, PRICE))

    def test_actual_runtime_is_not(self):
        self.assertFalse(is_projected_cost(PRICE * 5417 / 3600, PRICE))

    def test_unknown_price_or_zero_cost(self):
        self.assertFalse(is_projected_cost(1.0, -1.0))
        self.assertFalse(is_projected_cost(0.0, PRICE))


class TestClosePreviousSession(PKLTestCase):

    def test_projection_is_closed_at_the_stop_time(self):
        self.write([_row(START, START + timedelta(hours=4), 4 * PRICE)])
        self.assertTrue(StubCloud(self.pkl).close_previous_session(None, 'i-1', PRICE, 'node'))
        df = self.read()
        self.assertEqual(pd.to_datetime(df.loc[0, 'End']), STOP)
        self.assertAlmostEqual(df.loc[0, 'Cost'], 1.5 * PRICE)
        self.assertAlmostEqual(df.loc[0, 'Balance'], 100.0 - 1.5 * PRICE)

    def test_only_the_last_session_of_a_restarted_instance_changes(self):
        earlier = _row(EARLIER_START, EARLIER_START + timedelta(hours=1), 2 * PRICE)
        self.write([_row(START, START + timedelta(hours=4), 4 * PRICE), earlier])
        StubCloud(self.pkl).close_previous_session(None, 'i-1', PRICE, 'node')
        df = self.read()
        self.assertAlmostEqual(df.loc[0, 'Cost'], 1.5 * PRICE)
        self.assertEqual(df.loc[1].tolist(), earlier)

    def test_row_closed_by_skyway_stop_is_left_alone(self):
        closed = _row(START, STOP - timedelta(seconds=17), PRICE * 5383 / 3600)
        self.write([closed])
        self.assertFalse(StubCloud(self.pkl).close_previous_session(None, 'i-1', PRICE, 'node'))
        self.assertEqual(self.read().loc[0].tolist(), closed)

    def test_session_without_a_row_does_not_touch_older_rows(self):
        """An instance started outside Skyway: its last session has no row."""
        earlier = _row(EARLIER_START, EARLIER_START + timedelta(hours=1), 1 * PRICE)
        self.write([earlier])
        self.assertFalse(StubCloud(self.pkl).close_previous_session(None, 'i-1', PRICE, 'node'))
        self.assertEqual(self.read().loc[0].tolist(), earlier)

    def test_no_stop_time_leaves_the_projection(self):
        row = _row(START, START + timedelta(hours=4), 4 * PRICE)
        self.write([row])
        cloud = StubCloud(self.pkl, stop_time=None)
        self.assertFalse(cloud.close_previous_session(None, 'i-1', PRICE, 'node'))
        self.assertEqual(self.read().loc[0].tolist(), row)

    def test_stop_time_before_start_is_ignored(self):
        row = _row(START, START + timedelta(hours=4), 4 * PRICE)
        self.write([row])
        cloud = StubCloud(self.pkl, stop_time=START - timedelta(minutes=1))
        self.assertFalse(cloud.close_previous_session(None, 'i-1', PRICE, 'node'))
        self.assertEqual(self.read().loc[0].tolist(), row)

    def test_lookup_errors_do_not_raise(self):
        row = _row(START, START + timedelta(hours=4), 4 * PRICE)
        self.write([row])
        cloud = StubCloud(self.pkl, stop_time=RuntimeError('API down'))
        self.assertFalse(cloud.close_previous_session(None, 'i-1', PRICE, 'node'))
        self.assertEqual(self.read().loc[0].tolist(), row)


# ---------------------------------------------------------------------------
# AWS
# ---------------------------------------------------------------------------

def _aws_instance(state='stopped', tags=None, reason=''):
    inst = MagicMock()
    inst.instance_id = 'i-1'
    inst.instance_type = 'c5.large'
    inst.state = {'Name': state}
    inst.tags = tags or []
    inst.state_transition_reason = reason
    inst.launch_time = START
    return inst


def _aws():
    with patch.object(AWS, '__init__', return_value=None):
        aws = AWS.__new__(AWS)
    aws.account = {'protected_nodes': []}
    aws.get_instance_name = MagicMock(return_value='your-run')
    aws.get_instance_user_name = MagicMock(return_value='testuser')
    aws.get_unit_price_instance = MagicMock(return_value=PRICE)
    return aws


class TestAWSLastStopTime(unittest.TestCase):

    def test_skyway_stop_time_tag_comes_first(self):
        inst = _aws_instance(tags=[{'Key': 'SkywayStopTime', 'Value': '2026-10-01T11:30:00Z'}],
                             reason='User initiated (2026-10-01 12:00:00 GMT)')
        self.assertEqual(_aws().get_last_stop_time(inst), STOP)

    def test_state_transition_reason(self):
        inst = _aws_instance(reason='User initiated (2026-10-01 11:30:00 GMT)')
        self.assertEqual(_aws().get_last_stop_time(inst), STOP)

    def test_shutdown_from_inside_the_vm_has_no_time(self):
        inst = _aws_instance(reason='Client.InstanceInitiatedShutdown: Instance initiated shutdown')
        self.assertIsNone(_aws().get_last_stop_time(inst))

    def test_running_instance(self):
        inst = _aws_instance(state='running', reason='User initiated (2026-10-01 11:30:00 GMT)')
        self.assertIsNone(_aws().get_last_stop_time(inst))


class TestAWSCallers(unittest.TestCase):

    def test_destroy_records_the_session_before_terminating(self):
        aws = _aws()
        inst = _aws_instance()
        aws.get_instances = MagicMock(return_value=[inst])
        calls = []
        aws.close_previous_session = MagicMock(side_effect=lambda *a: calls.append('close'))
        inst.terminate.side_effect = lambda: calls.append('terminate')
        with patch.dict(os.environ, {'USER': 'testuser'}):
            aws.destroy_nodes(IDs=['i-1'], need_confirmation=False)
        self.assertEqual(calls, ['close', 'terminate'])

    def test_destroy_of_a_running_instance_does_not_use_it(self):
        aws = _aws()
        inst = _aws_instance(state='running')
        aws.get_instances = MagicMock(return_value=[inst])
        aws.close_previous_session = MagicMock()
        aws.get_cost_and_usage_from_db = MagicMock(return_value=(0.0, 100.0))
        aws.usage_history = '/nonexistent/usage.pkl'
        with patch.dict(os.environ, {'USER': 'testuser'}), \
             patch('skyway.cloud.aws.pd') as mock_pd:
            mock_pd.read_pickle.return_value = pd.DataFrame([], columns=COLUMNS)
            aws.destroy_nodes(IDs=['i-1'], need_confirmation=False)
        aws.close_previous_session.assert_not_called()

    def test_restart_records_the_session_before_the_budget_check(self):
        aws = _aws()
        inst = _aws_instance()
        aws.get_instances = MagicMock(return_value=[inst])
        calls = []
        aws.close_previous_session = MagicMock(side_effect=lambda *a: calls.append('close'))

        def budget(**kwargs):
            calls.append('budget')
            raise StopIteration  # end the test before the instance is started
        aws.get_budget = MagicMock(side_effect=budget)
        with patch.dict(os.environ, {'USER': 'testuser'}), self.assertRaises(StopIteration):
            aws.restart_nodes(IDs=['i-1'], need_confirmation=False, walltime='01:00:00')
        self.assertEqual(calls, ['close', 'budget'])
        inst.start.assert_not_called()


# ---------------------------------------------------------------------------
# GCP
# ---------------------------------------------------------------------------

def _gcp_node(state='stopped'):
    node = MagicMock()
    node.id = 'n-1'
    node.name = 'your-run'
    node.state = state
    node.size = 'n1-standard-2'
    node.extra = {'creationTimestamp': '2026-09-01T00:00:00.000-07:00'}
    return node


def _gcp(raw=None):
    with patch.object(GCP, '__init__', return_value=None):
        gcp = GCP.__new__(GCP)
    gcp.driver = MagicMock()
    gcp.account = {'protected_nodes': []}
    gcp.tpu_client = None
    gcp._raw_instance_cache = {}
    gcp.get_raw_instance = MagicMock(return_value=raw or {})
    gcp.get_instance_user_name = MagicMock(return_value='testuser')
    gcp.get_unit_price_instance = MagicMock(return_value=PRICE)
    return gcp


class TestGCPLastStopTime(unittest.TestCase):

    def test_with_and_without_fractional_seconds(self):
        for ts in ('2026-10-01T04:30:00.123-07:00', '2026-10-01T04:30:00-07:00'):
            got = _gcp({'lastStopTimestamp': ts}).get_last_stop_time(_gcp_node())
            self.assertEqual(got.replace(microsecond=0), STOP)

    def test_running_or_missing(self):
        raw = {'lastStopTimestamp': '2026-10-01T04:30:00.123-07:00'}
        self.assertIsNone(_gcp(raw).get_last_stop_time(_gcp_node(state='running')))
        self.assertIsNone(_gcp({}).get_last_stop_time(_gcp_node()))


class TestGCPCallers(unittest.TestCase):

    def test_destroy_records_the_session_before_deleting(self):
        gcp = _gcp({'lastStartTimestamp': '2026-10-01T03:00:00.000-07:00'})
        gcp.driver.list_nodes.return_value = [_gcp_node()]
        calls = []
        gcp.close_previous_session = MagicMock(side_effect=lambda *a: calls.append('close'))
        gcp.driver.destroy_node.side_effect = lambda node: calls.append('destroy')
        with patch.dict(os.environ, {'USER': 'testuser'}):
            gcp.destroy_nodes(IDs=['n-1'], need_confirmation=False)
        self.assertEqual(calls, ['close', 'destroy'])

    def test_restart_records_the_session_before_the_budget_check(self):
        gcp = _gcp()
        gcp.driver.list_nodes.return_value = [_gcp_node()]
        calls = []
        gcp.close_previous_session = MagicMock(side_effect=lambda *a: calls.append('close'))

        def budget(**kwargs):
            calls.append('budget')
            raise StopIteration
        gcp.get_budget = MagicMock(side_effect=budget)
        with patch.dict(os.environ, {'USER': 'testuser'}), self.assertRaises(StopIteration):
            gcp.restart_nodes(IDs=['n-1'], need_confirmation=False, walltime='01:00:00')
        self.assertEqual(calls, ['close', 'budget'])
        gcp.driver.ex_start_node.assert_not_called()


if __name__ == '__main__':
    unittest.main()
