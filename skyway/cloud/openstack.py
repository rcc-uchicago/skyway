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

from .core import Cloud
from .. import utils

from colorama import Fore
import pandas as pd

import openstack
import openstack.exceptions


class OPENSTACK(Cloud):

    def __init__(self, account):
        account_path = os.environ['SKYWAYROOT'] + '/etc/accounts/'
        account_cfg = utils.load_config(account, account_path)
        if account_cfg['cloud'] != 'openstack':
            raise Exception(f'Service provider openstack is not associated with this account.')

        for k, v in account_cfg.items():
            setattr(self, k.replace('-', '_'), v)

        self.account_path = account_path
        self.usage_history = f"{account_path}usage-{account}.pkl"

        cloud_path = os.environ['SKYWAYROOT'] + '/etc/'
        vendor_cfg = utils.load_config('cloud', cloud_path)
        if 'openstack' not in vendor_cfg:
            raise Exception(f'Cloud vendor openstack is undefined.')

        self.vendor = vendor_cfg['openstack']
        self.account_name = account
        self.onpremises = False
        self.post_boot_script = self.account.get('post_boot_script', "")

        self.conn = openstack.connect(
            auth_url=self.account['auth_url'],
            project_name=self.account['project_name'],
            username=self.account['username'],
            password=self.account['password'],
            user_domain_name=self.account.get('user_domain_name', 'Default'),
            project_domain_name=self.account.get('project_domain_name', 'Default'),
            region_name=self.account.get('region_name', ''),
        )

        pem_file_full_path = account_path + self.account['private_key']
        self.my_ssh_private_key = f"~/.my_openstack_ssh_key.pem"
        cmd = f"cp {pem_file_full_path} {self.my_ssh_private_key}; chmod 600 {self.my_ssh_private_key}"
        subprocess.run(cmd, shell=True, text=True, capture_output=True)

    # ------------------------------------------------------------------ #
    # Instance helpers                                                     #
    # ------------------------------------------------------------------ #

    def get_instances(self, status=None):
        servers = list(self.conn.compute.servers())
        if status:
            if isinstance(status, str):
                status = [status]
            servers = [s for s in servers if s.status in status]
        return servers

    def get_instance_name(self, server):
        return server.metadata.get('Name', server.name)

    def get_instance_user_name(self, server):
        return server.metadata.get('User', '')

    def get_unit_price_instance(self, server):
        flavor_name = server.flavor.get('original_name', '') if isinstance(server.flavor, dict) else ''
        for node_type in self.vendor['node-types']:
            if self.vendor['node-types'][node_type]['name'] == flavor_name:
                return self.vendor['node-types'][node_type]['price']
        return -1.0

    def get_unit_price(self, node_type: str):
        if node_type in self.vendor['node-types']:
            return self.vendor['node-types'][node_type]['price']
        return -1.0

    def get_host_ip(self, server_id):
        """Return the floating IP, falling back to the first fixed IPv4 address."""
        server = self.conn.compute.get_server(server_id)
        for network_addrs in server.addresses.values():
            for addr in network_addrs:
                if addr.get('OS-EXT-IPS:type') == 'floating':
                    return addr['addr']
        for network_addrs in server.addresses.values():
            for addr in network_addrs:
                if addr.get('version') == 4:
                    return addr['addr']
        return ''

    def get_private_key(self):
        return self.my_ssh_private_key

    # ------------------------------------------------------------------ #
    # list_nodes                                                           #
    # ------------------------------------------------------------------ #

    def list_nodes(self, show_protected_nodes=False, verbose=False):
        servers = self.get_instances()
        nodes = []

        if os.path.isfile(self.usage_history):
            df = pd.read_pickle(self.usage_history)
        else:
            df = pd.DataFrame([], columns=['User', 'InstanceID', 'InstanceType', 'Start', 'End', 'Cost', 'Balance'])

        for server in servers:
            node_name = self.get_instance_name(server)
            if not show_protected_nodes and node_name in self.account.get('protected_nodes', []):
                continue
            if server.status == 'DELETED':
                continue

            created_at = datetime.fromisoformat(server.created_at.replace('Z', '+00:00'))
            if server.status == 'ACTIVE':
                running_time = datetime.now(timezone.utc) - created_at
            else:
                df_node = df.loc[df['InstanceID'] == server.id]
                if df_node.empty:
                    continue
                end_time = pd.to_datetime(df_node['End'].iloc[0], format='%Y-%m-%dT%H:%M:%S.%f%z')
                running_time = end_time - created_at

            unit_cost = self.get_unit_price_instance(server)
            running_cost = running_time.total_seconds() / 3600.0 * unit_cost
            public_ip = self.get_host_ip(server.id)
            flavor_name = server.flavor.get('original_name', '') if isinstance(server.flavor, dict) else ''
            user_name = self.get_instance_user_name(server)

            nodes.append([node_name, user_name, server.status, flavor_name, server.id,
                          public_ip, running_time, running_cost])

        output_str = ''
        headers = ['Name', 'User', 'Status', 'Type', 'Instance ID', 'Host', 'Elapsed Time', 'Running Cost']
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

        flavor_name = self.vendor['node-types'][node_type]['name']
        flavor = self.conn.compute.find_flavor(flavor_name)
        if flavor is None:
            print(f"Flavor {flavor_name} not found in OpenStack.")
            return {}

        vm_image_name = self.account.get('image_name', self.vendor.get('image-name', ''))
        if image_id:
            image = self.conn.compute.get_image(image_id)
        else:
            image = self.conn.compute.find_image(vm_image_name)
        if image is None:
            print(f"Image {vm_image_name} not found in OpenStack.")
            return {}

        network = self.conn.network.find_network(self.account['network_name'])
        if network is None:
            print(f"Network {self.account['network_name']} not found.")
            return {}

        # security groups: accept either a list or a single string
        sg_cfg = self.account.get('security_groups', self.account.get('security_group', 'default'))
        if isinstance(sg_cfg, str):
            sg_cfg = [sg_cfg]
        security_groups = [{'name': sg} for sg in sg_cfg]

        # availability zone fallback
        preferred_az = location if location else self.account.get('availability_zone', '')
        azs_to_try = [preferred_az] if preferred_az else [None]

        server = None
        for az_idx, az in enumerate(azs_to_try):
            create_kwargs = dict(
                name=node_name,
                image_id=image.id,
                flavor_id=flavor.id,
                networks=[{'uuid': network.id}],
                security_groups=security_groups,
                key_name=self.account['keypair_name'],
                metadata={'Name': node_name, 'User': user_name},
            )
            if az:
                create_kwargs['availability_zone'] = az
            try:
                server = self.conn.compute.create_server(**create_kwargs)
                server = self.conn.compute.wait_for_server(server)
                if az_idx > 0:
                    print(f"  (using fallback AZ: {az})")
                break
            except openstack.exceptions.HttpException as e:
                if 'No valid host' in str(e) or e.status_code in (400, 503):
                    if len(azs_to_try) == 1:
                        all_azs = [
                            az_info.zone_name
                            for az_info in self.conn.compute.availability_zones()
                            if az_info.state.get('available', False) and az_info.zone_name != 'internal'
                        ]
                        azs_to_try.extend(z for z in all_azs if z != az)
                else:
                    raise

        if server is None:
            print(f"Failed to create {node_name} in any available AZ.")
            return {}

        nodes = {}
        username = self.vendor['username']
        public_ip = self.get_host_ip(server.id)
        launch_time = server.created_at  # ISO string from OpenStack

        nodes[node_name] = [flavor_name, launch_time, str(public_ip)]
        print(f"\n✓ Created instance: {node_name}")

        # record projected usage
        created_at = datetime.fromisoformat(launch_time.replace('Z', '+00:00'))
        running_time = timedelta(hours=pt.hour, minutes=pt.minute, seconds=pt.second)
        projected_running_cost = running_time.total_seconds() / 3600.0 * unit_price
        usage, remaining_balance = self.get_cost_and_usage_from_db(user_name=user_name)
        end_time = created_at + running_time

        data = [user_name, server.id, flavor_name, created_at, end_time, projected_running_cost, remaining_balance]
        if os.path.isfile(self.usage_history):
            df = pd.read_pickle(self.usage_history)
        else:
            df = pd.DataFrame([], columns=['User', 'InstanceID', 'InstanceType', 'Start', 'End', 'Cost', 'Balance'])
        df = pd.concat([pd.DataFrame([data], columns=df.columns), df], ignore_index=True)
        df.to_pickle(self.usage_history)

        print("✓ Preparing the instance...")
        time.sleep(30)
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
                self.conn.compute.delete_server(server.id, force=True)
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

        for server in self.get_instances(status=['ACTIVE', 'SHUTOFF']):
            node_name = self.get_instance_name(server)
            if node_name in self.account.get('protected_nodes', []):
                continue

            check_name = node_names is not None and node_name in node_names
            check_id = IDs is not None and server.id in IDs
            if not (check_name or check_id):
                continue

            server_user = self.get_instance_user_name(server)
            if server_user != user_name:
                print(f"Cannot destroy instance {node_name} created by other users")
                continue

            created_at = datetime.fromisoformat(server.created_at.replace('Z', '+00:00'))
            running_time = datetime.now(timezone.utc) - created_at
            unit_cost = self.get_unit_price_instance(server)
            running_cost = running_time.total_seconds() / 3600.0 * unit_cost

            if need_confirmation:
                response = input(
                    f"Do you want to terminate the node {node_name} {server.id} "
                    f"(running cost ${running_cost:.5f})? NOTE: Data on the node will be removed. (y/n) "
                )
                if response != 'y':
                    continue

            self.conn.compute.delete_server(server.id, force=True)
            self.conn.compute.wait_for_delete(server)

            end_time = datetime.now(timezone.utc)
            running_time = end_time - created_at
            running_cost = running_time.total_seconds() / 3600.0 * unit_cost
            usage, remaining_balance = self.get_cost_and_usage_from_db(user_name=user_name)
            flavor_name = server.flavor.get('original_name', '') if isinstance(server.flavor, dict) else ''
            data = [server_user, server.id, flavor_name, created_at, end_time, running_cost, remaining_balance]

            if os.path.isfile(self.usage_history):
                df = pd.read_pickle(self.usage_history)
            else:
                df = pd.DataFrame([], columns=['User', 'InstanceID', 'InstanceType', 'Start', 'End', 'Cost', 'Balance'])

            if server.id not in df['InstanceID'].values:
                df = pd.concat([pd.DataFrame([data], columns=df.columns), df], ignore_index=True)
            else:
                df.loc[df['InstanceID'] == server.id, 'End'] = end_time
            df.to_pickle(self.usage_history)

    # ------------------------------------------------------------------ #
    # stop_nodes                                                           #
    # ------------------------------------------------------------------ #

    def stop_nodes(self, IDs=[], node_names=[], need_confirmation=True):
        if isinstance(node_names, str): node_names = [node_names]
        if isinstance(IDs, str): IDs = [IDs]
        user_name = os.environ['USER']

        for server in self.get_instances(status=['ACTIVE']):
            node_name = self.get_instance_name(server)
            if node_name in self.account.get('protected_nodes', []):
                continue
            if node_name not in node_names and server.id not in IDs:
                continue

            server_user = self.get_instance_user_name(server)
            if server_user != user_name:
                print(f"Cannot stop instance {node_name} created by other users")
                continue

            self.conn.compute.stop_server(server.id)
            self.conn.compute.wait_for_server(server, status='SHUTOFF')

            end_time = datetime.now(timezone.utc)
            created_at = datetime.fromisoformat(server.created_at.replace('Z', '+00:00'))
            running_time = end_time - created_at
            unit_cost = self.get_unit_price_instance(server)
            running_cost = running_time.total_seconds() / 3600.0 * unit_cost
            usage, remaining_balance = self.get_cost_and_usage_from_db(user_name=user_name)
            flavor_name = server.flavor.get('original_name', '') if isinstance(server.flavor, dict) else ''
            data = [server_user, server.id, flavor_name, created_at, end_time, running_cost, remaining_balance]

            if os.path.isfile(self.usage_history):
                df = pd.read_pickle(self.usage_history)
            else:
                df = pd.DataFrame([], columns=['User', 'InstanceID', 'InstanceType', 'Start', 'End', 'Cost', 'Balance'])

            if server.id not in df['InstanceID'].values:
                df = pd.concat([pd.DataFrame([data], columns=df.columns), df], ignore_index=True)
            else:
                df.loc[df['InstanceID'] == server.id, 'End'] = end_time
            df.to_pickle(self.usage_history)

    # ------------------------------------------------------------------ #
    # restart_nodes                                                        #
    # ------------------------------------------------------------------ #

    def restart_nodes(self, IDs=[], node_names=[], need_confirmation=True, walltime=None):
        if isinstance(node_names, str): node_names = [node_names]
        if isinstance(IDs, str): IDs = [IDs]
        user_name = os.environ['USER']

        if walltime is None or walltime == "":
            walltime_str = "00:30:00"
        else:
            walltime_str = walltime
        pt = datetime.strptime(walltime_str, "%H:%M:%S")
        walltime_in_minutes = int(pt.hour * 60 + pt.minute + pt.second / 60)

        for server in self.get_instances(status=['SHUTOFF']):
            node_name = self.get_instance_name(server)
            if node_name in self.account.get('protected_nodes', []):
                continue
            if node_name not in node_names and server.id not in IDs:
                continue

            server_user = self.get_instance_user_name(server)
            if server_user != user_name:
                print(f"Cannot restart instance {node_name} created by other users")
                continue

            user_budget = self.get_budget(user_name=user_name, verbose=False)
            usage, remaining_balance = self.get_cost_and_usage_from_db(user_name=user_name)
            running_cost = self.get_running_cost(verbose=False)
            usage += running_cost
            remaining_balance = user_budget - usage
            unit_price = self.get_unit_price_instance(server)
            walltime_hours = pt.hour + pt.minute / 60 + pt.second / 3600
            projected_cost = unit_price * walltime_hours

            if remaining_balance <= 0 or remaining_balance < projected_cost:
                print(f"User budget: ${user_budget:.3f}")
                print(f"+ Usage    : ${usage:.3f}")
                print(f"+ Available: ${remaining_balance:.3f}")
                print(f"The current budget is not sufficient for {walltime_str} at ${unit_price}/hr (projected cost: ${projected_cost:.3f}).")
                return

            if need_confirmation:
                flavor_name = server.flavor.get('original_name', '') if isinstance(server.flavor, dict) else ''
                print(f"User budget: ${user_budget:.3f}")
                print(f"+ Usage    : ${usage:.3f}")
                print(f"+ Available: ${remaining_balance:.3f}")
                response = input(f"Do you want to restart the instance of type {flavor_name} (${unit_price}/hr)? (y/n) ")
                if response == 'n':
                    return

            print(Fore.BLUE + f"Starting an instance ...", end=" ")
            self.conn.compute.start_server(server.id)
            self.conn.compute.wait_for_server(server, status='ACTIVE')
            time.sleep(30)

            username = self.vendor['username']
            public_ip = self.get_host_ip(server.id)
            cmd = (f"ssh -t -i {self.my_ssh_private_key} -o StrictHostKeyChecking=no "
                   f"-o UserKnownHostsFile=/dev/null {username}@{public_ip} "
                   f"'sudo shutdown -P +{walltime_in_minutes}'")
            subprocess.run(cmd, shell=True, text=True, capture_output=True)

            print(f'\nInstance {node_name} is up.')
            print("To connect to the instance, run:")
            print(f"  ssh -i {self.my_ssh_private_key} -o StrictHostKeyChecking=no "
                  f"-o UserKnownHostsFile=/dev/null {username}@{public_ip}")
            print(f"  skyway_connect --account={self.account_name} -J {node_name}")

            end_time = datetime.now(timezone.utc)
            created_at = datetime.fromisoformat(server.created_at.replace('Z', '+00:00'))
            running_time = end_time - created_at
            running_cost = running_time.total_seconds() / 3600.0 * unit_price
            usage, remaining_balance = self.get_cost_and_usage_from_db(user_name=user_name)
            flavor_name = server.flavor.get('original_name', '') if isinstance(server.flavor, dict) else ''
            data = [server_user, server.id, flavor_name, created_at, end_time, running_cost, remaining_balance]

            if os.path.isfile(self.usage_history):
                df = pd.read_pickle(self.usage_history)
            else:
                df = pd.DataFrame([], columns=['User', 'InstanceID', 'InstanceType', 'Start', 'End', 'Cost', 'Balance'])

            if server.id not in df['InstanceID'].values:
                df = pd.concat([pd.DataFrame([data], columns=df.columns), df], ignore_index=True)
            else:
                df.loc[df['InstanceID'] == server.id, 'End'] = end_time
            df.to_pickle(self.usage_history)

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
        print(tabulate(node_info, headers=['Name', 'Instance Type', 'CPU Cores', 'Memory (GB)', 'GPU', 'GPU Type', 'Per-hour Cost ($)']))
        print("")

    def get_group_members(self):
        user_info = [[user, self.users[user]['budget']] for user in self.users]
        print(tabulate(user_info, headers=['User', 'Budget']))
        print("")

    def get_running_nodes(self, verbose=False):
        nodes = []
        for server in self.get_instances(status=['ACTIVE']):
            flavor_name = server.flavor.get('original_name', '') if isinstance(server.flavor, dict) else ''
            nodes.append([self.get_instance_name(server), server.status, flavor_name, server.id])
        if verbose:
            print(tabulate(nodes, headers=['Name', 'Status', 'Type', 'Instance ID']))
            print("")
        return nodes

    def get_running_cost(self, verbose=True):
        user_name = os.environ['USER']
        nodes = []
        total_cost = 0.0
        for server in self.get_instances(status=['ACTIVE']):
            if self.get_instance_name(server) in self.account.get('protected_nodes', []):
                continue
            if self.get_instance_user_name(server) != user_name:
                continue
            created_at = datetime.fromisoformat(server.created_at.replace('Z', '+00:00'))
            running_time = datetime.now(timezone.utc) - created_at
            unit_cost = self.get_unit_price_instance(server)
            running_cost = running_time.total_seconds() / 3600.0 * unit_cost
            total_cost += running_cost
            flavor_name = server.flavor.get('original_name', '') if isinstance(server.flavor, dict) else ''
            nodes.append([self.get_instance_name(server), server.status, flavor_name,
                          server.id, running_time, running_cost])
        if verbose:
            print(tabulate(nodes, headers=['Name', 'Status', 'Type', 'Instance ID', 'ElapsedTime', 'RunningCost']))
        return total_cost
