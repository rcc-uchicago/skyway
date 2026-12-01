#!/usr/bin/env python3
"""
Write the LaTeX rows of Table tab:usage_types (paper/usage-types.tex): the
node types used in the period with their specs, sessions, instance-hours and
cost, from the same usage histories and rules as skyway_report.

Run where the production usage histories are, e.g. on the Midway3 login node:

  python paper/make_usage_types.py -a liangjiang-gcp,lgagliardi-gcp,damazz-gcp,gagalli-gcp,aschou-gcp \
      -s 2025-11-01 -e 2026-10-30 -o paper/usage-types.tex

Specs come from the node types in $SKYWAYROOT/etc/cloud.yaml; for a GCP
machine type missing from cloud.yaml, the vCPUs and GPUs are read from its
name and the other columns are left as '--'.
"""
import argparse
import os
import re
import sys
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
sr = SourceFileLoader('skyway_report', os.path.join(HERE, '..', 'skyway_report')).load_module()

# GPU models by the gpu-type of cloud.yaml, then by the GCP machine family
GPU_TYPES = {
    'nvidia-tesla-t4': 'T4', 'nvidia-tesla-v100': 'V100', 'nvidia-tesla-p100': 'P100',
    'nvidia-tesla-a100': 'A100 40GB', 'nvidia-a100-80gb': 'A100 80GB',
    'nvidia-l4': 'L4', 'nvidia-h100-80gb': 'H100', 'nvidia-h100-mega-80gb': 'H100',
    'nvidia-h200-141gb': 'H200', 'nvidia-b200': 'B200', 'nvidia-gb200': 'GB200',
    'nvidia-rtx-pro-6000': 'RTX PRO 6000',
}
GCP_FAMILIES = [
    (r'^a2-ultragpu', 'A100 80GB'), (r'^a2-', 'A100 40GB'), (r'^a3-ultragpu', 'H200'),
    (r'^a3-', 'H100'), (r'^a4x-', 'GB200'), (r'^a4-', 'B200'), (r'^g2-', 'L4'),
    (r'^g4-', 'RTX PRO 6000'),
]


def _gpu_model(itype, cfg):
    gtype = str(cfg.get('gpu-type') or '')
    if gtype:
        return GPU_TYPES.get(gtype, gtype)
    for pattern, model in GCP_FAMILIES:
        if re.search(pattern, itype):
            return model
    return ''


def specs(itype, vendor, cfg):
    """(vCPUs, memory GB, GPUs) as LaTeX cells."""
    custom = re.match(r'^(?:\w+-)?custom-(\d+)-(\d+)', itype)   # custom-<vCPUs>-<MB>
    m = re.search(r'-(\d+)(g)?$', itype)
    # The GCP machine-type name gives the vCPUs exactly (e.g. c2d-standard-56),
    # except for names ending in a GPU count (a2-highgpu-1g). The 'cores' of
    # cloud.yaml is not reliable here: some installations store vCPUs, others
    # physical cores, so it is used as given and only as a fallback.
    if custom:
        vcpus = custom.group(1)
    elif vendor == 'gcp' and m and not m.group(2):
        vcpus = m.group(1)
    elif cfg.get('cores'):
        vcpus = f"{int(cfg['cores'])}"
    else:
        vcpus = '--'
    if cfg.get('memgb'):
        mem = f"{float(cfg['memgb']):g}"
    elif custom:
        mem = f"{int(custom.group(2)) / 1024:.0f}"
    else:
        mem = '--'
    ngpu = int(cfg.get('gpu', 0) or 0)
    if not ngpu and m and m.group(2):
        ngpu = int(m.group(1))
    model = _gpu_model(itype, cfg)
    if ngpu:
        gpus = f"{ngpu}$\\times$ {model}".strip()
    else:
        gpus = model or '--'     # a GPU family whose count is not in the name
    return vcpus, mem, gpus


def tt(name):
    return '\\texttt{' + name.replace('_', '\\_') + '}'


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('-a', '--accounts', required=True)
    p.add_argument('-s', '--start', type=sr._parse_date, required=True)
    p.add_argument('-e', '--end', type=sr._parse_date, required=True, help='inclusive')
    p.add_argument('-o', '--output', default='-')
    p.add_argument('--min-hours', type=float, default=0.0,
                   help='merge the node types with fewer instance-hours into one row per class')
    args = p.parse_args()

    root = os.environ.get('SKYWAYROOT') or os.path.join(HERE, '..')
    start, end = args.start, args.end + sr.timedelta(days=1)
    cloud = sr._load_yaml(os.path.join(root, 'etc', 'cloud.yaml'))

    frames, info = [], {}
    for name in [a.strip() for a in args.accounts.split(',') if a.strip()]:
        vendor, df, _, _ = sr.load_account(name, root)
        for ncfg in ((cloud.get(vendor) or {}).get('node-types') or {}).values():
            if ncfg.get('name'):
                info.setdefault(str(ncfg['name']), (vendor, ncfg))
        rows, _ = sr.period_rows(df, start, end)
        known = sr._known_types(cloud.get(vendor))
        rows['Category'] = [sr._classify(str(t), vendor, known, set()) for t in rows['InstanceType']]
        rows['_account'] = name
        frames.append(rows)
    rows = sr.pd.concat(frames)
    rows['InstanceType'] = rows['InstanceType'].astype(str)
    # count each session once, as skyway_report's sessions_started does (the
    # ledger can hold the same session twice); hours and cost are summed over
    # all rows, as in the report's totals
    started = (rows['_start'] >= start) & (rows['_start'] < end) & \
        ~rows.duplicated(subset=['_account', 'InstanceID', '_start', '_end'])
    rows['Started'] = started.astype(int)

    out = [f"% Node types used from {args.start:%Y-%m-%d} to {args.end:%Y-%m-%d}, "
           f"written by paper/make_usage_types.py; do not edit by hand.",
           "% Columns: node type, vCPUs, memory (GB), GPUs, sessions, instance-hours, cost."]
    total = rows.groupby('InstanceType').agg(s=('Started', 'sum'), h=('PeriodHours', 'sum'),
                                             c=('PeriodCost', 'sum'))
    ntypes = 0
    for category in sr.CATEGORIES:
        sub = rows[rows['Category'] == category]
        if sub.empty:
            continue
        g = total.loc[sub['InstanceType'].unique()].sort_values('h', ascending=False)
        ntypes += len(g)
        out.append(f"\\tablegroup{{7}}{{{category} ({len(g)} node types)}}")
        small = g[g['h'] < args.min_hours]
        for itype, r in g[g['h'] >= args.min_hours].iterrows():
            v, m, gp = specs(itype, *info.get(itype, ('gcp', {})))
            out.append(f"{tt(itype)} & {v} & {m} & {gp} & {int(r.s):,} & {r.h:,.0f} & \\${r.c:,.0f} \\\\")
        if len(small):
            out.append(f"Other ({len(small)} types) & & & & {int(small.s.sum()):,} & "
                       f"{small.h.sum():,.0f} & \\${small.c.sum():,.0f} \\\\")
    out.append("\\midrule")
    out.append(f"Total ({ntypes} node types) & & & & {int(total.s.sum()):,} & "
               f"{total.h.sum():,.0f} & \\${total.c.sum():,.0f} \\\\")

    text = '\n'.join(out) + '\n'
    if args.output == '-':
        sys.stdout.write(text)
    else:
        with open(args.output, 'w') as f:
            f.write(text)
        print(f"wrote {args.output} ({ntypes} node types)", file=sys.stderr)


if __name__ == '__main__':
    main()
