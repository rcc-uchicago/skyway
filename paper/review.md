# Internal review of "Skyway 2.0: A Versatile Platform that Democratizes Cloud Computing for Researchers"

Mock referee report on `paper/main.tex` as of 2026-10-21 (code at commit `a6a039c`, branch `v2.1`).
Points are ranked by how likely they are to cause rejection or a major revision.

**Likely recommendation: major revision.** The engineering is solid and the problem is real: per-user
budget allocation of institutional cloud accounts is poorly served by existing tools. The paper most
needs (1) an evaluation, (2) an honest threat model and budget scope, and (3) a stronger comparison with
related work.

## Major concerns

### 1. No evaluation
The paper describes the system but measures nothing; "6 groups, more than $100k" is the only number.
A reviewer will ask for some of:
- [ ] **Accounting accuracy:** Skyway usage history vs the vendor billing export (e.g. GCP billing in
      BigQuery/CSV) over the production period. This is the central claim and it is never checked.
- [ ] **Overhead:** time from request to a usable node, per vendor, vs the vendor console/CLI.
- [ ] **Production statistics:** jobs, node-hours and GPU-hours of the 6 groups; how often budgets were
      hit, the watchdog acted, and sessions needed reconciliation.
- [ ] **User impact:** queueing time avoided, or support tickets before/after.

### 2. Claims go beyond the evidence
- [ ] Abstract: "without needing to learn anything about cloud infrastructure", "eliminates these
      barriers", "democratizes", "show how easily it can be deployed" (deployment effort is never
      reported), "set budget caps" (users cannot; account admins do).
- [ ] Four vendors are claimed, but all production use is on GCP, and the features differ:
      walltime shutdown at boot only on GCP/AWS; `--reconcile` not on Azure/OCI; TPUs only on GCP.
      Add a feature-by-vendor table and evidence that AWS/Azure/OCI work in practice.
- [ ] "Existing job scripts run with minor changes": `skyway_batch` runs a script on a single node.
      No multi-node MPI, job arrays, dependencies or queue. Section 5.1 says "MPI parallelization",
      which readers will take as multi-node.

### 3. Security model not discussed; per-user budgets can be bypassed
- [ ] Cloud credentials in `etc/accounts/` must be readable by the users who need them (the paper says
      so). Anyone who can read them can call the cloud API directly and ignore Skyway's budgets.
- [ ] The usage history is written by the users' own commands (`df.to_pickle` in
      `skyway/cloud/gcp.py`), so it must be user-writable: a user can edit their own usage rows. The
      admin check exists only in the commands, not in the file permissions.
- [ ] All users of an account share one SSH private key (`skyway/cloud/gcp.py:82-84` copies
      `<key_name>.pem` to each user's home), so user A can log in to user B's nodes.

As written, per-user budgets work only if users cooperate. Either state this plainly or describe how a
deployment protects the credentials and the ledger.

### 4. Usage history can lose updates
- [ ] The ledger is one pickled DataFrame shared by all users of an account, written with no file lock
      (no `fcntl`/`flock` anywhere). Concurrent start/stop by two users can overwrite each other's rows.
      Calling the design "de-centralized" clashes with a single shared file. Expect "why not SQLite
      with locking?".

### 5. Budgets cover compute time only
- [ ] Prices are fixed in `cloud.yaml`, not taken from vendor pricing data: discounts, credits and price
      changes are invisible.
- [ ] Never counted: disks of stopped instances (billed by the vendor while Skyway charges nothing),
      persistent storage, data transfer out of the cloud, and GenAI tokens (Section 5.4).
- [ ] State the scope, and ideally measure the gap (ties to concern 1).
- [ ] Running sessions are double-counted in the balance check (see "Code issues" below).

### 6. Related work too thin
- [ ] Three bullet points. Missing: Slurm elastic computing / cloud bursting; ParallelCluster and
      CycleCloud with Slurm; Google Cluster Toolkit; HTCondor Annex; Parsl; Globus Compute;
      Open OnDemand; Jetstream2; the CloudBank portal; ColdFront and XDMoD (allocations, accounting).
- [ ] Add a comparison table: multi-cloud, per-user budgets, on-prem integration, who must set it up,
      extensibility.
- [ ] "SkyPilot is not easy to extend" is unsupported; Mithril is described too vaguely to compare.

### 7. Reads like documentation rather than research
- [ ] Sections 2 and 4 read like a user guide (Table 2 is a command list, 4.2 lists Dashboard fields,
      4.3 is a terminal session).
- [ ] State the contributions up front: per-user budgets enforced against walltime projections;
      after-the-fact correction of the usage history with the stop times reported by the cloud;
      budget enforcement from outside the node because users have root inside it. Add operational
      lessons learned.

## Minor issues

- [ ] Section 5.1 contradiction: "MPI parallelization and GPU acceleration" vs "the users request many
      CPU-only instances" in the same paragraph.
- [ ] Version: title says 2.0, Figure 2 shows the `skyway/2.1.0` module, code is on `v2.1`. Explain in
      one sentence or use one version.
- [ ] Figure 3 (Dashboard screenshot) shows a Firefox warning bar ("The bookmarks and history system will
      not be functional..."). Retake it.
- [ ] Figure 2 (CLI screenshot) uses `rcc-aws`, but production use is on GCP. A GCP screenshot would
      match Section 5.
- [ ] "The persistent storage" / "the provided persistent storage" (5.1, 5.2) is never defined. A
      gcsfuse-mounted bucket? Who pays for it?
- [ ] Unsupported: "installed and configured ... by end users" (Section 1); "pending for on-premises
      hardware availability for months" (Section 5); the general data-management claim cites only
      Skyway 1.0.
- [ ] Section 2.5 "Improvements from version 1.0" does not belong under "Design objectives".
- [ ] Base-class functionality list: the first bullet is about construction, not functionality.
- [ ] Grammar: "There are related work ... that allows"; "As the time of writing"; "access to the cloud
      resources" -> "access cloud resources"; "helps users access to services" -> "helps users access
      services"; "on behalf the cloud accounts" -> "on behalf of the cloud accounts".
- [ ] Future work: "(such as Claude and OpenAI)" mixes a model with a company, and the problem is not
      stated. Frame instance selection as a recommender with an evaluation plan.
- [ ] Mention the 104 unit tests and CI (reproducibility).

## Code issues found while writing the paper

These affect claims in the paper. Status checked against `v2.2` at `00240de` on 2026-11-05.

- [ ] **`skyway_watchdog` still double counts running sessions (new, blocks the "counted once" claim).**
      `4cb7559` fixed `get_running_cost`, but the watchdog (lines ~183-202) adds its own live cost of
      every running instance to `get_cost_and_usage_from_db`, which already holds the projection of
      those sessions. It can warn or terminate a user while budget remains. Fix: use `get_spending`.
- [ ] **Lock covers launches and restarts only.** Stops and terminations, Azure and Slurm write the PKL
      without it, and so do the IBM, Lambda and OpenStack classes. The paper states this.
- [ ] **New backends and the advisor are not connected.** The root commands do not dispatch to `IBM`,
      `LAMBDALABS` or `OPENSTACK`, and these lack `check_active` and the lock. The AI advisor
      (`--suggest`, `--ai`) exists only in the stale `bin/` copies from 2026-09-01, which the root
      `skyway_batch` and `skyway_advisor` do not use. The paper calls both experimental or prototype.

- [x] **Double counting of running sessions** (fixed in `4cb7559`, except the watchdog, see above). The usage sum (`get_cost_and_usage_from_db`) includes the
      open row written at launch with the full-walltime projection; `skyway_watchdog` (lines ~180-199)
      and `create_nodes` (e.g. `skyway/cloud/aws.py:181`) then add the live cost of the same instance.
      Users can be warned, refused or terminated while budget remains.
      **The paper (Section 2.1, "Each session is thus counted once") already describes the fixed
      behavior: the code must be fixed before submission.** Fix: exclude open rows (sessions still
      running) from the usage sum in `get_cost_and_usage_from_db` of every vendor.
- [ ] **`warning_threshold` units.** The developer guide says a fraction (`0.9`); the docstring of
      `get_warning_threshold` (`skyway/cloud/core.py:91`) says a percentage (`90`); the code caps at
      0.99, so `90` gives a 99% threshold.
- [ ] **Azure `get_running_nodes`** (`skyway/cloud/azure.py:850`) calls `self.driver.list_nodes()`, but
      the Azure class never creates `self.driver`: `AttributeError` when reached.
- [ ] **AWS nodes have no credentials** (no IAM instance profile in `create_instances`,
      `skyway/cloud/aws.py:220`). So the `SkywayStopTime` tag written by `skyway_batch` before shutdown
      most likely fails silently, and `--reconcile` cannot use it. Also blocks an AWS Braket/Bedrock
      example.
- [x] **No file lock on the usage history** (concern 4): done for launches and restarts on GCP, AWS, OCI.
- [x] **Shared SSH key per account** (concern 3): per-user keys on GCP (`8098d77`); other vendors still share one.
- [x] **GCP nodes run as Skyway's own service account** (`instance_service_account`, `9e8f601`; optional) with the `cloud-platform` scope
      (`skyway/cloud/gcp.py:649`, `:714`): root on a node can get a token from the metadata server and
      act as Skyway (e.g. create instances). Fix: an optional `node_service_account` in the account file,
      with only the roles needed on the nodes. The paper (Security model, Table "Threats") states this.
- [ ] **Docs:** `docs/source/developer_overview.md:127` says `role_name` "can be left empty" for
      historical reasons, but it is required when `using_trusted_agent: true`
      (`skyway/cloud/aws.py:89`); `using_trusted_agent` is undocumented.

## Before the repository goes public

- [ ] Decide the final GitHub URL: the paper and `CITATION.cff` use `github.com/rcc-uchicago/skyway`;
      `README.md` and `setup.py` use `github.com/ndtrung81/skyway`.
- [ ] Review `CITATION.cff`: authors (add others, ORCID IDs), preferred citation (switch to this paper
      once it has a DOI).
- [ ] The removed AWS account IDs and personal paths are still in the git history; rewrite it (e.g.
      `git filter-repo`) before the first public push if desired.
- [ ] License choice: BSD-3 allows commercial reuse with attribution; a copyleft license is the option if
      that is a concern (university decision).
- [ ] CloudBank reference: complete the author list ("Michael Norman and others").
- [ ] Marathe et al. 2013: add the DOI from the ACM Digital Library (could not be confirmed).
- [ ] Check the URLs of the web-only references before submission.

## Related work (Section 2, Table "Comparison"): to verify

- [ ] Table entries written from the documentation, not from use: HTCondor Annex "AWS" (true for the
      v8.8/v9.0 manuals; check the current release), SkyPilot "Many, and Kubernetes", CloudBank "AWS,
      Azure, GCP, IBM" and "Per account" monitoring, Parsl/Globus Compute "Several, via providers".
- [ ] Mithril described as "a commercial GPU cloud that allocates its instances through bids": check.
- [ ] ColdFront 2021 (PEARC '21): DOI and full author list not confirmed; Jetstream2 2021 author list.

## Data for the evaluation (to collect at the installation site)

Skyway labels every GCP instance and TPU with `user` and `node_name`, so the billing data can be split
by user and matched to the usage history.

1. **GCP billing data**, for the projects of the Skyway accounts, 10/2025-10/2026:
   - Best: the BigQuery billing export (standard usage cost, or detailed usage cost for `resource.name`).
     Note that an export only covers the period after it was enabled.
   - Otherwise: Billing > Reports, grouped by SKU and by the label `user`, one CSV per month.
   - Per row: month, project, service, SKU, label `user`, label `node_name`, cost, credits (amount and
     type, e.g. sustained use discount), usage amount and unit.
   - Example query:
     ```sql
     SELECT FORMAT_TIMESTAMP('%Y-%m', usage_start_time) AS month, project.id AS project,
            service.description AS service, sku.description AS sku,
            (SELECT value FROM UNNEST(labels) WHERE key = 'user') AS user,
            SUM(cost) AS cost,
            SUM(IFNULL((SELECT SUM(c.amount) FROM UNNEST(credits) c), 0)) AS credits,
            SUM(usage.amount_in_pricing_units) AS usage, ANY_VALUE(usage.pricing_unit) AS unit
     FROM `<billing_dataset>.gcp_billing_export_v1_<id>`
     WHERE project.id IN (<skyway projects>)
       AND usage_start_time >= '2025-10-01' AND usage_start_time < '2026-11-01'
     GROUP BY month, project, service, sku, user
     ```
2. **Skyway data:** the usage history `usage-<account>.pkl` of every account, `cloud.yaml` (the
   prices used), the budget adjustment logs, and the watchdog logs (warnings and terminations).
3. **Overhead:** about 10 timed runs of `time skyway_alloc` per node type (a CPU type, a GPU type),
   and the time until `skyway_connect` succeeds.
4. **Privacy:** replace user names with pseudonyms (or aggregate per group) before the data leaves the
   site; the paper reports aggregates only.

What each comparison answers:
- Compute instance SKUs (vCPU, RAM, GPU, TPU) with a `user` label vs. Skyway `Cost`, per month and
  per user: accuracy of the accounting (concern 1).
- Persistent disk, Cloud Storage, network egress, Vertex AI and unlabeled costs, and the credits:
  the costs outside the budgets (concern 5).

## Status and next steps (2026-10-22)

**Direction:** the paper is now a proof-of-concept / kickoff paper (Skyway works in production in the
most trusted, simplest setting; open problems invite collaborators). Target: **PEARC27** (deadline
usually around March 2027); an SC27 workshop later.

Done in the text (commits `a7b23cb`, `ea9e967`, plus uncommitted Section 8 "Open problems"):
contributions, vendor feature table, single-node wording, Related work + comparison table, Security
model and limitations + Table "Limitations", user-guide cuts, Open problems section, shorter Conclusion.

Next:
1. Abstract and introduction: reframe as a proof of concept with an invitation to contribute.
2. Decide: keep "each will be tracked as an issue in the repository"? Keep Jetstream2 as a backend?
3. Production statistics from the GCP billing data and the usage histories (user is collecting them).
4. "Lessons learned" subsection (needs the user's input); retake the two screenshots.
5. Minor issues list above; check the Related work facts.
6. Convert to the ACM two-column template once the PEARC27 CFP is out, and trim to the page limit.
7. Code (separate session): double counting, file lock, per-user SSH keys, node service account,
   `sudo` service user.

## Update (2026-11-05)

The paper now describes release 2.2 (code at `00240de`) and has a "Production usage" section from
`report-2026-11-04.html`, with the PI account and user sections left out. Next-steps items 3 (partly) and
7 (except the `sudo` service user) are done. Still open for the evaluation: the comparison with the GCP
billing data, and how the numbers below reconcile:
- The report covers 5 accounts; the paper says 6 groups.
- The ledger shows no usage before 2026-02, and 90.5% of the cost is in 2026-10.

## Suggested plan

1. Quick fixes: minor issues (writing, 5.1 contradiction, version note, Section 2.5 placement).
2. Add a "Threat model and limitations" subsection covering concerns 3-5.
3. Script to compare the usage history with the GCP billing export (answers concern 1 with production data).
4. Code: file lock on the usage history; per-user SSH keys; fix the double counting.
5. Rework related work with a comparison table; state the contributions in the introduction.
6. Retake the screenshots; gather production statistics.
