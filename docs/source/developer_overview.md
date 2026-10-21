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
        - rcc-aws.yaml
    - cloud.yaml
```

where the content of the file `cloud.yaml` includes the following:
``` py linenums="1"
aws:
    master_access_key_id: 'AKIA--------------'
    master_secret_access_key: '7bqh-------------'

    username: ec2-user
    key_name: rcc-skyway
    ami_id : ami-0b9c9831f6e1cc731
    io-node: 18.224.41.227
    grace_sec: 300

    node-types:
        t1:  { name: t2.micro,    price: 0.0116, cores: 1,  memgb: 1 }
        c1:  { name: c5.large,    price: 0.085,  cores: 1,  memgb: 3.5 }
        c8:  { name: c5.4xlarge,  price: 0.68,   cores: 8,  memgb: 32 }
        g1:  { name: p3.2xlarge,  price: 3.06,   cores: 4,  memgb: 61,  gpu: 1 }
```

This file lists all the supported cloud vendors such as `aws` and their node (aka virtual machine (VM)) types.

* The `master_access_key_id` and `master_secret_access_key` is for the AWS account that
launches the ID of the `io-node` instance (`18.224.41.227` in this example) using the key pair named `rcc-skyway`.
* The `username` entry indicates the user name used for logging into the instance (e.g. via SSH).
* The `io-node` instance is up and running to provide the storage mount points (such as `/software` or `/cloud/rcc-aws`) if needed.
* The `ami_id` entry shows the image ID used to launch the `io-node` instance.
These entries will be deprecated in the future versions.

Under the `node-types` dictionary, we list all the VM configurations and their code names `t1`, `c1` and so on.
Each entry is a dictionary that defines the actual code name of the instance from the cloud vendor (`t2.micro` and `c5.large` for AWS in this example).
The prices are per hour for on-demand uses.

For Google Cloud Platform, you can add another entry `gcp` with similar settings.

``` py linenums="1"
gcp:
    username: rcc-user
    image-name: compute-019
    location: us-central1
    io-node: 35.225.118.145
    grace_sec: 60

    node-types:
        c1:   { name: n1-standard-1,   price: 0.050,  cores: 1,  memgb: 1.5 }
        c4:   { name: c2-standard-8,   price: 0.4176, cores: 4,  memgb: 24 }
        c16:  { name: c2-standard-32,  price: 1.6704, cores: 16, memgb: 96 }
        g1:   { name: n1-standard-8,   price: 2.00,   cores: 4,  memgb: 30, gpu: 1, gpu-type: nvidia-tesla-v100 }
        v1:   { name: custom-12-79872, price: 2.26,   cores: 6,  memgb: 78, gpu: 1, gpu-type: nvidia-tesla-v100 }
        a1:   { name: a2-highgpu-1g,   price: 2.79,   cores: 6,  memgb: 80, gpu: 1, gpu-type: nvidia-tesla-a100 }
```

The file `rcc-aws.yaml` has the following information for the cloud account named `rcc-aws`.

``` py linenums="1"
cloud: aws
group: rcc
account:
    access_key_id: 'AKIA53-------------'
    secret_access_key: '34oXS-------------'
    region: us-east-2
    security_group: ['sg-0a79--------------']
    protected_nodes: []
    account_id: '3910-------------'
    role_name: rcc-skyway
    ami_id: 'ami-0fbfb390428631854'
    key_name: rcc-aws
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
where the Skyway cloud account (that provides the `rcc-skyway` role) needs to be added as a trusted agent to the cloud account to manage the instances.
* The `ami_id` (or `image_id`) entry indicates the image used for the instances. Will be deprecated in the future.
* The `key_name` entry indicates the key pair used for creating the instances.

Under the `nodes` dictionary, we specify the number of nodes for a certain VM type, as defined in the `aws` dictionary in `cloud.yaml`.
The numbers just need to be greater than zero.

Under the `users` dictionary, we specify the users that are allowed to use this cloud account and the corresponding budgets.

The cloud account file for `gcp` is something like the following

``` py linenums="1"
cloud: gcp
group: ndtrung

account:
  project_id: project-19299
  key_file: ndtrung-gcp
  location: us-central1-c
  service_account: '4631????????-compute@developer.gserviceaccount.com'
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

### Key files and optional settings

The credential and key files referred to by an account file live next to it in `etc/accounts/`:

* GCP: `key_file: ndtrung-gcp` loads the service account key `etc/accounts/ndtrung-gcp.json`.
* `key_name: my_instance_keypair` loads the SSH private key `etc/accounts/my_instance_keypair.pem`, which Skyway copies to `~/.my_<vendor>_ssh_key.pem` of the user to log in to the instances.

These files hold credentials, so keep `etc/` readable only by the users that need it.

The following entries under `account` are optional:

| Entry | Description |
| ----------- | ----------- |
| `usage_history_path` | Folder of the usage history `usage-<account>.pkl` (default: `etc/accounts/`). Point every installation of the same account to the same folder, so that there is a single usage history. |
| `post_boot_script` | Script under `etc/accounts/` that is run on an instance after it is created or restarted (GCP), e.g. to mount shared storage. |
| `vpc_name`, `subnet_name` | GCP network and subnet of the instances (default network: `vpc1`). |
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
skyway_usage -A rcc-gcp -u user1 --reconcile           # dry run: show the changes
skyway_usage -A rcc-gcp -u user1 --reconcile --apply   # back up the PKL, then write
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
