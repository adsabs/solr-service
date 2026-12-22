#!/usr/bin/env python
"""Validate mutation reports against the complete production scope."""

import argparse
import json
import sys
from pathlib import Path

from scripts.scope import fingerprint, mutation_inputs, production_files

REQUIRED_KILL_PERCENT = 95
VALID_STATUSES = {'killed', 'survived', 'timeout', 'suspicious', 'skipped', 'untested'}


def validate_report(report, expected_scope=None):
    if not isinstance(report, dict) or report.get('schema_version') != 1:
        raise ValueError('unsupported mutation report schema')
    if report.get('complete') is not True:
        raise ValueError('mutation report is incomplete')
    if report.get('errors'):
        raise ValueError('mutation report contains infrastructure errors')

    expected = sorted(set(expected_scope if expected_scope is not None else production_files()))
    scope = report.get('scope')
    if not isinstance(scope, list) or scope != expected:
        raise ValueError('report scope does not match production_files()')
    if report.get('selected_scope') != expected:
        raise ValueError('report did not execute the full production scope')

    if report.get('fingerprint') != fingerprint(mutation_inputs(production_files())):
        raise ValueError('mutation report is stale: production or test inputs changed')

    inventory = report.get('inventory')
    if not isinstance(inventory, list) or not inventory:
        raise ValueError('mutation inventory is missing or empty')
    ids = []
    statuses = {status: [] for status in VALID_STATUSES}
    for item in inventory:
        if not isinstance(item, dict):
            raise ValueError('malformed inventory entry')
        mutant_id, path, line, status = (
            item.get('id'),
            item.get('path'),
            item.get('line'),
            item.get('status'),
        )
        if not isinstance(mutant_id, str) or not mutant_id:
            raise ValueError('mutation ID is missing')
        if path not in expected or not isinstance(line, int) or line < 1:
            raise ValueError('mutation has invalid production path or line')
        if status not in VALID_STATUSES:
            raise ValueError('mutation has unresolved status: {}'.format(status))
        ids.append(mutant_id)
        statuses[status].append(mutant_id)
        if not isinstance(item.get('diff'), str):
            raise ValueError('mutation diff is missing')
    if len(ids) != len(set(ids)):
        raise ValueError('duplicate mutation IDs in inventory')
    file_counts = report.get('file_counts')
    if not isinstance(file_counts, dict) or set(file_counts) != set(expected):
        raise ValueError('file counts do not match production scope')
    actual_counts = {path: 0 for path in expected}
    for item in inventory:
        actual_counts[item['path']] += 1
    for path, count in file_counts.items():
        if type(count) is not int or count < 0:
            raise ValueError('file counts must be nonnegative integers')
        if count != actual_counts[path]:
            raise ValueError('file counts do not reconcile with inventory')

    raw_ids = report.get('raw_ids')
    if not isinstance(raw_ids, dict) or set(raw_ids) != set(statuses):
        raise ValueError('raw mutation statuses are missing or unexpected')
    for status, expected_ids in statuses.items():
        actual = raw_ids.get(status)
        if (
            not isinstance(actual, list)
            or len(actual) != len(set(actual))
            or set(actual) != set(expected_ids)
        ):
            raise ValueError('raw IDs do not reconcile for status {}'.format(status))

    unresolved = sum(
        len(statuses[status]) for status in ('timeout', 'suspicious', 'skipped', 'untested')
    )
    if unresolved:
        raise ValueError('mutation report contains {} unresolved mutants'.format(unresolved))
    generated = len(inventory)
    killed = len(statuses['killed'])
    if generated == 0 or 100 * killed < REQUIRED_KILL_PERCENT * generated:
        raise ValueError(
            'mutation score below {}%: {}/{}'.format(REQUIRED_KILL_PERCENT, killed, generated)
        )
    return {'generated': generated, 'killed': killed, 'score': 100.0 * killed / generated}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('report', nargs='?', default='artifacts/mutations.json')
    args = parser.parse_args(argv)
    try:
        with Path(args.report).open() as stream:
            report = json.load(stream)
        result = validate_report(report)
    except (OSError, ValueError) as error:
        print('Mutation gate failed: {}'.format(error), file=sys.stderr)
        return 1
    print('Mutation gate passed: {killed}/{generated} killed ({score:.2f}%)'.format(**result))
    return 0


if __name__ == '__main__':
    sys.exit(main())
