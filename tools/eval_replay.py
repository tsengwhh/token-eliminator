#!/usr/bin/env python3
#: role: cli
"""Replay fixed evaluation cases through an injected runner in temporary directories."""
import argparse
import json
import math
from pathlib import Path
import shlex
import statistics
import subprocess
import sys
import tempfile
import time

OUTCOMES = ('pass', 'bounce', 'escalate')


def reject_json_constant(value):
    raise ValueError(f'invalid JSON constant: {value}')


def load_manifest(path, selected):
    """Validate inputs before starting any assigned run."""
    data = json.loads(Path(path).read_text(), parse_constant=reject_json_constant)
    if not isinstance(data, dict) or not isinstance(data.get('cases'), list) or not data['cases']:
        raise ValueError('manifest must contain a nonempty cases list')
    for case in data['cases']:
        if (not isinstance(case, dict) or not isinstance(case.get('id'), str)
                or not case['id'].strip() or case.get('expected') not in OUTCOMES):
            raise ValueError('each case needs a nonempty string id and a valid expected outcome')
    variants = data.get('variants', {'default': {}})
    if not isinstance(variants, dict) or not variants:
        raise ValueError('variants must be a nonempty object')
    if selected and any(name not in variants for name in selected):
        raise ValueError('unknown variant requested')
    return data['cases'], {name: variants[name] for name in (selected or variants)}


def run_case(case, variant, config, command, timeout):
    """Return the case result and its independently measured elapsed time."""
    with tempfile.TemporaryDirectory(prefix='eval-replay-') as directory:
        case_input = dict(id=case['id'], variant=variant, variant_config=config,
                          payload=case.get('payload', {}))
        path = Path(directory) / 'case_input.json'
        path.write_text(json.dumps(case_input))
        started = time.monotonic()
        output = None
        reported_wall_s = None
        try:
            completed = subprocess.run([*command, str(path)], cwd=directory,
                                       timeout=timeout, capture_output=True, text=True)
            if completed.returncode == 0:
                lines = [line for line in completed.stdout.splitlines() if line.strip()]
                output = json.loads(lines[-1], parse_constant=reject_json_constant)
                if not isinstance(output, dict) or output.get('outcome') not in OUTCOMES:
                    output = None
                elif not math.isfinite(float(output.get('cost_usd', 0.0))):
                    output = None
                elif 'wall_s' in output:
                    reported_wall_s = float(output['wall_s'])
                    if not math.isfinite(reported_wall_s):
                        output = None
        except (OSError, subprocess.TimeoutExpired, UnicodeError, ValueError, TypeError, IndexError, OverflowError):
            output = None
        elapsed = time.monotonic() - started
    result = {'id': case['id'], 'status': 'valid' if output is not None else 'failed',
            'expected': case['expected'], 'outcome': output['outcome'] if output is not None else 'unknown',
            'cost_usd': float(output.get('cost_usd', 0.0)) if output is not None else 0.0,
            'wall_s': elapsed}
    if output is not None and reported_wall_s is not None:
        result['wall_s'] = reported_wall_s
    return result, elapsed


def evaluate(cases, variants, command, timeout):
    """Keep all assigned cases in metric denominators, including failed runs."""
    reports = {}
    for name, config in variants.items():
        runs = [run_case(case, name, config, command, timeout) for case in cases]
        results = [result for result, _ in runs]
        negatives = [r for r in results if r['expected'] != 'pass']
        positives = [r for r in results if r['expected'] == 'pass']
        def flagged_rate(rows):
            return sum(r['outcome'] in ('bounce', 'escalate') for r in rows) / len(rows) if rows else None
        valid = sum(r['status'] == 'valid' for r in results)
        reports[name] = {'total': len(results), 'valid': valid, 'failed': len(results) - valid,
                         'accuracy': sum(r['outcome'] == r['expected'] for r in results) / len(results),
                         'catch_rate': flagged_rate(negatives), 'false_positive_rate': flagged_rate(positives),
                         'total_cost_usd': sum(r['cost_usd'] for r in results),
                         'median_wall_s': statistics.median(elapsed for _, elapsed in runs),
                         'results': results}
    return {'variants': reports}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', required=True)
    parser.add_argument('--runner', required=True)
    parser.add_argument('--variant', action='append')
    parser.add_argument('--timeout', type=float, default=120)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    try:
        cases, variants = load_manifest(args.manifest, args.variant)
        command = shlex.split(args.runner)
        if not command or not math.isfinite(args.timeout) or args.timeout <= 0:
            raise ValueError('runner must be nonempty and timeout must be positive and finite')
    except (OSError, UnicodeError, ValueError) as error:
        parser.error(str(error))
    report = evaluate(cases, variants, command, args.timeout)
    if args.json:
        print(json.dumps(report))
    else:
        for name, metrics in report['variants'].items():
            print(f'{name}: ' + json.dumps({k: v for k, v in metrics.items() if k != 'results'}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
