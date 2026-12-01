# Copyright (c) 2019-2024 The University of Chicago.
# Part of skyway, released under the BSD 3-Clause License.

# Maintainer: Trung Nguyen

"""@package docstring
Documentation for IBM Class
"""

from datetime import datetime, timezone, timedelta
import io
import os
import subprocess
import time
import traceback
from tabulate import tabulate

from .core import Cloud
from .. import utils

from colorama import Fore
import pandas as pd

from ibm_vpc import VpcV1
from ibm_cloud_sdk_core.authenticators import IAMAuthenticator


class IBM(Cloud):
    """IBM VPC backend for Skyway."""

    def __init__(self, account):
        account_path = os.environ['SKYWAYROOT'] + '/etc/accounts/'
        account_cfg = utils.load_config(account, account_path)
        if account_cfg['cloud'] != 'ibm':
            raise Exception(f'Service provider ibm is not associated with this account.')

        for k, v in account_cfg.items():
            setattr(self, k.replace('-', '_'), v)

        self.account_path = account_path
        self.account_name = account
        self.onpremises = False
        self.post_boot_script = self.account.get('post_boot_script', '')

        authenticator = IAMAuthenticator(self.account['api_key'])
        self.vpc_service = VpcV1(authenticator=authenticator)
        region = self.account['region']
        self.vpc_service.set_service_url(f"https://{region}.iaas.cloud.ibm.com/v1")

        self.usage_history = f"{account_path}usage-{account}.pkl"

        cloud_path = os.environ['SKYWAYROOT'] + '/etc/'
        vendor_cfg = utils.load_config('cloud', cloud_path)
        if 'ibm' not in vendor_cfg:
            raise Exception(f'Cloud vendor ibm is undefined.')

        self.vendor = vendor_cfg['ibm']

        pem_file_full_path = account_path + self.account['private_key']
        self.my_ssh_private_key = f"~/.my_ibm_ssh_key.pem"
        cmd = f"cp {pem_file_full_path} {self.my_ssh_private_key}; chmod 400 {self.my_ssh_private_key}"
        subprocess.run(cmd, shell=True, text=True, capture_output=True)

    def _get_ssh_key_id(self):
        response = self.vpc_service.list_keys().get_result()
        for key in response.get('keys', []):
            if key['name'] == self.account['key_name']:
                return key['id']
        raise Exception(f"SSH key '{self.account['key_name']}' not found in IBM Cloud account.")

    def _get_floating_ip_for_instance(self, instance_id):
        """Return the floating IP address for an instance's primary NIC, or empty string."""
        try:
            nic_response = self.vpc_service.list_instance_network_interfaces(
                instance_id=instance_id
            ).get_result()
            nics = nic_response.get('network_interfaces', [])
            if not nics:
                return ''
            nic_id = nics[0]['id']
            fip_response = self.vpc_service.list_instance_network_interface_floating_ips(
                instance_id=instance_id,
                network_interface_id=nic_id
            ).get_result()
            fips = fip_response.get('floating_ips', [])
            if fips:
                return fips[0]['address']
        except Exception:
            pass
        return ''

    def _release_floating_ips_for_instance(self, instance_id):
        """Delete all floating IPs associated with the instance's primary NIC."""
        try:
            nic_response = self.vpc_service.list_instance_network_interfaces(
                instance_id=instance_id
            ).get_result()
            nics = nic_response.get('network_interfaces', [])
            if not nics:
                return
            nic_id = nics[0]['id']
            fip_response = self.vpc_service.list_instance_network_interface_floating_ips(
                instance_id=instance_id,
                network_interface_id=nic_id
            ).get_result()
            for fip in fip_response.get('floating_ips', []):
                self.vpc_service.delete_floating_ip(id=fip['id'])
        except Exception as e:
            print(f"Warning: could not release floating IP: {e}")

    def _get_user_from_db(self, instance_id):
        if not os.path.isfile(self.usage_history):
            return ''
        df = pd.read_pickle(self.usage_history)
        rows = df.loc[df['InstanceID'] == instance_id]
        if rows.empty:
            return ''
        return rows.iloc[0]['User']

    def list_nodes(self, show_protected_nodes=False, verbose=False):
        response = self.vpc_service.list_instances().get_result()
        instances = response.get('instances', [])
        nodes = []

        df = pd.read_pickle(self.usage_history) if os.path.isfile(self.usage_history) else None

        for inst in instances:
            if inst['status'] == 'deleting':
                continue

            node_name = inst['name']
            public_ip = self._get_floating_ip_for_instance(inst['id'])
            user_name = self._get_user_from_db(inst['id'])
            profile_name = inst['profile']['name']

            running_time = timedelta(0)
            running_cost = 0.0
            if df is not None:
                df_node = df.loc[df['InstanceID'] == inst['id']]
                if inst['status'] == 'running' and not df_node.empty:
                    try:
                        start = datetime.fromisoformat(str(df_node.iloc[0]['Start']))
                        running_time = datetime.now(timezone.utc) - start
                    except Exception:
                        pass
                instance_unit_cost = self.get_unit_price_instance(profile_name)
                running_cost = running_time.total_seconds() / 3600.0 * instance_unit_cost

            nodes.append([node_name, user_name, inst['status'], profile_name,
                          inst['id'], public_ip, running_time, running_cost])

        output_str = ''
        if verbose:
            print(tabulate(nodes, headers=['Name', 'User', 'Status', 'Type', 'Instance ID',
                                           'Host', 'Elapsed Time', 'Running Cost'], maxcolwidths=None))
            print('')
        else:
            output_str = io.StringIO()
            print(tabulate(nodes, headers=['Name', 'User', 'Status', 'Type', 'Instance ID',
                                           'Host', 'Elapsed Time', 'Running Cost'], maxcolwidths=None),
                  file=output_str)
            print('', file=output_str)
        return nodes, output_str

    def create_nodes(self, node_type: str, node_names=[], interactive=False,
                     need_confirmation=True, walltime=None, image_id='', location=''):
        if node_type not in self.vendor['node-types']:
            raise Exception(f'Node type {node_type} is not available in this account.')

        user_name = os.environ['USER']
        user_budget = self.get_budget(user_name=user_name, verbose=False)
        usage, remaining_balance = self.get_cost_and_usage_from_db(user_name=user_name)
        running_cost_now = self.get_running_cost(verbose=False)
        usage += running_cost_now
        remaining_balance = user_budget - usage
        unit_price = self.vendor['node-types'][node_type]['price']

        if need_confirmation:
            print(f"User budget: ${user_budget:.3f}")
            print(f"+ Usage    : ${usage:.3f}")
            print(f"+ Available: ${remaining_balance:.3f}")
            if remaining_balance <= 0:
                print("The current budget is not sufficient for this request.")
                return {}
            response = input(f"Do you want to create an instance of type {node_type} (${unit_price}/hr)? (y/n) ")
            if response == 'n':
                return {}

        node_name = node_names[0]
        count = len(node_names)
        print(Fore.BLUE + f"Allocating {count} instance ...", end='\n')

        vm_image = self.account['image_id']
        if image_id:
            vm_image = image_id

        profile_name = self.vendor['node-types'][node_type]['name']
        subnet_id = self.account['subnet_id']
        region = self.account['region']
        ssh_key_id = self._get_ssh_key_id()

        if location:
            zones_to_try = [location]
        else:
            zones_to_try = [f"{region}-1", f"{region}-2", f"{region}-3"]

        instance = None
        for zone_idx, zone_name in enumerate(zones_to_try):
            print(f"\nLocation: {zone_name}\n")
            instance_prototype = {
                'name': node_name,
                'profile': {'name': profile_name},
                'image': {'id': vm_image},
                'primary_network_interface': {'subnet': {'id': subnet_id}},
                'zone': {'name': zone_name},
                'keys': [{'id': ssh_key_id}],
            }
            try:
                resp = self.vpc_service.create_instance(
                    instance_prototype=instance_prototype
                ).get_result()
                instance_id = resp['id']

                for _ in range(60):
                    time.sleep(10)
                    status_resp = self.vpc_service.get_instance(id=instance_id).get_result()
                    if status_resp['status'] == 'running':
                        instance = status_resp
                        break
                    if status_resp['status'] == 'failed':
                        raise Exception(f"Instance {instance_id} entered failed state.")

                if instance is not None:
                    if zone_idx > 0:
                        print(f"  (using fallback zone: {zone_name})")
                    break
            except Exception as e:
                err_str = str(e)
                if any(k in err_str for k in ('insufficient_capacity', 'over_quota', '400', '429')):
                    print(f"- Zone {zone_name}: {profile_name} not available.")
                else:
                    print(f"- Zone {zone_name}: {e}")
                if zone_idx == 0 and len(zones_to_try) > 1:
                    print("  Retrying in other zones:")

        if instance is None:
            print(f"Failed to create {node_name} in any available zone.")
            return {}

        nic_id = instance['primary_network_interface']['id']
        unique_fip_name = f"fip-{node_name}-{int(time.time())}"
        fip_response = self.vpc_service.create_floating_ip(
            floating_ip_prototype={
                'name': unique_fip_name,
                'target': {'id': nic_id},
            }
        ).get_result()
        public_ip = fip_response['address']

        if walltime is None or walltime == '':
            walltime_str = '00:30:00'
        else:
            walltime_str = walltime
        pt = datetime.strptime(walltime_str, '%H:%M:%S')
        walltime_in_minutes = int(pt.hour * 60 + pt.minute + pt.second / 60)

        launch_time = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f%z')
        nodes = {node_name: [profile_name, launch_time, str(public_ip)]}

        print(f"\n✓ Created instance: {node_name}")

        running_time_delta = timedelta(hours=pt.hour, minutes=pt.minute, seconds=pt.second)
        instance_unit_cost = self.get_unit_price_instance(profile_name)
        projected_cost = running_time_delta.total_seconds() / 3600.0 * instance_unit_cost
        usage, remaining_balance = self.get_cost_and_usage_from_db(user_name=user_name)
        end_time = datetime.now(timezone.utc) + running_time_delta

        data = [user_name, instance['id'], profile_name, launch_time, end_time, projected_cost, remaining_balance]

        if os.path.isfile(self.usage_history):
            df = pd.read_pickle(self.usage_history)
        else:
            df = pd.DataFrame([], columns=['User', 'InstanceID', 'InstanceType', 'Start', 'End', 'Cost', 'Balance'])

        df = pd.concat([pd.DataFrame([data], columns=df.columns), df], ignore_index=True)
        df.to_pickle(self.usage_history)

        username = self.vendor['username']
        print('✓ Preparing the instance...')
        time.sleep(30)
        try:
            utils.ssh_until_success(
                public_ip,
                username,
                self.my_ssh_private_key,
                f"sudo shutdown -P +{walltime_in_minutes}",
            )
        except RuntimeError as e:
            print(f"SSH setup failed for {node_name}: {e}. Terminating instance.")
            try:
                self._release_floating_ips_for_instance(instance['id'])
                self.vpc_service.delete_instance(id=instance['id'])
            except Exception:
                pass
            nodes.pop(node_name, None)
            traceback.print_exc()
            return nodes

        print(f"✓ To connect to the instance, run:")
        print(f"  skyway_connect --account={self.account_name} -J {node_name}")
        print(f"  ssh -i {self.my_ssh_private_key} -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null {username}@{public_ip}")
        print(f"Instance public IP: {public_ip}")

        if self.post_boot_script:
            script_file = os.environ['SKYWAYROOT'] + '/etc/accounts/' + self.post_boot_script
            script_cmd = utils.script2cmd(script_file)
            cmd = f"ssh -t -i {self.my_ssh_private_key} -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null {username}@{public_ip} '{script_cmd}'"
            subprocess.run(cmd, shell=True, text=True, capture_output=True)

        return nodes

    def destroy_nodes(self, node_names=None, IDs=None, need_confirmation=True):
        user_name = os.environ['USER']

        if node_names is None and IDs is None:
            raise ValueError('node_names and IDs cannot be both empty.')

        response = self.vpc_service.list_instances().get_result()
        avail_instances = [i for i in response.get('instances', [])
                           if i['status'] in ('running', 'stopped')]

        for inst in avail_instances:
            check_name = node_names is not None and inst['name'] in node_names
            check_id = IDs is not None and inst['id'] in IDs
            if not (check_name or check_id):
                continue

            inst_user = self._get_user_from_db(inst['id'])
            if inst_user and inst_user != user_name:
                print(f"Cannot terminate instance {inst['name']} created by other users")
                continue

            df = pd.read_pickle(self.usage_history) if os.path.isfile(self.usage_history) \
                else pd.DataFrame(columns=['User', 'InstanceID', 'InstanceType', 'Start', 'End', 'Cost', 'Balance'])
            df_node = df.loc[df['InstanceID'] == inst['id']]

            instance_unit_cost = self.get_unit_price_instance(inst['profile']['name'])
            running_cost = 0.0
            if not df_node.empty:
                try:
                    start = datetime.fromisoformat(str(df_node.iloc[0]['Start']))
                    running_time = datetime.now(timezone.utc) - start
                    running_cost = running_time.total_seconds() / 3600.0 * instance_unit_cost
                except Exception:
                    pass

            if need_confirmation:
                resp_inp = input(f"Do you want to terminate {inst['id']} (running cost ${running_cost:0.5f})? "
                                 f"NOTE: Data on the node will be removed. (y/n) ")
                if resp_inp != 'y':
                    continue

            self._release_floating_ips_for_instance(inst['id'])
            self.vpc_service.delete_instance(id=inst['id'])

            end_time = datetime.now(timezone.utc)
            eff_user = inst_user or user_name
            usage, remaining_balance = self.get_cost_and_usage_from_db(user_name=eff_user)

            start_val = df_node.iloc[0]['Start'] if not df_node.empty else end_time
            data = [eff_user, inst['id'], inst['profile']['name'], start_val, end_time, running_cost, remaining_balance]

            if os.path.isfile(self.usage_history):
                df = pd.read_pickle(self.usage_history)
            else:
                df = pd.DataFrame([], columns=['User', 'InstanceID', 'InstanceType', 'Start', 'End', 'Cost', 'Balance'])

            if inst['id'] not in df['InstanceID'].values:
                df = pd.concat([pd.DataFrame([data], columns=df.columns), df], ignore_index=True)
            else:
                df.loc[df['InstanceID'] == inst['id'], 'End'] = end_time
                df.loc[df['InstanceID'] == inst['id'], 'Cost'] = running_cost
            df.to_pickle(self.usage_history)

    def stop_nodes(self, IDs=[], node_names=[], need_confirmation=True):
        if isinstance(node_names, str):
            node_names = [node_names]
        if isinstance(IDs, str):
            IDs = [IDs]

        response = self.vpc_service.list_instances().get_result()
        running = [i for i in response.get('instances', []) if i['status'] == 'running']

        for inst in running:
            if inst['id'] not in IDs and inst['name'] not in node_names:
                continue
            inst_user = self._get_user_from_db(inst['id'])
            if inst_user and inst_user != os.environ['USER']:
                print(f"Cannot stop instance {inst['name']} created by other users")
                continue
            self.vpc_service.create_instance_action(instance_id=inst['id'], type='stop')

    def restart_nodes(self, IDs=[], node_names=[], need_confirmation=True, walltime=None):
        if isinstance(node_names, str):
            node_names = [node_names]
        if isinstance(IDs, str):
            IDs = [IDs]

        if walltime is None or walltime == '':
            walltime_str = '00:30:00'
        else:
            walltime_str = walltime
        pt = datetime.strptime(walltime_str, '%H:%M:%S')
        walltime_in_minutes = int(pt.hour * 60 + pt.minute + pt.second / 60)

        response = self.vpc_service.list_instances().get_result()
        stopped = [i for i in response.get('instances', []) if i['status'] == 'stopped']

        for inst in stopped:
            if inst['id'] not in IDs and inst['name'] not in node_names:
                continue
            inst_user = self._get_user_from_db(inst['id'])
            if inst_user and inst_user != os.environ['USER']:
                print(f"Cannot restart instance {inst['name']} created by other users")
                continue

            self.vpc_service.create_instance_action(instance_id=inst['id'], type='start')

            for _ in range(30):
                time.sleep(10)
                status_resp = self.vpc_service.get_instance(id=inst['id']).get_result()
                if status_resp['status'] == 'running':
                    break

            public_ip = self._get_floating_ip_for_instance(inst['id'])
            username = self.vendor['username']
            cmd = (f"ssh -t -i {self.my_ssh_private_key} -o StrictHostKeyChecking=no "
                   f"-o UserKnownHostsFile=/dev/null {username}@{public_ip} "
                   f"'sudo shutdown -P +{walltime_in_minutes}'")
            subprocess.run(cmd, shell=True, text=True, capture_output=True)

            print(f"\nInstance {inst['name']} is up.")
            print(f"  ssh -i {self.my_ssh_private_key} -o StrictHostKeyChecking=no "
                  f"-o UserKnownHostsFile=/dev/null {username}@{public_ip}")

    def get_host_ip(self, instance_ID):
        return self._get_floating_ip_for_instance(instance_ID)

    def get_node_connection_info(self, instance_ID):
        username = self.vendor['username']
        ip = self.get_host_ip(instance_ID)
        return {
            'private_key': self.my_ssh_private_key,
            'login': f"{username}@{ip}",
        }

    def get_unit_price_instance(self, profile_name):
        for node_type in self.vendor['node-types']:
            if self.vendor['node-types'][node_type]['name'] == profile_name:
                return self.vendor['node-types'][node_type]['price']
        return -1.0

    def get_unit_price(self, node_type: str):
        if node_type in self.vendor['node-types']:
            return self.vendor['node-types'][node_type]['price']
        return -1.0

    def get_running_cost(self, verbose=True):
        user_name = os.environ['USER']

        if not os.path.isfile(self.usage_history):
            return 0.0

        response = self.vpc_service.list_instances().get_result()
        running = [i for i in response.get('instances', []) if i['status'] == 'running']

        df = pd.read_pickle(self.usage_history)
        nodes = []
        total_cost = 0.0

        for inst in running:
            if self._get_user_from_db(inst['id']) != user_name:
                continue
            df_node = df.loc[df['InstanceID'] == inst['id']]
            if df_node.empty:
                continue
            try:
                start = datetime.fromisoformat(str(df_node.iloc[0]['Start']))
                running_time = datetime.now(timezone.utc) - start
            except Exception:
                running_time = timedelta(0)
            instance_unit_cost = self.get_unit_price_instance(inst['profile']['name'])
            running_cost = running_time.total_seconds() / 3600.0 * instance_unit_cost
            total_cost += running_cost
            nodes.append([inst['name'], inst['status'], inst['profile']['name'],
                          inst['id'], running_time, running_cost])

        if verbose:
            print(tabulate(nodes, headers=['Name', 'Status', 'Type', 'Instance ID', 'ElapsedTime', 'RunningCost']))

        return total_cost

    def get_node_types(self):
        node_info = []
        for node_type in self.vendor['node-types']:
            nt = self.vendor['node-types'][node_type]
            if 'gpu' in nt:
                node_info.append([node_type, nt['name'], nt.get('cores', ''), nt.get('memgb', ''),
                                   nt['gpu'], nt.get('gpu-type', ''), nt['price']])
            else:
                node_info.append([node_type, nt['name'], nt.get('cores', ''), nt.get('memgb', ''),
                                   '0', '--', nt['price']])
        print(tabulate(node_info, headers=['Name', 'Instance Type', 'CPU Cores', 'Memory (GB)',
                                           'GPU', 'GPU Type', 'Per-hour Cost ($)']))
        print('')

    def get_group_members(self):
        user_info = [[u, self.users[u]['budget']] for u in self.users]
        print(tabulate(user_info, headers=['User', 'Budget']))
        print('')

    def check_valid_user(self, user_name, verbose=False):
        if user_name not in self.users:
            if verbose:
                print(f"{user_name} is not listed in the user group of this account.")
            return False
        if verbose:
            print(tabulate([[user_name, self.users[user_name]['budget']]], headers=['User', 'Budget']))
        return True

    def get_budget(self, user_name=None, verbose=True):
        if user_name is not None:
            if user_name not in self.users:
                print(f"{user_name} is not listed in the user group of this account.")
                return -1
            if verbose:
                print(tabulate([[user_name, self.users[user_name]['budget']]], headers=['User', 'Budget']))
                print('')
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
            data = [user_name, '--', '--', '00:00:00', '00:00:00', '0.0', user_budget]
            df = pd.DataFrame([], columns=['User', 'InstanceID', 'InstanceType', 'Start', 'End', 'Cost', 'Balance'])
            df = pd.concat([pd.DataFrame([data], columns=df.columns), df], ignore_index=True)
            df.to_pickle(self.usage_history)
            return 0, user_budget

        df = pd.read_pickle(self.usage_history)
        df_user = df.loc[df['User'] == user_name].astype({'Cost': float})
        accumulating_cost = df_user['Cost'].sum()
        remaining_balance = float(user_budget) - float(accumulating_cost)
        return accumulating_cost, remaining_balance

    def get_usage_history_from_db(self, user_name):
        if user_name not in self.users:
            raise Exception(f"{user_name} is not listed in the user group of this account.")

        if not os.path.isfile(self.usage_history):
            return pd.DataFrame(columns=['User', 'InstanceID', 'InstanceType', 'Start', 'End', 'Cost', 'Balance'])

        df = pd.read_pickle(self.usage_history)
        df_user = df.loc[df['User'] == user_name]
        return df_user[['User', 'InstanceID', 'InstanceType', 'Start', 'End', 'Cost', 'Balance']]

    def get_instance_name(self, instance):
        return instance['name']

    def get_instance_ID(self, instance_name: str):
        response = self.vpc_service.list_instances().get_result()
        for inst in response.get('instances', []):
            if inst['name'] == instance_name:
                return inst['id']
        return ''

    def get_instances(self, filters=[]):
        response = self.vpc_service.list_instances().get_result()
        return [i for i in response.get('instances', []) if i['status'] == 'running']

    def get_private_key(self):
        return self.my_ssh_private_key
