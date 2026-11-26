# Copyright (c) 2019-2026 The University of Chicago.
# Part of skyway, released under the BSD 3-Clause License.

# Maintainer: Yuxing Peng, Trung Nguyen

import fcntl
import os
import pwd
import signal
import socket
import struct
from datetime import datetime, timezone
import pandas as pd
import yaml
from tabulate import tabulate
from .. import utils

def parse_walltime(walltime_str):
    """Parse HH:MM:SS or D-HH:MM:SS and return (total_hours, total_minutes_int)."""
    days = 0
    if '-' in walltime_str:
        day_part, time_part = walltime_str.split('-', 1)
        days = int(day_part)
    else:
        time_part = walltime_str
    h, m, s = (int(x) for x in time_part.split(':'))
    total_minutes = days * 1440 + h * 60 + m + s // 60
    return total_minutes / 60, total_minutes


def walltime_boot_script(walltime_in_minutes):
    """
    Boot script that arms the walltime shutdown from inside the instance.

    The SSH `shutdown -P` sent after launch only happens if the client gets
    that far; interrupting skyway_interactive/skyway_batch while it is waiting
    on the cloud API leaves a running instance with no timer. Passing this as
    GCE startup-script / EC2 user data lets the instance arm the timer itself.
    The later SSH call reschedules the same shutdown, so the two do not conflict.
    """
    return f"#!/bin/bash\nshutdown -P +{walltime_in_minutes}\n"


# Error codes/messages the providers return when a zone has run out of the
# requested instance type. Quota errors are left out on purpose: they do not
# clear up by waiting, so retrying on them would only spin until the timeout.
CAPACITY_ERROR_MARKERS = (
    'resource_pool_exhausted',          # GCE ZONE_RESOURCE_POOL_EXHAUSTED[_WITH_DETAILS]
    'does not have enough resources',   # GCE message for the above
    'stockout',                         # GCE
    'no more capacity',                 # Cloud TPU
    'insufficientinstancecapacity',     # AWS
    'insufficient capacity',            # AWS
    'out of host capacity',             # OCI
)


def is_capacity_error(exc):
    """True if exc reports that the zone is out of stock for the instance type."""
    text = f"{getattr(exc, 'code', '') or ''} {exc}".lower()
    return any(marker in text for marker in CAPACITY_ERROR_MARKERS)


def is_projected_cost(cost, unit_price, epsilon=0.01):
    """
    True if cost looks like the walltime projection written when a session
    starts: a whole number of minutes at unit_price. A cost computed from an
    actual stop time almost never lands on a whole minute.
    """
    if unit_price is None or unit_price <= 0 or cost <= 0:
        return False
    implied_minutes = cost / unit_price * 60.0
    rounded = round(implied_minutes)
    return rounded >= 1 and abs(implied_minutes - rounded) <= epsilon


# Provide the API for child classes to override

USAGE_COLUMNS = ['User', 'InstanceID', 'InstanceType', 'Start', 'End', 'Cost', 'Balance']


def _lock_holder_pid(f):
    """
    PID of the process holding a lock on f that conflicts with an exclusive
    lock, or None. Uses F_GETLK, which only asks and never takes the lock.
    """
    # struct flock: short l_type, short l_whence, off_t l_start, off_t l_len, pid_t l_pid
    fmt = 'hhqqi'
    try:
        query = struct.pack(fmt, fcntl.F_WRLCK, os.SEEK_SET, 0, 0, 0)
        l_type, _, _, _, pid = struct.unpack(fmt, fcntl.fcntl(f, fcntl.F_GETLK, query))
    except (OSError, struct.error):
        return None
    if l_type == fcntl.F_UNLCK or pid <= 0:
        return None
    return pid


def describe_lock_holder(pid, proc='/proc'):
    """
    One line saying who holds the ledger lock, plus a hint if that process
    is stopped. The PID comes from the file system: on GPFS the holder may be
    on another login node, where the same PID means nothing here, so a local
    process only counts as the holder if it is a Skyway command.
    """
    host = socket.gethostname().split('.')[0]
    base = os.path.join(proc, str(pid))
    try:
        with open(os.path.join(base, 'cmdline'), 'rb') as fh:
            argv = [a.decode(errors='replace') for a in fh.read().split(b'\0') if a]
        with open(os.path.join(base, 'stat')) as fh:
            state = fh.read().rsplit(')', 1)[1].split()[0]
        uid = os.stat(base).st_uid
    except (OSError, IndexError):
        argv = []
    skyway_args = [i for i, a in enumerate(argv) if os.path.basename(a).startswith('skyway_')]
    if not skyway_args:
        return ("The lock is held by PID %d, which is not on %s "
                "(probably another login node)." % (pid, host)), False
    try:
        user = pwd.getpwuid(uid).pw_name
    except KeyError:
        user = str(uid)
    i = skyway_args[0]
    command = ' '.join([os.path.basename(argv[i])] + argv[i+1:])
    line = "The lock is held by %s, PID %d on %s: %s" % (user, pid, host, command)
    stopped = state in ('T', 't')
    if stopped:
        line += ("\nThat process is stopped (suspended with Ctrl-Z?) and keeps the lock "
                 "until it ends. Its owner can end it with: kill -9 %d" % pid)
    return line, stopped


class UsageLedger():
    """
    Exclusive lock on an account's usage-history PKL.

    A launch checks the budget, creates the instance and only then records
    it, and creating an instance takes a minute or more. Launches running
    concurrently all passed the check against the same ledger, none of them
    seeing the others, and together went over the budget. create_nodes and
    restart_nodes hold this lock from the budget check until the session is
    recorded, so concurrent launches on one account go one at a time.

    The lock is a POSIX record lock (fcntl), which GPFS honours across nodes,
    taken on the PKL itself: users can write the PKL but cannot create files
    next to it. The kernel drops it when the process exits, so a killed
    launch does not leave it held. A POSIX lock is also dropped as soon as
    the process closes *any* descriptor on the file, so while it is held the
    PKL must be read and written through read() and write() only, never with
    pd.read_pickle(path) or df.to_pickle(path).

    A process suspended with Ctrl-Z does not exit, so it would keep the lock
    and block every launch on the account. Ctrl-Z (SIGTSTP) is therefore
    ignored from the moment acquire() starts until release(); Ctrl-C still
    works. SIGSTOP cannot be ignored, but users do not send it by accident.
    """

    _NOT_SAVED = object()

    def __init__(self, path):
        self.path = path
        self._f = None
        self._saved_tstp = self._NOT_SAVED

    def _ignore_ctrl_z(self):
        try:
            self._saved_tstp = signal.signal(signal.SIGTSTP, signal.SIG_IGN)
        except ValueError:
            # not the main thread; signal handlers can only be set there
            self._saved_tstp = self._NOT_SAVED

    def _restore_ctrl_z(self):
        if self._saved_tstp is self._NOT_SAVED:
            return
        # None means the old handler was not set from Python; use the default
        handler = signal.SIG_DFL if self._saved_tstp is None else self._saved_tstp
        self._saved_tstp = self._NOT_SAVED
        signal.signal(signal.SIGTSTP, handler)

    def acquire(self):
        if self._f is not None:
            return self
        try:
            f = open(self.path, 'r+b')
        except FileNotFoundError:
            # nothing recorded yet, so nothing to lock
            return self
        # also ignored while waiting: a stopped waiter could be granted the lock
        self._ignore_ctrl_z()
        try:
            try:
                fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                print("Waiting for another launch on this account to be recorded ...")
                pid = _lock_holder_pid(f)
                if pid is not None:
                    print(describe_lock_holder(pid)[0])
                print("Press Ctrl-C to stop waiting.")
                fcntl.lockf(f, fcntl.LOCK_EX)
        except BaseException:
            f.close()
            self._restore_ctrl_z()
            raise
        self._f = f
        return self

    def release(self):
        if self._f is None:
            return
        try:
            fcntl.lockf(self._f, fcntl.LOCK_UN)
        finally:
            self._f.close()
            self._f = None
            self._restore_ctrl_z()

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()

    def read(self):
        if self._f is None:
            if os.path.isfile(self.path):
                return pd.read_pickle(self.path)
            return pd.DataFrame([], columns=USAGE_COLUMNS)
        self._f.seek(0)
        return pd.read_pickle(self._f)

    def write(self, df):
        if self._f is None:
            df.to_pickle(self.path)
            return
        self._f.seek(0)
        self._f.truncate()
        df.to_pickle(self._f)
        self._f.flush()
        os.fsync(self._f.fileno())


class Cloud():

    # Set by create_nodes when no instance could be created and at least one
    # zone of the scan was out of capacity, i.e. the request may succeed later.
    capacity_exhausted = False

    def __init__(self, vendor_cfg, kwargs):
        self.vendor = vendor_cfg
        self.onpremises = False

        for k, v in kwargs.items():
            setattr(self, k.replace('-','_'), v)
            

    # account info

    def get_warning_threshold(self):
        """Return the budget warning threshold as a fraction (0.0–1.0).

        Reads 'warning_threshold' (a percentage integer, e.g. 90) from the
        vendor section of cloud.yaml.  Falls back to 0.90 if the key is
        absent or empty.
        """
        raw = self.vendor.get('warning_threshold', None)
        if raw is None or raw == '':
            return 0.90
        return min(float(raw), 0.99)

    def get_admins(self):
        """
        Return the user names listed under 'admin' in the account YAML.

        Accepts a list (admin: [user1, user2]) or a plain scalar; YAML folds
        names on continuation lines into one string, so split on commas and
        whitespace.
        """
        raw = (getattr(self, 'account', None) or {}).get('admin')
        if raw is None or raw == '':
            return []
        if isinstance(raw, (list, tuple)):
            return [str(name).strip() for name in raw if str(name).strip()]
        return str(raw).replace(',', ' ').split()

    def is_admin(self, user_name=None):
        """
        Whether user_name (default: the login running this process) may run
        the admin-only operations of this account. An account without an
        'admin' entry has no restriction.

        The login comes from the process UID, not $USER, which anyone can set.
        """
        admins = self.get_admins()
        if not admins:
            return True
        if user_name is None:
            user_name = pwd.getpwuid(os.getuid()).pw_name
        return user_name in admins

    def is_active(self):
        """
        Whether the account may launch new instances, from 'active' in the
        account YAML. An account without an 'active' entry is active, so
        existing account files keep working.

        YAML parses true/false/yes/no as booleans; a quoted string such as
        "no" or "false" is accepted as well.
        """
        raw = (getattr(self, 'account', None) or {}).get('active', True)
        if raw is None:
            return True
        if isinstance(raw, str):
            return raw.strip().lower() not in ('false', 'no', 'off', '0', '')
        return bool(raw)

    def check_active(self):
        """
        Return True if the account is active, otherwise print why the request
        is refused and return False. Called before creating or restarting
        instances.
        """
        if self.is_active():
            return True
        print(f"Account {self.account_name} is not active: new instances cannot be "
              f"created or restarted. Please contact the account administrator.")
        return False

    def check_valid_user(self, user_name, verbose=False):
        '''
        check if a user name is in the cloud account
        '''
        pass

    def get_node_types(self):
        '''
        get the node types available to the account
        '''
        pass

    def get_group_members(self):
        '''
        get all the user names in this account (listed in the .yaml file)
        '''
        user_info = []
        for user in self.users:
            user_info.append([user, self.users[user]['budget']])
        print(tabulate(user_info, headers=['User', 'Budget']))
        print("")

    # billing operations

    def get_budget(self, user_name=None, verbose=True):
        '''
        get the current budget of the whole account, or of a user name from the account yaml file
        '''
        pass

    def get_budget_api(self):
        '''
        get the budget from the cloud account API
        '''
        pass

    def get_cost_and_usage_from_db(self, user_name):
        '''
        compute the accumulating cost from the pkl database
        and the remaining balance
        '''
        accumulating_cost = 0
        remaining_balance = 0
        return accumulating_cost, remaining_balance

    def get_available_balance(self, user_name, df=None):
        """
        Return (budget, usage, available) for user_name, where usage is the
        recorded cost, including the projections of running sessions, plus the
        running cost the ledger does not hold yet (see
        unrecorded_running_cost). Pass the DataFrame read under a UsageLedger
        lock; reading the PKL by path here would drop that lock.
        """
        if df is None:
            df = UsageLedger(self.usage_history).read()
        budget = float(self.users[user_name]['budget'])
        rows = df.loc[df['User'] == user_name].astype({'Cost': float})
        usage = rows['Cost'].sum() + self.get_running_cost(verbose=False, user_name=user_name, df=df)
        return budget, usage, budget - usage

    def unrecorded_running_cost(self, df, instance_id, session_start, running_cost):
        """
        The part of a running instance's live cost that the ledger does not
        already hold.

        create_nodes and restart_nodes record each session with its cost
        projected to the walltime, so the recorded usage already includes it;
        adding the live cost on top counted the session twice. A session with
        no row (started outside Skyway) counts in full, and one that outlives
        its projection counts the excess.
        """
        recorded = self._recorded_session_cost(df, instance_id, session_start)
        if recorded is None:
            return running_cost
        return max(0.0, running_cost - recorded)

    def _recorded_session_cost(self, df, instance_id, session_start):
        """Cost the ledger holds for the session that began at session_start, or None."""
        if df is None or df.empty:
            return None
        idx = self._find_session_row(df, instance_id, session_start)
        if idx is None:
            return None
        try:
            return float(df.loc[idx, 'Cost'])
        except (TypeError, ValueError):
            return None

    def get_running_sessions(self, user_name):
        """
        The user's running instances, as dicts with 'id', 'start' (the start
        of the current session), 'cost' (live cost so far) and 'row' (the
        line get_running_cost prints). None if the backend cannot list them,
        in which case get_spending falls back to get_running_cost.
        """
        return None

    def get_spending(self, user_name):
        """
        Return (budget, spent, reserved, balance) for user_name.

        spent    -- finished sessions, plus the live cost of running ones so far
        reserved -- what is left of each running session's cost projected to
                    its walltime: held back so new launches cannot overdraw
        balance  -- budget - spent - reserved, the same balance the budget
                    check in create_nodes uses

        The ledger records a running session at its projected cost; this
        splits that into the part already spent and the part still reserved.
        A session that has outrun its projection is all spent, and one with no
        row (started outside Skyway) counts as spent in full.
        """
        budget = float(self.get_budget(user_name=user_name, verbose=False))
        recorded, _ = self.get_cost_and_usage_from_db(user_name=user_name)
        recorded = float(recorded)
        sessions = self.get_running_sessions(user_name)
        if sessions is None:
            running = float(self.get_running_cost(verbose=False, user_name=user_name))
            return budget, recorded + running, 0.0, budget - recorded - running

        df = UsageLedger(self.usage_history).read()
        spent, reserved = recorded, 0.0
        for session in sessions:
            live = session['cost']
            projected = self._recorded_session_cost(df, session['id'], session['start'])
            if projected is None:
                spent += live
            else:
                spent += live - projected
                reserved += max(0.0, projected - live)
        return budget, spent, reserved, budget - spent - reserved

    def get_usage_history_from_db(self, user_name):
        '''
        return the list of jobs/instances
        '''
        pass

    def get_unit_price_by_name(self, instance_type_name):
        """
        Look up the per-hour price from the vendor's node-types by the instance
        type name as recorded in the usage history (e.g. 'a3-megagpu-8g',
        'c5.4xlarge', 'v6e-8'). Unlike get_unit_price(), which takes a Skyway
        node-type key such as 'a3mg8', this resolves what the PKL actually
        stores. Returns -1.0 if the name is unknown.
        """
        if not instance_type_name:
            return -1.0
        name = str(instance_type_name)
        for cfg in self.vendor.get('node-types', {}).values():
            if cfg.get('name') == name or cfg.get('tpu-type') == name:
                return cfg['price']
        return -1.0

    def _close_usage_row(self, df, idx, end_time, unit_price):
        """
        Close out an existing usage row: set End and recompute Cost from the
        row's recorded Start, so the ledger holds actual runtime instead of the
        projection written at launch. Balance is refreshed to stay consistent
        with the corrected Cost. Cost is left untouched if Start cannot be
        parsed or would imply negative runtime.
        """
        df.loc[idx, 'End'] = end_time.strftime('%Y-%m-%dT%H:%M:%S.%f%z')

        instance_id = df.loc[idx, 'InstanceID']
        # Stored timestamps vary (datetime objects on some backends, strings
        # with or without a colon in the offset on others), so let pandas
        # infer instead of pinning a format.
        start_time = pd.to_datetime(df.loc[idx, 'Start'], utc=True, errors='coerce')
        if pd.isna(start_time):
            print(f"WARNING: cannot parse Start for {instance_id}; keeping projected cost.")
            return

        elapsed_hours = (end_time - start_time.to_pydatetime()).total_seconds() / 3600.0
        if elapsed_hours < 0:
            print(f"WARNING: Start of {instance_id} is after End; keeping projected cost.")
            return

        df.loc[idx, 'Cost'] = elapsed_hours * unit_price

        row_user = df.loc[idx, 'User']
        if row_user in self.users:
            accumulated = df.loc[df['User'] == row_user].astype({'Cost': float})['Cost'].sum()
            df.loc[idx, 'Balance'] = float(self.users[row_user]['budget']) - accumulated

    def _find_session_row(self, df, instance_id, session_start,
                          tolerance_minutes=5):
        """
        Return the index of the usage row recording the session that began at
        session_start, or None if that session was never recorded.

        Rows are prepended newest-first, so callers used to just take
        index[0]. That is only right when every session got a row: create_nodes
        and restart_nodes write one, but an instance started outside Skyway
        does not, and then index[0] is an older, already-closed session whose
        End and Cost are correct. Closing it again rewrites a good historical
        record and bills the user for the whole gap in between.

        Matching on Start rather than on "is End still in the future" keeps the
        answer right for a session that outlived its projected walltime.
        """
        if session_start is None:
            return None
        rows = df[df['InstanceID'] == instance_id]
        if rows.empty:
            return None
        # Stored timestamps are heterogeneous (offset with/without a colon,
        # 3- or 6-digit fractional seconds), so let pandas infer per value.
        starts = pd.to_datetime(rows['Start'], format='mixed', utc=True,
                                errors='coerce')
        cutoff = pd.Timestamp(session_start)
        cutoff = cutoff.tz_localize('UTC') if cutoff.tz is None \
            else cutoff.tz_convert('UTC')
        cutoff -= pd.Timedelta(minutes=tolerance_minutes)
        matches = rows.index[starts.notna() & (starts >= cutoff)]
        return matches[0] if len(matches) else None

    def _usage_row_is_closed(self, df, idx, now=None):
        """
        Whether a usage row already records a finished session.

        An open row carries the projected shutdown time written at launch,
        which is still in the future; a closed one carries the real End, which
        is in the past. Backends that cannot identify which session a row
        belongs to use this to avoid rewriting a row that is already correct.
        An End that will not parse counts as closed, so the ambiguous case
        errs toward leaving the ledger alone.
        """
        end = pd.to_datetime(df.loc[idx, 'End'], format='mixed', utc=True,
                             errors='coerce')
        if pd.isna(end):
            return True
        ref = pd.Timestamp(now if now is not None else datetime.now(timezone.utc))
        ref = ref.tz_localize('UTC') if ref.tz is None else ref.tz_convert('UTC')
        return end <= ref

    def get_last_stop_time(self, node):
        """
        When a stopped node last stopped, as a timezone-aware datetime, or None
        if the node is not stopped or the vendor does not report it.
        """
        return None

    def get_session_start_time(self, node):
        """
        When the node's current (or, if stopped, last) session began, as a
        timezone-aware datetime, or None if unknown.
        """
        return None

    def close_previous_session(self, node, instance_id, unit_price, label):
        """
        Record the actual end of the last session of a stopped instance.

        A session that ends without Skyway (the walltime shutdown, a shutdown
        from inside the VM, a batch job stopping its instance) keeps the
        projection written at launch. The cloud keeps the real stop time only
        until the instance is started again or deleted, so restart_nodes and
        destroy_nodes call this first, before the stop time is overwritten.

        Only a row that still holds its projection is rewritten; a row closed
        by stop_nodes already has the right End. Returns True if a row changed.
        Never raises: the restart or destroy goes ahead either way.
        """
        try:
            if not os.path.isfile(self.usage_history):
                return False
            if unit_price is None or unit_price <= 0:
                return False
            session_start = self.get_session_start_time(node)
            if session_start is None:
                return False
            stop_time = self.get_last_stop_time(node)
            if stop_time is None:
                return False

            df = pd.read_pickle(self.usage_history)
            idx = self._find_session_row(df, instance_id, session_start)
            if idx is None:
                return False
            try:
                old_cost = float(df.loc[idx, 'Cost'])
            except (TypeError, ValueError):
                return False
            if not is_projected_cost(old_cost, unit_price):
                return False
            start = pd.to_datetime(df.loc[idx, 'Start'], format='mixed', utc=True,
                                   errors='coerce')
            if pd.isna(start) or stop_time <= start:
                return False

            self._close_usage_row(df, idx, stop_time, unit_price)
            df.to_pickle(self.usage_history)
            new_cost = float(df.loc[idx, 'Cost'])
            print(f"Recorded the previous session of {label}: stopped at "
                  f"{stop_time.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC, "
                  f"cost ${old_cost:.4f} -> ${new_cost:.4f}")
            return True
        except Exception as e:
            print(f"WARNING: could not record the previous session of {label}: {e}")
            return False

    def _abort_restart_session(self, df, unit_price, label, reason, stop_fn):
        """
        Roll back a restart whose walltime shutdown could not be armed.

        create_nodes() destroys an instance when it cannot schedule
        `shutdown -P`, on the reasoning that an instance with no timer runs
        until somebody notices. A restarted instance is in the same position,
        but it holds user data, so stop it instead of destroying it.

        restart_nodes() writes the session row before the SSH step, so close
        that row at the real end time; leaving it would bill a full-walltime
        projection for a session that lasted minutes, and leave the row looking
        like a legitimate open session.
        """
        print(f"Failed to schedule the walltime shutdown on {label}: {reason}")
        print("Stopping the instance to avoid unbounded charges; data is preserved.")
        try:
            stop_fn()
        except Exception as e:
            print(f"WARNING: could not stop {label}: {e}\n"
                  f"         Run 'skyway_stop' on it now — it has no shutdown timer.")
            return
        if df is not None and len(df) > 0:
            self._close_usage_row(df, df.index[0],
                                  datetime.now(timezone.utc), unit_price)
            df.to_pickle(self.usage_history)

    # instance operations

    def list_nodes(self, show_protected_nodes=False, verbose=False):
        '''
        list all the running/stopped nodes (aka instances)
        '''
        pass

    def create_nodes(self, node_type: str, node_names = [], need_confirmation = True, walltime = None, image_id = ""):
        '''
        create several nodes (aka instances) given a list of node names
        '''
        pass

    def connect_node(self, node_name, separate_terminal=True):
        '''
        connect to a node (aka instance) via SSH
        '''
        pass

    def destroy_nodes(self, node_names, ids, need_confirmation=True):
        '''
        destroy several nodes (aka instances) given a list of node names
        '''
        pass

    def stop_nodes(self, node_names, ids, need_confirmation=True):
        '''
        stop several nodes (aka instances) given a list of node names
        '''
        pass

    def restart_nodes(self, node_names, need_confirmation=True):
        '''
        restart several nodes (aka instances) given a list of node names
        '''
        pass

    def release_node(self, node_name):
        '''
        release a node as soon as the work on it is done, instead of waiting
        for the walltime timer armed at launch to power it off

        Stopping (rather than destroying) keeps the data on the node, lets
        skyway_restart bring it back, and closes the usage row at the real end
        time, so only the time actually used is billed.
        '''
        self.stop_nodes(node_names=[node_name], need_confirmation=False)

    def get_running_nodes(self, verbose=False):
        '''
        list all the running nodes (aka instances)
        '''
        pass

    def execute(self, node_name: str, **kwargs):
        '''
        execute commands on a node
        '''
        pass

    def execute_script(self, node_id: str, script_name: str):
        '''
        execute all the lines in a script on a compute node
        '''
        pass

    def get_host_ip(self, node_name):
        '''
        get the public IP of a node name
        '''
        pass

    def get_node_connection_info(self, node_name):
        '''
        get the username and host ip for ssh connection
        '''
        pass

    def get_unit_price(self, node):
        '''
        get the unit price of a node object (inferring from its name and from the cloud.yaml file)
        '''
        pass

    def get_instance_name(self, node):
        '''
        get the name of a node object (from the vendor API)
        '''
        pass

    def get_instance_user_name(self, node):
        '''
        return the user name that created the node
        '''
        
    def get_instances(self, filters = []):
        '''
        get the reference to the node (aka instance) object (from the vendor API)
        '''
        pass

    def get_running_cost(self, verbose=True, user_name=None, df=None):
        '''
        get the running cost of all the nodes (aka instances) (from the vendor API for running time and the unit cost)
        '''
        pass

    def update_budget(self, user_name, new_budget, note=""):
        '''
        update a user's budget in the account YAML and append a record to the
        budget adjustment log (budget-log-<account>.pkl)
        '''
        account_path = os.environ['SKYWAYROOT'] + '/etc/accounts/'
        cfg_file = f"{account_path}{self.account_name}.yaml"
        budget_log = f"{account_path}budget-log-{self.account_name}.pkl"

        if user_name not in self.users:
            raise Exception(f"{user_name} is not listed in the user group of this account.")

        old_budget = float(self.users[user_name]['budget'])

        # update the YAML file
        with open(cfg_file, 'r') as f:
            cfg = yaml.load(f, Loader=yaml.FullLoader)
        cfg['users'][user_name]['budget'] = new_budget
        with open(cfg_file, 'w') as f:
            yaml.dump(cfg, f, default_flow_style=False, sort_keys=False)

        # update in-memory
        self.users[user_name]['budget'] = new_budget

        # append to adjustment log
        adjusted_by = os.environ.get('USER', 'unknown')
        timestamp = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        cols = ['Timestamp', 'Account', 'User', 'OldBudget', 'NewBudget', 'AdjustedBy', 'Note']
        new_row = pd.DataFrame([[timestamp, self.account_name, user_name,
                                  old_budget, float(new_budget), adjusted_by, note]],
                               columns=cols)
        if os.path.isfile(budget_log):
            df = pd.read_pickle(budget_log)
            df = pd.concat([df, new_row], ignore_index=True)
        else:
            df = new_row
        df.to_pickle(budget_log)

        return old_budget, float(new_budget)

    def get_budget_history(self, user_name=None):
        '''
        return the budget adjustment log for the account, optionally filtered by user
        '''
        account_path = os.environ['SKYWAYROOT'] + '/etc/accounts/'
        budget_log = f"{account_path}budget-log-{self.account_name}.pkl"
        cols = ['Timestamp', 'Account', 'User', 'OldBudget', 'NewBudget', 'AdjustedBy', 'Note']

        if not os.path.isfile(budget_log):
            return pd.DataFrame(columns=cols)

        df = pd.read_pickle(budget_log)
        if user_name is not None:
            df = df.loc[df['User'] == user_name]
        return df.reset_index(drop=True)

    def get_private_key(self):
        '''
        get the private key used for SSH public key authentication
        '''
        return ""

    @staticmethod
    def create(vendor: str, kwargs):
        print(f"Vendor: {vendor}")
        vendor = vendor.lower()
        # load cloud.yaml under $SKYWAYROOT/etc/
        vendor_cfg = utils.load_config('cloud')
        print(f"Vendor cfg: {vendor_cfg}")
        if vendor not in vendor_cfg:
            raise Exception(f'Cloud vendor {vendor} is undefined.')

        from importlib import import_module
        module = import_module('skyway.cloud.' + vendor)
        cloud_class = getattr(module, vendor.upper())
        return cloud_class(vendor_cfg[vendor], kwargs)
