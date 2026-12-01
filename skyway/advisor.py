# Copyright (c) 2019-2024 The University of Chicago.
# Part of skyway, released under the BSD 3-Clause License.

# Maintainer: Trung Nguyen

import os


def _build_catalog(accounts_to_search):
    """Return a list of dicts describing every available instance type across accounts."""
    from skyway.cloud.aws import AWS
    from skyway.cloud.gcp import GCP
    from skyway.cloud.azure import AZURE
    from skyway.cloud.oci import OCI
    from skyway.cloud.slurm import SLURMCluster
    from skyway import account as acct_mod

    catalog = []
    for acct_name in accounts_to_search:
        try:
            if 'aws' in acct_name:
                acct = AWS(acct_name)
            elif 'gcp' in acct_name:
                acct = GCP(acct_name)
            elif 'azure' in acct_name:
                acct = AZURE(acct_name)
            elif 'oci' in acct_name:
                acct = OCI(acct_name)
            elif 'midway' in acct_name or 'slurm' in acct_name:
                acct = SLURMCluster(acct_name)
            else:
                continue
        except Exception:
            continue

        for type_key, cfg in acct.vendor.get('node-types', {}).items():
            entry = {
                'account': acct_name,
                'type_key': type_key,
                'name': cfg.get('name', ''),
                'cores': cfg.get('cores', '?'),
                'memgb': cfg.get('memgb', '?'),
                'price': cfg.get('price', 0.0),
                'gpu': cfg.get('gpu', 0),
                'gpu_type': cfg.get('gpu-type', ''),
                'onpremises': getattr(acct, 'onpremises', False),
            }
            catalog.append(entry)
    return catalog


def _format_catalog(catalog):
    lines = []
    for e in catalog:
        gpu_str = f", GPU: {e['gpu']}x {e['gpu_type']}" if e['gpu'] else ""
        on_prem = " [on-premises]" if e['onpremises'] else ""
        lines.append(
            f"  account={e['account']}, type={e['type_key']}, "
            f"instance={e['name']}, vCPUs={e['cores']}, RAM={e['memgb']}GB"
            f"{gpu_str}, ${e['price']:.4f}/hr{on_prem}"
        )
    return "\n".join(lines)


def suggest(script_text, accounts_to_search, budget=None):
    """
    Use Claude to recommend an instance type for the given job script.

    Returns a dict with keys: recommendation, account, type_key, reasoning, alternatives.
    Raises RuntimeError if ANTHROPIC_API_KEY is not set.
    """
    api_key = os.environ.get('ANTHROPIC_API_KEY')
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY is not set in the environment.")

    try:
        import anthropic
    except ImportError:
        raise RuntimeError("anthropic package is not installed. Run: pip install anthropic")

    catalog = _build_catalog(accounts_to_search)
    if not catalog:
        raise RuntimeError("No instance types found across the given accounts.")

    catalog_str = _format_catalog(catalog)
    budget_str = f"The user's remaining budget is ${budget:.2f}." if budget is not None else ""

    prompt = f"""You are an HPC/cloud resource advisor for the Skyway system.
A user wants to submit the following job script to a cloud VM:

<job_script>
{script_text}
</job_script>

The available instance types across all Skyway accounts are:
{catalog_str}

{budget_str}

Analyze the job script to understand the workload (e.g. CPU-bound, GPU training, memory-intensive, MPI parallel, walltime, software stack). Then recommend the single best instance type, balancing performance and cost.

Respond in this exact JSON format (no markdown, no extra text):
{{
  "account": "<account name>",
  "type_key": "<type key>",
  "reasoning": "<2-3 sentence explanation of why this instance fits the workload and why it is cost-effective>",
  "alternatives": ["<account/type_key: one-line reason>", ...]
}}"""

    client = anthropic.Anthropic(api_key=api_key)
    response = client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=512,
        messages=[{"role": "user", "content": prompt}]
    )

    import json
    raw = response.content[0].text.strip()
    try:
        result = json.loads(raw)
    except json.JSONDecodeError:
        # best-effort: return raw text as reasoning
        return {"account": None, "type_key": None, "reasoning": raw, "alternatives": []}

    return result
