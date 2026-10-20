# Skyway

Skyway is a Python package developed at the University of Chicago, Research Computing Center to allow users to burst computing workloads from the on-premise cluster to cloud platforms such as Amazon Web Services (AWS), Google Cloud Platform (GCP), Oracle Cloud Infrastructure (OCI), and Microsoft Azure.

The full documentation is under `docs/source/` (built with MkDocs, see `docs/mkdocs.yml`):

* [User Guide](docs/source/user_overview.md): submitting jobs, transferring data, stopping/restarting instances, checking usage
* [Developer Guide](docs/source/developer_overview.md): installation, configuration, deployment, accounting and admin tools

## Installation

```
git clone https://github.com/ndtrung81/skyway
cd skyway
python3 -m venv skyway-env
source skyway-env/bin/activate
pip install -r requirements.txt
export SKYWAYROOT=`pwd`
export PATH=$SKYWAYROOT:$PATH
```

All the `skyway_*` commands are scripts in the top-level folder, and they require `SKYWAYROOT` to be set.

## Configuration

Skyway reads its configuration from `$SKYWAYROOT/etc/`: `cloud.yaml` lists the cloud vendors and their node types, and `accounts/<account>.yaml` defines each cloud account, its users and their budgets. See the [Developer Guide](docs/source/developer_overview.md#configuration) for the details.

## Usage

1) List all the node types available to an account
```
skyway_nodetypes --account=your-aws-account
skyway_nodetypes --account=your-gcp-account
```

2) Submit an interactive job
```
skyway_interactive --account=rcc-aws --constraint=t1 --time=01:00:00
```

3) Submit a batch job (the account, node type and walltime are given as `#SBATCH` directives in the script)
```
skyway_batch job_script.sh
```

4) List all the running and stopped VMs of an account
```
skyway_list --account=rcc-aws
```

5) Stop, restart, or cancel/terminate a job
```
skyway_stop    --account=rcc-aws -i [instance-id]
skyway_restart --account=rcc-aws -i [instance-id] -t 02:00:00
skyway_cancel  --account=rcc-aws your-run
```

6) Check your usage and remaining balance
```
skyway_usage --account=rcc-aws -u $USER
```

7) Launch the Skyway dashboard
```
skyway_dashboard
```

## Commands

| Command | Description |
| ----------- | ----------- |
| `skyway_nodetypes` | List the node types (VM configurations) of an account |
| `skyway_alloc` | Provision an instance |
| `skyway_interactive` | Provision an instance and log in to it |
| `skyway_batch` | Provision an instance and run a job script on it |
| `skyway_list` | List the running and stopped instances of an account |
| `skyway_connect` | SSH into a running instance |
| `skyway_execute` | Run commands on a running instance |
| `skyway_transfer` | Copy data to or from an instance |
| `skyway_stop` / `skyway_restart` | Stop an instance (data preserved) / start it again |
| `skyway_cancel` | Terminate an instance (data removed) |
| `skyway_usage` | Show usage and balance per user; `--reconcile` fixes stale usage rows |
| `skyway_info`, `skyway_dashboard` | Account information; web dashboard |
| `skyway_budget`, `skyway_history`, `skyway_watchdog` | Admin tools: budgets, usage-history repair, budget enforcement |

Run any command with `--help` for its full list of options.
