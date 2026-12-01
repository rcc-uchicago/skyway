# Developer Guide
<!-- From these links:
https://cloud-skyway.rcc.uchicago.edu/ -->

This documentation provides information for admins and developers to install and deploy Skyway on the login node of a HPC system. 

## Pre-requisites

* Python 3.x

## Installation

Installing Skyway is straightforward

``` py linenums="1"
  git clone https://github.com/ndtrung81/skyway
  cd skyway
  python3 -m venv skyway-env
  source skyway-env/bin/activate 
  pip install -r requirements.txt
  export SKYWAYROOT=/path/to/skyway
  export PATH=$SKYWAYROOT:$PATH
```

Line 1: Check out the GitHub repo

Lines 3-4: Create a virtual environment and activate it

Line 5: Install the required packages into the environment

Lines 6-7: Set the environment variable `SKYWAYROOT` and prepend it to `PATH`

## Configuration

Under the `SKYWAYROOT` folder, create a folder structure
```
  etc/
    - accounts/
        - mylab-aws.yaml
    - cloud.yaml
```

where the content of the file `cloud.yaml` includes the following:
``` py linenums="1"
aws:
    master_access_key_id: 'AKIAXXXXXXXXXXXXXXXX'
    master_secret_access_key: 'XXXXXXXXXXXXXXXXXXXX'

    username: ec2-user
    key_name: skyway-keypair
    ami_id : ami-0123456789abcdef0
    io-node: 203.0.113.10
    grace_sec: 300

    node-types:
        t1:  { name: t2.micro,    price: 0.0116, cores: 1,  memgb: 1 }
        c1:  { name: c5.large,    price: 0.085,  cores: 1,  memgb: 3.5 }
        c8:  { name: c5.4xlarge,  price: 0.68,   cores: 8,  memgb: 32 }
        g1:  { name: p3.2xlarge,  price: 3.06,   cores: 4,  memgb: 61,  gpu: 1 }
```

This file lists all the supported cloud vendors such as `aws` and their node (aka virtual machine (VM)) types.

* The `master_access_key_id` and `master_secret_access_key` is for the AWS account that
launches the ID of the `io-node` instance (`203.0.113.10` in this example) using the key pair named `skyway-keypair`.
* The `username` entry indicates the user name used for logging into the instance (e.g. via SSH).
* The `io-node` instance is up and running to provide the storage mount points (such as `/software` or `/cloud/mylab-aws`) if needed.
* The `ami_id` entry shows the image ID used to launch the `io-node` instance.
These entries will be deprecated in the future versions.

Under the `node-types` dictionary, we list all the VM configurations and their code names `t1`, `c1` and so on.
Each entry is a dictionary that defines the actual code name of the instance from the cloud vendor (`t2.micro` and `c5.large` for AWS in this example).
The prices are per hour for on-demand uses.

For Google Cloud Platform, you can add another entry `gcp` with similar settings.

``` py linenums="1"
gcp:
    username: cloud-user
    image-name: my-compute-image
    location: us-central1
    io-node: 203.0.113.20
    grace_sec: 60

    node-types:
        c1:   { name: n1-standard-1,   price: 0.050,  cores: 1,  memgb: 1.5 }
        c4:   { name: c2-standard-8,   price: 0.4176, cores: 4,  memgb: 24 }
        c16:  { name: c2-standard-32,  price: 1.6704, cores: 16, memgb: 96 }
        g1:   { name: n1-standard-8,   price: 2.00,   cores: 4,  memgb: 30, gpu: 1, gpu-type: nvidia-tesla-v100 }
        v1:   { name: custom-12-79872, price: 2.26,   cores: 6,  memgb: 78, gpu: 1, gpu-type: nvidia-tesla-v100 }
        a1:   { name: a2-highgpu-1g,   price: 2.79,   cores: 6,  memgb: 80, gpu: 1, gpu-type: nvidia-tesla-a100 }
```

The file `mylab-aws.yaml` has the following information for the cloud account named `mylab-aws`.

``` py linenums="1"
cloud: aws
group: mylab
account:
    access_key_id: 'AKIAXXXXXXXXXXXXXXXX'
    secret_access_key: 'XXXXXXXXXXXXXXXXXXXX'
    region: us-east-2
    security_group: ['sg-0123456789abcdef0']
    protected_nodes: []
    account_id: '123456789012'
    role_name: skyway-role
    ami_id: 'ami-0fedcba9876543210'
    key_name: mylab-aws-keypair
nodes:
    c1:   4
    c36:  2
    g1:   2
users:
    user1: { budget: 100 } 
    user2: { budget: 150 }
```

The `cloud` entry maps the cloud vendor as defined in the `cloud.yaml` file (`aws` in this example).
The `group` entry specifies the name of this particular cloud account.

Under the `account` dictionary, we need the following entries:

* The `access_key_id` and `secret_access_key` is for this particular AWS account (e.g. a PI cloud account)
that will be used to launch the instances. The `region` and `security_group` entries are used to create the instances.
* The `protected_nodes` entry lists the instance names that are not terminated, if any.
* The `role_name` entry indicates which role is used to create instances (can be left empty). This entry exists for historical reason
where the Skyway cloud account (that provides the `skyway-role` role) needs to be added as a trusted agent to the cloud account to manage the instances.
* The `ami_id` (or `image_id`) entry indicates the image used for the instances. Will be deprecated in the future.
* The `key_name` entry indicates the key pair used for creating the instances.

Under the `nodes` dictionary, we specify the number of nodes for a certain VM type, as defined in the `aws` dictionary in `cloud.yaml`.
The numbers just need to be greater than zero.

Under the `users` dictionary, we specify the users that are allowed to use this cloud account and the corresponding budgets.

The cloud account file for `gcp` is something like the following

``` py linenums="1"
cloud: gcp
group: mylab

account:
  project_id: mylab-gcp
  key_file: skyway-central-key
  location: us-central1-b
  service_account: skyway-sa@skyway-central.iam.gserviceaccount.com
  instance_service_account: vm-runner@mylab-gcp.iam.gserviceaccount.com
  protected_nodes: []
  image_name: debian-12-bookworm-v20240515
  key_name: my_instance_keypair

nodes:
  c1: 4
  c30: 10
  v1: 20
  a1: 16

users:
  user1:  { budget: 10 }
  user2:  { budget: 5 }
```

### GCP service accounts

Each GCP account uses two service accounts:

* `service_account` is the account Skyway authenticates with on the login nodes, using the key `key_file`. A single account, `skyway-sa@skyway-central.iam.gserviceaccount.com`, manages the instances of all the GCP projects.
* `instance_service_account` is the account the instances run as, e.g. `vm-runner@<project_id>.iam.gserviceaccount.com`, created in each project.

Keep the two accounts separate. Anyone logged in to an instance can use the account the instance runs as, so if the instances ran as `skyway-sa`, a user could create or delete instances from inside an instance, in every project that `skyway-sa` manages. Without `instance_service_account`, the instances run as `service_account`.

Grant the following roles in the IAM page of the project (IAM & Admin > IAM > Grant access):

| Service account | Role | Purpose |
| ----------- | ----------- | ----------- |
| `skyway-sa` | Compute Instance Admin (v1) | Create, start, stop and delete instances, set the SSH keys, read images and networks |
| `skyway-sa` | TPU Admin | List and launch TPU nodes. Skyway always lists the TPU nodes, so this role (or TPU Viewer, if no TPUs are launched) is needed even for projects without TPUs |
| `skyway-sa` | Service Account User | Launch instances that run as `instance_service_account` |
| `instance_service_account` | Storage Object User | Read and write the buckets mounted with `gcsfuse` (e.g. in `post_boot_script`) |
| `instance_service_account` | Compute Viewer | List instances from inside an instance (read-only), avoiding `compute.instances.list` permission errors |
| `instance_service_account` | TPU Viewer | List TPU nodes from inside an instance (read-only) |

Granting Service Account User at the project level lets `skyway-sa` attach any service account of the project to an instance. To limit it to `instance_service_account`, grant the role in the Permissions tab of that account instead (IAM & Admin > Service Accounts).

Compute Viewer and TPU Viewer are read-only. Do not give `instance_service_account` any other role, in particular Compute Instance Admin, Compute Engine Service Agent, Service Account User, TPU Admin, Editor or Owner, since any of them lets users launch instances from inside an instance. The role Compute Engine Service Agent belongs to the Google-managed account `service-<project-number>@compute-system.iam.gserviceaccount.com`, which already has it; leave that account unchanged.

Stopped instances keep the service account they were created with. To switch an existing instance to `instance_service_account`, run `gcloud compute instances set-service-account` while it is stopped.

The key of `skyway-sa` gives access to all the projects, so keep its file readable only by the admins (e.g. mode 640 with an admin-only group). The instances do not need key files.

### Key files and optional settings

The credential and key files referred to by an account file live next to it in `etc/accounts/`:

* GCP: `key_file: skyway-central-key` loads the service account key `etc/accounts/skyway-central-key.json`.
* `key_name: my_instance_keypair` (AWS, Azure) loads the SSH private key `etc/accounts/my_instance_keypair.pem`, which Skyway copies to `~/.my_<vendor>_ssh_key.pem` of the user to log in to the instances.
* GCP does not use a shared SSH key: on first use Skyway makes a key pair `~/.ssh/skyway_gcp` for each user, and an instance accepts only the key of the user who launched it. With `admin_ssh_key: skyway_admin_key`, the instances also accept the admin public key `etc/accounts/skyway_admin_key.pub` for the login `skyway-admin` (with `sudo`). Keep the admin private key readable only by the admin. The instances get `block-project-ssh-keys`, so SSH keys in the project-wide metadata do not work on them.

These files hold credentials, so keep `etc/` readable only by the users that need it.

The following entries under `account` are optional:

| Entry | Description |
| ----------- | ----------- |
| `usage_history_path` | Folder of the usage history `usage-<account>.pkl` (default: `etc/accounts/`). Point every installation of the same account to the same folder, so that there is a single usage history. |
| `post_boot_script` | Script under `etc/accounts/` that is run on an instance after it is created or restarted (GCP), e.g. to mount shared storage. |
| `vpc_name`, `subnet_name` | GCP network and subnet of the instances (default network: `vpc1`). |
| `admin_ssh_key` | GCP: name of the admin public key `etc/accounts/<admin_ssh_key>.pub`, accepted on all the instances for the login `skyway-admin`. |
| `instance_service_account` | GCP service account the instances and TPU nodes run as (default: `service_account`). See [GCP service accounts](#gcp-service-accounts). |
| `active` | If `false`, no new instances can be launched with this account (default: `true`). |
| `admin` | Users allowed to run the admin-only operations: `skyway_budget --set/--add`, the repair modes of `skyway_history`, and `skyway_usage --reconcile`. A list (`admin: [user1, user2]`) or a single name. If the entry is absent, everyone can run them. |

In `cloud.yaml`, each vendor can set `warning_threshold`, the fraction of the budget (e.g. `0.9`) at which `skyway_watchdog` starts warning about a user's running instances.

## Usage accounting

Each account has a usage history, a pandas DataFrame pickled at `<usage_history_path>/usage-<account>.pkl`, with one row per session of an instance and the columns `User`, `InstanceID`, `InstanceType`, `Start`, `End`, `Cost` and `Balance`. The usage of a user is the sum of `Cost` over their rows, and the balance is their budget minus that usage. Budget changes made with `skyway_budget` are logged in `etc/accounts/budget-log-<account>.pkl`.

The rows are written as follows:

* `skyway_alloc`, `skyway_interactive`, `skyway_batch` and `skyway_restart` add a row at the top when a session starts, with `End = Start + walltime` and `Cost` = walltime × hourly price (a projection). A restarted instance therefore has one row per session, all with the same `InstanceID`.
* `skyway_stop` and `skyway_cancel` on a running instance close the row of the current session: `End` is set to the current time, and `Cost` is recomputed from `Start`.
* `skyway_cancel` on a stopped instance leaves the usage history unchanged, since that session was already over.
* A session that ends without Skyway (the walltime shutdown timer, `sudo shutdown` inside the VM, or a `skyway_batch` job stopping its instance) keeps its projected `End` and `Cost`. Restarting the instance does not close the previous row either.

`skyway_usage --reconcile` fixes rows that still hold a projection. It reads the actual stop time from the cloud and rewrites `End` and `Cost`:

```
skyway_usage -A mylab-gcp -u user1 --reconcile           # dry run: show the changes
skyway_usage -A mylab-gcp -u user1 --reconcile --apply   # back up the PKL, then write
```

* A row is treated as a projection if its `Cost` corresponds to a whole number of minutes at the hourly price.
* The stop time comes from `lastStopTimestamp` on GCP. On AWS, it comes from the `SkywayStopTime` tag (written by `skyway_batch` before shutdown) or from the instance's state transition reason. A shutdown from inside the VM does not record a time on AWS. Azure and OCI are not supported.
* The cloud only reports the latest stop of an instance, so only the latest row of each instance is reconciled. Older rows of a restarted instance are listed and skipped.
* Rows of instances that are still running, or that no longer exist in the cloud, are skipped.

!!! note
    Restarting or cancelling a stopped instance is billing-safe, but it can keep `--reconcile` from correcting the previous session, which then stays at its full-walltime projection. This only overstates the user's usage in Skyway (the cloud bills the actual runtime), and only by the unused walltime, so it matters for sessions that stopped early, e.g. a batch job that finished before its walltime. After a restart, that row is no longer the latest one. After a cancel, a GCP instance is no longer listed, and an AWS instance briefly reports its termination time instead of its stop time (check the dry run for unusually large increases). Rows that `--reconcile` cannot fix can be repaired with `skyway_history`.

## Admin tools

| Command | Description |
| ----------- | ----------- |
| `skyway_usage -A <account> [--byjob]` | Usage and balance of every user in the account (or one user with `-u`) |
| `skyway_usage --reconcile [--apply]` | Correct stale rows with the actual stop times from the cloud (see above) |
| `skyway_budget -A <account> -u <user> --set AMOUNT \| --add AMOUNT [--note TEXT]` | Change a user's budget in the account YAML file; `--history` shows the adjustments |
| `skyway_history -A <account> -u <user>` | Per-job usage history, with repair modes (all dry-run unless `--apply`): `--repair-cost` recomputes `Cost` from `Start`/`End`; `--from-cloud` (GCP) rebuilds sessions from the Compute Engine operations log, with `--add-missing` and `--drop-duplicates`; `--close-at-walltime` sets `End = Start + walltime`; `--amend INSTANCE_ID` adds a missing session |
| `skyway_watchdog [-A <account>] [--dry-run]` | Warn when a user reaches `warning_threshold` of their budget, and terminate the instances of users with no balance left. Meant to run from cron, e.g. every 5 minutes |

The commands that rewrite the usage history save a timestamped backup (`usage-<account>.pkl.bak-<time>`) first. Try them with the dry run before applying.

## Deploy Skyway as a module

After installation, Skyway can be configured as a software module in a HPC cluster as other software packages.
The module file just need to activate the environment, set the environment `SKYWAYROOT` to the location to the top-level installation folder,
and prepend it to `$PATH`.

```
%Module1.0#####################################################################
module load python/anaconda-2021.05
source-sh sh /path/to/skyway-env/bin/activate
setenv       SKYWAYROOT /path/to/skyway/installation
prepend-path PATH /path/to/skyway/installation
```

## Source code structure

The `skyway` Python package implements one class per cloud vendor. The command-line tools are the `skyway_*` scripts in the top-level folder.

```
skyway/
   - cloud/
      - core.py      # base class: budgets, usage history helpers
      - aws.py
      - azure.py
      - gcp.py
      - oci.py
      - slurm.py     # on-premises Slurm cluster
   - __init__.py
   - account.py
   - utils.py
skyway_*             # command-line tools
docs/
examples/
tests/
README.md
```
