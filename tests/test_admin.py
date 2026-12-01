# Copyright (c) 2019-2026 The University of Chicago.
# Part of skyway, released under the BSD 3-Clause License.

"""
Unit tests for the admin list of a cloud account (Cloud.get_admins/is_admin).
The account object is a bare Cloud with only the parsed 'account' section,
so nothing here reads a YAML file or talks to a cloud provider.
"""
import unittest
from unittest.mock import patch

import yaml

from skyway.cloud.core import Cloud


def make_account(account_yaml):
    cloud = Cloud({}, {})
    cloud.account = yaml.safe_load(account_yaml)
    return cloud


class TestGetAdmins(unittest.TestCase):

    def test_no_admin_entry(self):
        self.assertEqual(make_account("region: us\n").get_admins(), [])

    def test_empty_admin_entry(self):
        self.assertEqual(make_account("admin:\n").get_admins(), [])

    def test_name_on_the_next_line(self):
        """The form used in the account files: a scalar, not a list."""
        self.assertEqual(make_account("admin:\n  ndtrung\n").get_admins(), ['ndtrung'])

    def test_names_on_continuation_lines_are_split(self):
        """YAML folds these into one string 'ndtrung user2'."""
        cloud = make_account("admin:\n  ndtrung\n  user2\n")
        self.assertEqual(cloud.get_admins(), ['ndtrung', 'user2'])

    def test_comma_separated(self):
        self.assertEqual(make_account("admin: ndtrung, user2\n").get_admins(),
                         ['ndtrung', 'user2'])

    def test_list(self):
        self.assertEqual(make_account("admin: [ndtrung, user2]\n").get_admins(),
                         ['ndtrung', 'user2'])
        self.assertEqual(make_account("admin:\n  - ndtrung\n  - user2\n").get_admins(),
                         ['ndtrung', 'user2'])


class TestIsAdmin(unittest.TestCase):

    def test_no_admin_entry_allows_everyone(self):
        self.assertTrue(make_account("region: us\n").is_admin('anyone'))

    def test_listed_and_unlisted_users(self):
        cloud = make_account("admin: [ndtrung]\n")
        self.assertTrue(cloud.is_admin('ndtrung'))
        self.assertFalse(cloud.is_admin('user2'))

    def test_login_comes_from_the_uid_not_USER(self):
        """Setting $USER to an admin's name must not grant admin access."""
        cloud = make_account("admin: [ndtrung]\n")
        with patch.dict('os.environ', {'USER': 'ndtrung'}), \
             patch('skyway.cloud.core.pwd.getpwuid') as getpwuid:
            getpwuid.return_value.pw_name = 'user2'
            self.assertFalse(cloud.is_admin())


if __name__ == '__main__':
    unittest.main()
