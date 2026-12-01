# Copyright (c) 2019-2024 The University of Chicago.
# Part of skyway, released under the BSD 3-Clause License.

# Maintainer: Trung Nguyen

from datetime import datetime, timezone, timedelta
import io
import os
import random
import subprocess
from tabulate import tabulate
import time
import traceback

import requests

from .core import Cloud
from .. import utils

from colorama import Fore
import pandas as pd


_API_BASE = "https://cloud.lambdalabs.com/api/v1"


class LAMBDALABS(Cloud):
    """Lambda Labs Cloud backend for Skyway.

    Uses the Lambda Labs REST API directly (no additional SDK required).
    Lambda Labs instances cannot be stopped/paused — only rebooted or terminated.
    User ownership is tracked via the Skyway usage DB (not instance metadata,
    which Lambda Labs does not support).
    """

    def __init__(self, account):
        account_path = os.environ['SKYWAYROOT'] + '/etc/accounts/'
        account_cfg = utils.load_config(account, account_path)
        if account_cfg['cloud'] != 'lambdalabs':
            raise Exception(f'Service provider lambdalabs is not associated with this account.')

        for k, v in account_cfg.items():
            setattr(self, k.replace('-', '_'), v)

        self.account_path = account_path
        self.usage_history = f"{account_path}usage-{account}.pkl"

        cloud_path = os.environ['SKYWAYROOT'] + '/etc/'
        vendor_cfg = utils.load_config('cloud', cloud_path)
        if 'lambdalabs' not in vendor_cfg:
            raise Exception(f'Cloud vendor lambdalabs is undefined.')

        self.vendor = vendor_cfg['lambdalabs']
        self.account_name = account
        self.onpremises = False
        self.post_boot_script = self.account.get('post_boot_script', "")

        self._headers = {
            "Authorization": f"Bearer {self.account['api_key']}",
            "Content-Type": "application/json",
        }

        pem_file_full_path = account_path + self.account['private_key']
        self.my_ssh_private_key = f"~/.my_lambdalabs_ssh_key.pem"
        cmd = f"cp {pem_file_full_path} {self.my_ssh_private_key}; chmod 600 {self.my_ssh_private_key}"
        subprocess.run(cmd, shell=True, text=True, capture_output=True)

    # ------------------------------------------------------------------ #
    # Internal API helpers                                                 #
    # ------------------------------------------------------------------ #

    def _get(self, path):
        resp = requests.get(f"{_API_BASE}/{path}", headers=self._headers)
        resp.raise_for_status()
        return resp.json()

    def _post(self, path, payload):
        resp = requests.post(f"{_API_BASE}/{path}", headers=self._headers, json=payload)
        resp.raise_for_status()
        return resp.json()

    # ------------------------------------------------------------------ #
    # Instance helpers                                                     #
    # ------------------------------------------------------------------ #

    def get_instances(self, status=None):
        """Return all instances for this account, optionally filtered by status."""
        data = self._get("instances").get("data", [])
        if status:
            if isinstance(status, str):
                status = [status]
            data = [i for i in data if i.get("status") in status]
        return data

    def get_instance_name(self, instance):
        return instance.get("name", "")

    def get_instance_user_name(self, instance):
        """Look up owner from the usage DB — Lambda Labs has no instance-level tags."""
        if not os.path.isfile(self.usage_history):
            return ""
        df = pd.read_pickle(self.usage_history)
        row = df.loc[df['InstanceID'] == instance['id']]
        if row.empty:
            return ""
        return row['User'].iloc[0]

    def get_unit_price_instance(self, instance):
        type_name = instance.get("instance_type", {}).get("name", "")
        for node_type in self.vendor['node-types']:
            if self.vendor['node-types'][node_type]['name'] == type_name:
                return self.vendor['node-types'][node_type]['price']
        # fall back to price reported by the API (in cents/hr)
        cents = instance.get("instance_type", {}).get("price_cents_per_hour", -100)
        return cents / 100.0

    def get_unit_price(self, node_type: str):
        if node_type in self.vendor['node-types']:
            return self.vendor['node-types'][node_type]['price']
        return -1.0

    def get_host_ip(self, instance_id):
        data = self._get(f"instances/{instance_id}").get("data", {})
        return data.get("ip", "")

    def get_private_key(self):
        return self.my_ssh_private_key

    # ------------------------------------------------------------------ #
    # list_nodes                                                           #
    # ------------------------------------------------------------------ #

    def list_nodes(self, show_protected_nodes=False, verbose=False):
        instances = self.get_instances()
        nodes = []

        if os.path.isfile(self.usage_history):
            df = pd.read_pickle(self.usage_history)
        else:
            df = pd.DataFrame([], columns=['User', 'InstanceID', 'InstanceType', 'Start', 'End', 'Cost', 'Balance'])

        for instance in instances:
            node_name = self.get_instance_name(instance)
            if not show_protected_nodes and node_name in self.account.get('protected_nodes', []):
                continue
            if instance.get("status") == "terminated":
                continue

            # Lambda gives created_at as ISO string
            created_at_str = instance.get("created_at", "")
            if created_at_str:
                created_at = datetime.fromisoformat(created_at_str.replace('Z', '+00:00'))
                running_time = datetime.now(timezone.utc) - created_at
            else:
                running_time = timedelta(0)

            unit_cost = self.get_unit_price_instance(instance)
            running_cost = running_time.total_seconds() / 3600.0 * unit_cost
            public_ip = instance.get("ip", "")
            type_name = instance.get("instance_type", {}).get("name", "")
            region = instance.get("region", {}).get("name", "")

            row = df.loc[df['InstanceID'] == instance['id']]
            user_name = row['User'].iloc[0] if not row.empty else ""

            nodes.append([node_name, user_name, instance.get("status"),
                          type_name, instance['id'], public_ip, region,
                          running_time, running_cost])

        output_str = ''
        headers = ['Name', 'User', 'Status', 'Type', 'Instance ID', 'Host', 'Region', 'Elapsed Time', 'Running Cost']
        if verbose:
            print(tabulate(nodes, headers=headers, maxcolwidths=None))
            print("")
        else:
            output_str = io.StringIO()
            print(tabulate(nodes, headers=headers), file=output_str)
            print("", file=output_str)
        return nodes, output_str

    # ------------------------------------------------------------------ #
    # create_nodes                                                         #
    # ------------------------------------------------------------------ #

    def create_nodes(self, node_type: str, node_names=[], interactive=False,
                     need_confirmation=True, walltime=None, image_id="", location=""):
        if node_type not in self.vendor['node-types']:
            raise Exception(f'Node type {node_type} is not available in this account.')

        user_name = os.environ['USER']
        user_budget = self.get_budget(user_name=user_name, verbose=False)
        usage, remaining_balance = self.get_cost_and_usage_from_db(user_name=user_name)
        running_cost = self.get_running_cost(verbose=False)
        usage = usage + running_cost
        remaining_balance = user_budget - usage
        unit_price = self.vendor['node-types'][node_type]['price']

        if walltime is None or walltime == "":
            walltime_str = "00:30:00"
        else:
            walltime_str = walltime
        pt = datetime.strptime(walltime_str, "%H:%M:%S")
        walltime_hours = pt.hour + pt.minute / 60 + pt.second / 3600
        walltime_in_minutes = int(pt.hour * 60 + pt.minute + pt.second / 60)
        projected_cost = unit_price * walltime_hours

        if remaining_balance <= 0 or remaining_balance < projected_cost:
            print(f"User budget: ${user_budget:.3f}")
            print(f"+ Usage    : ${usage:.3f}")
            print(f"+ Available: ${remaining_balance:.3f}")
            print(f"The current budget is not sufficient for {walltime_str} at ${unit_price}/hr (projected cost: ${projected_cost:.3f}).")
            return

        if need_confirmation:
            print(f"User budget: ${user_budget:.3f}")
            print(f"+ Usage    : ${usage:.3f}")
            print(f"+ Available: ${remaining_balance:.3f}")
            response = input(f"Do you want to create an instance of type {node_type} (${unit_price}/hr)? (y/n) ")
            if response == 'n':
                return

        node_name = node_names[0]
        count = len(node_names)
        print(Fore.BLUE + f"Allocating {count} instance ...", end="\n")

        instance_type_name = self.vendor['node-types'][node_type]['name']
        ssh_key_names = self.account.get('ssh_key_names', [self.account.get('ssh_key_name', '')])
        if isinstance(ssh_key_names, str):
            ssh_key_names = [ssh_key_names]

        # region fallback: try the configured region first, then others on capacity error
        preferred_region = location if location else self.account.get('region_name', '')
        regions_to_try = [preferred_region] if preferred_region else [None]

        instance = None
        for region_idx, region in enumerate(regions_to_try):
            payload = {
                "instance_type_name": instance_type_name,
                "ssh_key_names": ssh_key_names,
                "name": node_name,
                "quantity": 1,
            }
            if region:
                payload["region_name"] = region
            try:
                result = self._post("instance-operations/launch", payload)
                instance_ids = result.get("data", {}).get("instance_ids", [])
                if not instance_ids:
                    raise RuntimeError(f"Launch returned no instance IDs: {result}")
                instance_id = instance_ids[0]
                if region_idx > 0:
                    print(f"  (using fallback region: {region})")
                break
            except requests.exceptions.HTTPError as e:
                body = {}
                try:
                    body = e.response.json()
                except Exception:
                    pass
                err_code = body.get("error", {}).get("code", "")
                if err_code == "insufficient-capacity":
                    if len(regions_to_try) == 1:
                        # fetch all regions that have this instance type available
                        try:
                            types_data = self._get("instance-types").get("data", {})
                            avail = types_data.get(instance_type_name, {}).get("regions_with_capacity_available", [])
                            fallbacks = [r["name"] for r in avail if r["name"] != region]
                            regions_to_try.extend(fallbacks)
                        except Exception:
                            pass
                    if region_idx < len(regions_to_try) - 1:
                        continue
                    print(f"Failed to create {node_name}: no capacity available for {instance_type_name}.")
                    return {}
                raise

        if instance is None:
            print(f"Failed to create {node_name}.")
            return {}

        # poll until instance reaches 'active'
        print("✓ Waiting for instance to become active...")
        for _ in range(60):
            time.sleep(10)
            info = self._get(f"instances/{instance_id}").get("data", {})
            if info.get("status") == "active":
                instance = info
                break
        else:
            print(f"Instance {node_name} did not become active in time.")
            return {}

        public_ip = instance.get("ip", "")
        launch_time = instance.get("created_at", datetime.now(timezone.utc).isoformat())
        username = self.vendor['username']

        nodes = {node_name: [instance_type_name, launch_time, str(public_ip)]}
        print(f"\n✓ Created instance: {node_name}")

        # record projected usage
        created_at = datetime.fromisoformat(launch_time.replace('Z', '+00:00'))
        running_time = timedelta(hours=pt.hour, minutes=pt.minute, seconds=pt.second)
        projected_running_cost = running_time.total_seconds() / 3600.0 * unit_price
        usage, remaining_balance = self.get_cost_and_usage_from_db(user_name=user_name)
        end_time = created_at + running_time

        data = [user_name, instance_id, instance_type_name, created_at, end_time,
                projected_running_cost, remaining_balance]
        if os.path.isfile(self.usage_history):
            df = pd.read_pickle(self.usage_history)
        else:
            df = pd.DataFrame([], columns=['User', 'InstanceID', 'InstanceType', 'Start', 'End', 'Cost', 'Balance'])
        df = pd.concat([pd.DataFrame([data], columns=df.columns), df], ignore_index=True)
        df.to_pickle(self.usage_history)

        print("✓ Preparing the instance...")
        time.sleep(15)
        try:
            utils.ssh_until_success(
                public_ip,
                username,
                self.my_ssh_private_key,
                f"sudo shutdown -P +{walltime_in_minutes}",
            )
        except RuntimeError as e:
            print(f"SSH setup failed for {node_name}: {str(e)}. Terminating instance to avoid unbounded charges.")
            try:
                self._post("instance-operations/terminate", {"instance_ids": [instance_id]})
            except Exception:
                pass
            nodes.pop(node_name, None)
            traceback.print_exc()
            return nodes

        print(f"✓ To connect to the instance, run:")
        print(f"  ssh -i {self.my_ssh_private_key} -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null {username}@{public_ip}")
        print(f"  skyway_connect --account={self.account_name} -J {node_name}")
        print(f"Instance public IP: {public_ip}")

        if self.post_boot_script:
            script_file = os.environ['SKYWAYROOT'] + "/etc/accounts/" + self.post_boot_script
            script_cmd = utils.script2cmd(script_file)
            cmd = (f"ssh -t -i {self.my_ssh_private_key} -o StrictHostKeyChecking=no "
                   f"-o UserKnownHostsFile=/dev/null {username}@{public_ip} '{script_cmd}'")
            subprocess.run(cmd, shell=True, text=True, capture_output=True)

        return nodes

    # ------------------------------------------------------------------ #
    # connect_node                                                         #
    # ------------------------------------------------------------------ #

    def connect_node(self, instance_ID, separate_terminal=True):
        public_ip = self.get_host_ip(instance_ID)
        if not public_ip:
            print("Could not determine public IP.")
            return
        print(f"✓ Connecting to instance public IP address: {public_ip}")
        username = self.vendor['username']

        port = random.randint(15000, 30000)
        cmd = (f"ssh -i {self.my_ssh_private_key} -o StrictHostKeyChecking=no "
               f"-o UserKnownHostsFile=/dev/null -f -N -L {port}:localhost:{port} {username}@{public_ip}")
        print(f"SSH tunneling to the VM using port = {port}")
        os.system(cmd)

        if separate_terminal:
            cmd = ("gnome-terminal -q --title='Connecting to the node' -- bash -c "
                   f"'module purge; ssh -i {self.my_ssh_private_key} -o StrictHostKeyChecking=no "
                   f"-o UserKnownHostsFile=/dev/null {username}@{public_ip}; exec bash'")
        else:
            cmd = (f"ssh -i {self.my_ssh_private_key} -o StrictHostKeyChecking=no "
                   f"-o UserKnownHostsFile=/dev/null {username}@{public_ip}")
        os.system(cmd)

        return {'private_key': self.my_ssh_private_key, 'login': f"{username}@{public_ip}"}

    def get_node_connection_info(self, instance_ID):
        username = self.vendor['username']
        ip = self.get_host_ip(instance_ID)
        return {'private_key': self.my_ssh_private_key, 'login': f"{username}@{ip}"}

    # ------------------------------------------------------------------ #
    # execute                                                              #
    # ------------------------------------------------------------------ #

    def execute(self, instance_ID: str, **kwargs):
        ip = self.get_host_ip(instance_ID)
        username = self.vendor['username']
        command = " ".join(kwargs.values())
        cmd = (f"ssh -i {self.my_ssh_private_key} -o StrictHostKeyChecking=no "
               f"-o UserKnownHostsFile=/dev/null {username}@{ip} -t '{command}'")
        subprocess.run(cmd, shell=True, text=True, capture_output=True)

    def execute_script(self, instance_ID: str, script_name: str):
        ip = self.get_host_ip(instance_ID)
        username = self.vendor['username']
        script_cmd = utils.script2cmd(script_name)
        cmd = (f"ssh -i {self.my_ssh_private_key} -o StrictHostKeyChecking=no "
               f"-o UserKnownHostsFile=/dev/null {username}@{ip} -t 'eval {script_cmd}'")
        subprocess.run(cmd, shell=True, text=True, capture_output=True)

    # ------------------------------------------------------------------ #
    # destroy_nodes                                                        #
    # ------------------------------------------------------------------ #

    def destroy_nodes(self, node_names=None, IDs=None, need_confirmation=True):
        user_name = os.environ['USER']
        if node_names is None and IDs is None:
            raise ValueError("node_names and IDs cannot be both empty.")

        for instance in self.get_instances(status=['active', 'booting', 'unhealthy']):
            node_name = self.get_instance_name(instance)
            if node_name in self.account.get('protected_nodes', []):
                continue

            check_name = node_names is not None and node_name in node_names
            check_id = IDs is not None and instance['id'] in IDs
            if not (check_name or check_id):
                continue

            instance_user = self.get_instance_user_name(instance)
            if instance_user != user_name:
                print(f"Cannot destroy instance {node_name} created by other users")
                continue

            created_at_str = instance.get("created_at", "")
            created_at = (datetime.fromisoformat(created_at_str.replace('Z', '+00:00'))
                          if created_at_str else datetime.now(timezone.utc))
            running_time = datetime.now(timezone.utc) - created_at
            unit_cost = self.get_unit_price_instance(instance)
            running_cost = running_time.total_seconds() / 3600.0 * unit_cost

            if need_confirmation:
                response = input(
                    f"Do you want to terminate the node {node_name} {instance['id']} "
                    f"(running cost ${running_cost:.5f})? NOTE: Data on the node will be removed. (y/n) "
                )
                if response != 'y':
                    continue

            self._post("instance-operations/terminate", {"instance_ids": [instance['id']]})

            end_time = datetime.now(timezone.utc)
            running_time = end_time - created_at
            running_cost = running_time.total_seconds() / 3600.0 * unit_cost
            usage, remaining_balance = self.get_cost_and_usage_from_db(user_name=user_name)
            type_name = instance.get("instance_type", {}).get("name", "")
            data = [instance_user, instance['id'], type_name, created_at, end_time,
                    running_cost, remaining_balance]

            if os.path.isfile(self.usage_history):
                df = pd.read_pickle(self.usage_history)
            else:
                df = pd.DataFrame([], columns=['User', 'InstanceID', 'InstanceType', 'Start', 'End', 'Cost', 'Balance'])

            if instance['id'] not in df['InstanceID'].values:
                df = pd.concat([pd.DataFrame([data], columns=df.columns), df], ignore_index=True)
            else:
                df.loc[df['InstanceID'] == instance['id'], 'End'] = end_time
            df.to_pickle(self.usage_history)

    # ------------------------------------------------------------------ #
    # stop_nodes  (not supported by Lambda Labs)                          #
    # ------------------------------------------------------------------ #

    def stop_nodes(self, IDs=[], node_names=[], need_confirmation=True):
        print("Lambda Labs does not support stopping (pausing) instances. Use destroy_nodes to terminate.")

    # ------------------------------------------------------------------ #
    # restart_nodes  (reboot running instances)                           #
    # ------------------------------------------------------------------ #

    def restart_nodes(self, IDs=[], node_names=[], need_confirmation=True, walltime=None):
        """Reboot running instances. Lambda Labs has no stopped state,
        so this is a hard reboot rather than a start-from-stopped."""
        if isinstance(node_names, str): node_names = [node_names]
        if isinstance(IDs, str): IDs = [IDs]
        user_name = os.environ['USER']

        if walltime is None or walltime == "":
            walltime_str = "00:30:00"
        else:
            walltime_str = walltime
        pt = datetime.strptime(walltime_str, "%H:%M:%S")
        walltime_in_minutes = int(pt.hour * 60 + pt.minute + pt.second / 60)

        for instance in self.get_instances(status=['active']):
            node_name = self.get_instance_name(instance)
            if node_name in self.account.get('protected_nodes', []):
                continue
            if node_name not in node_names and instance['id'] not in IDs:
                continue

            instance_user = self.get_instance_user_name(instance)
            if instance_user != user_name:
                print(f"Cannot restart instance {node_name} created by other users")
                continue

            unit_price = self.get_unit_price_instance(instance)
            user_budget = self.get_budget(user_name=user_name, verbose=False)
            usage, remaining_balance = self.get_cost_and_usage_from_db(user_name=user_name)
            running_cost = self.get_running_cost(verbose=False)
            usage += running_cost
            remaining_balance = user_budget - usage
            walltime_hours = pt.hour + pt.minute / 60 + pt.second / 3600
            projected_cost = unit_price * walltime_hours

            if remaining_balance <= 0 or remaining_balance < projected_cost:
                print(f"User budget: ${user_budget:.3f}")
                print(f"+ Usage    : ${usage:.3f}")
                print(f"+ Available: ${remaining_balance:.3f}")
                print(f"The current budget is not sufficient for {walltime_str} at ${unit_price}/hr (projected cost: ${projected_cost:.3f}).")
                return

            if need_confirmation:
                type_name = instance.get("instance_type", {}).get("name", "")
                print(f"User budget: ${user_budget:.3f}")
                print(f"+ Usage    : ${usage:.3f}")
                print(f"+ Available: ${remaining_balance:.3f}")
                response = input(f"Do you want to reboot the instance of type {type_name} (${unit_price}/hr)? (y/n) ")
                if response == 'n':
                    return

            print(Fore.BLUE + f"Rebooting instance ...", end=" ")
            self._post("instance-operations/restart", {"instance_ids": [instance['id']]})

            # wait for it to come back active
            for _ in range(30):
                time.sleep(10)
                info = self._get(f"instances/{instance['id']}").get("data", {})
                if info.get("status") == "active":
                    break

            public_ip = self.get_host_ip(instance['id'])
            username = self.vendor['username']
            cmd = (f"ssh -t -i {self.my_ssh_private_key} -o StrictHostKeyChecking=no "
                   f"-o UserKnownHostsFile=/dev/null {username}@{public_ip} "
                   f"'sudo shutdown -P +{walltime_in_minutes}'")
            subprocess.run(cmd, shell=True, text=True, capture_output=True)

            print(f'\nInstance {node_name} is up.')
            print(f"  ssh -i {self.my_ssh_private_key} -o StrictHostKeyChecking=no "
                  f"-o UserKnownHostsFile=/dev/null {username}@{public_ip}")
            print(f"  skyway_connect --account={self.account_name} -J {node_name}")

    # ------------------------------------------------------------------ #
    # Budget / usage                                                       #
    # ------------------------------------------------------------------ #

    def check_valid_user(self, user_name, verbose=False):
        if user_name not in self.users:
            if verbose:
                print(f"{user_name} is not listed in the user group of this account.")
            return False
        if verbose:
            print(tabulate([[user_name, self.users[user_name]['budget']]], headers=['User', 'Budget']))
            print("")
        return True

    def get_budget(self, user_name=None, verbose=True):
        if user_name is not None:
            if user_name not in self.users:
                print(f"{user_name} is not listed in the user group of this account.")
                return -1
            if verbose:
                print(tabulate([[user_name, self.users[user_name]['budget']]], headers=['User', 'Budget']))
                print("")
            return self.users[user_name]['budget']
        else:
            user_info = []
            total_budget = 0.0
            for name in self.users:
                total_budget += float(self.users[name]['budget'])
                if verbose:
                    user_info.append([name, self.users[name]['budget']])
            if verbose:
                print(tabulate(user_info, headers=['User', 'Budget']))
                print(f"Total: ${total_budget}")
            return total_budget

    def get_cost_and_usage_from_db(self, user_name):
        if user_name not in self.users:
            raise Exception(f"{user_name} is not listed in the user group of this account.")
        user_budget = self.users[user_name]['budget']

        if not os.path.isfile(self.usage_history):
            data = [user_name, "--", "--", "00:00:00", "00:00:00", "0.0", user_budget]
            df = pd.DataFrame([], columns=['User', 'InstanceID', 'InstanceType', 'Start', 'End', 'Cost', 'Balance'])
            df = pd.concat([pd.DataFrame([data], columns=df.columns), df], ignore_index=True)
            df.to_pickle(self.usage_history)
            return 0, user_budget

        df = pd.read_pickle(self.usage_history)
        df_user = df.loc[df['User'] == user_name].astype({"Cost": float})
        accumulating_cost = df_user['Cost'].sum()
        user_budget = self.get_budget(user_name=user_name, verbose=False)
        remaining_balance = float(user_budget) - float(accumulating_cost)
        return accumulating_cost, remaining_balance

    def get_usage_history_from_db(self, user_name):
        if user_name not in self.users:
            raise Exception(f"{user_name} is not listed in the user group of this account.")
        user_budget = self.users[user_name]['budget']

        if not os.path.isfile(self.usage_history):
            data = [user_name, "--", "--", "00:00:00", "00:00:00", "0.0", user_budget]
            df = pd.DataFrame([], columns=['User', 'InstanceID', 'InstanceType', 'Start', 'End', 'Cost', 'Balance'])
            df = pd.concat([pd.DataFrame([data], columns=df.columns), df], ignore_index=True)
            df.to_pickle(self.usage_history)
            return 0, user_budget

        df = pd.read_pickle(self.usage_history)
        df_user = df.loc[df['User'] == user_name]
        return df_user[['User', 'InstanceID', 'InstanceType', 'Start', 'End', 'Cost', 'Balance']]

    def get_budget_api(self):
        pass

    # ------------------------------------------------------------------ #
    # Node type / running cost info                                        #
    # ------------------------------------------------------------------ #

    def get_node_types(self):
        node_info = []
        for node_type in self.vendor['node-types']:
            nt = self.vendor['node-types'][node_type]
            if 'gpu' in nt:
                node_info.append([node_type, nt['name'], nt['cores'], nt['memgb'],
                                   nt['gpu'], nt['gpu-type'], nt['price']])
            else:
                node_info.append([node_type, nt['name'], nt['cores'], nt['memgb'], "0", "--", nt['price']])
        print(tabulate(node_info, headers=['Name', 'Instance Type', 'CPU Cores', 'Memory (GB)',
                                           'GPU', 'GPU Type', 'Per-hour Cost ($)']))
        print("")

    def get_group_members(self):
        user_info = [[user, self.users[user]['budget']] for user in self.users]
        print(tabulate(user_info, headers=['User', 'Budget']))
        print("")

    def get_running_nodes(self, verbose=False):
        nodes = []
        for instance in self.get_instances(status=['active']):
            type_name = instance.get("instance_type", {}).get("name", "")
            nodes.append([self.get_instance_name(instance), instance.get("status"),
                          type_name, instance['id']])
        if verbose:
            print(tabulate(nodes, headers=['Name', 'Status', 'Type', 'Instance ID']))
            print("")
        return nodes

    def get_running_cost(self, verbose=True):
        user_name = os.environ['USER']
        nodes = []
        total_cost = 0.0

        if os.path.isfile(self.usage_history):
            df = pd.read_pickle(self.usage_history)
        else:
            df = pd.DataFrame([], columns=['User', 'InstanceID', 'InstanceType', 'Start', 'End', 'Cost', 'Balance'])

        for instance in self.get_instances(status=['active']):
            if self.get_instance_name(instance) in self.account.get('protected_nodes', []):
                continue
            row = df.loc[df['InstanceID'] == instance['id']]
            if not row.empty and row['User'].iloc[0] != user_name:
                continue

            created_at_str = instance.get("created_at", "")
            if not created_at_str:
                continue
            created_at = datetime.fromisoformat(created_at_str.replace('Z', '+00:00'))
            running_time = datetime.now(timezone.utc) - created_at
            unit_cost = self.get_unit_price_instance(instance)
            running_cost = running_time.total_seconds() / 3600.0 * unit_cost
            total_cost += running_cost
            type_name = instance.get("instance_type", {}).get("name", "")
            nodes.append([self.get_instance_name(instance), instance.get("status"),
                          type_name, instance['id'], running_time, running_cost])

        if verbose:
            print(tabulate(nodes, headers=['Name', 'Status', 'Type', 'Instance ID', 'ElapsedTime', 'RunningCost']))
        return total_cost
