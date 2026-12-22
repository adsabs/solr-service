"""Run mutmut's default operators in isolated copies of the service."""

import argparse
import difflib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from mutmut import Context, list_mutations, mutate

from scripts.mutation_gate import VALID_STATUSES
from scripts.scope import ROOT, changed_lines, fingerprint, mutation_inputs, production_files


# PATH selects the service interpreter, not the isolated mutmut environment.
TEST_COMMAND = [
    'python',
    '-m',
    'scripts.mutant_pytest',
    '-o',
    'addopts=',
    '-q',
    '--tb=line',
    '-x',
    '--disable-warnings',
    'solr/tests/unittests',
]
TEST_ENV = dict(
    os.environ, PYTHONDONTWRITEBYTECODE='1', PYTEST_DISABLE_PLUGIN_AUTOLOAD='1', NO_PROXY='*'
)


def _inventory(paths, selected, changes):
    entries, work, counts = [], [], {}
    for path in paths:
        ids = list_mutations(Context(filename=str(ROOT / path)))
        counts[path] = len(ids)
        for mutation in ids:
            line = mutation.line_number + 1
            entry = {
                'id': f'{path}:{line}:{mutation.index}:{mutation.line}',
                'path': path,
                'line': line,
                'status': 'not-run',
            }
            if path in selected and (changes is None or line in changes[path]):
                entry['status'] = 'pending'
                work.append((len(entries), path, mutation))
            entries.append(entry)
    return entries, work, counts


def _test(root, timeout):
    result = subprocess.run(
        TEST_COMMAND,
        cwd=root,
        env=TEST_ENV,
        timeout=timeout,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if result.returncode == 0:
        return {'status': 'survived'}

    output = result.stdout
    if result.returncode == 1 and 'ERROR collecting' not in output:
        # The standalone WSGI test runs before pytest imports the application.
        if 'ERROR: test_' in output or 'FAIL: test_' in output:
            return {'status': 'killed', 'failure': output[-4000:]}
        failures = [line for line in output.splitlines() if line.startswith(('FAILED ', 'ERROR '))]
        if failures:
            return {'status': 'killed', 'failure': '; '.join(failures)}
    raise RuntimeError(f'test runner failed (exit {result.returncode}): {output[-4000:]}')


def _baseline(root, timeout):
    result = _test(root, timeout)
    if result['status'] != 'survived':
        raise RuntimeError('unmutated baseline failed: ' + result['failure'])


def _worker(root, batch, timeout):
    # Check every copy: a missing fixture or dependency must not count as a kill.
    _baseline(root, timeout)
    results = []
    sources = {}
    for index, path, mutation in batch:
        target = root / path
        if path not in sources:
            sources[path] = target.read_text()
        source = sources[path]
        changed, count = mutate(Context(source=source, filename=str(target), mutation_id=mutation))
        if count != 1 or changed == source:
            raise RuntimeError(f'expected a single change in {path}: {mutation}')

        target.write_text(changed)
        try:
            result = _test(root, timeout)
        except subprocess.TimeoutExpired:
            result = {'status': 'timeout'}
        except RuntimeError as error:
            result = {'status': 'pending', 'error': str(error)}
        finally:
            target.write_text(source)

        result['diff'] = ''.join(
            difflib.unified_diff(
                source.splitlines(True),
                changed.splitlines(True),
                fromfile=path,
                tofile=path + ' (mutant)',
            )
        )
        results.append((index, result))
    return results


def _execute(entries, work, files, jobs, timeout):
    _baseline(ROOT, timeout)
    jobs = min(jobs, len(work))
    with tempfile.TemporaryDirectory(prefix='solr-mutation-') as temp, ProcessPoolExecutor(
        max_workers=jobs
    ) as pool:
        workers = []
        for index in range(jobs):
            root = Path(temp) / str(index)
            for name in files:
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / name, target)
            workers.append(pool.submit(_worker, root, work[index::jobs], timeout))

        for worker in workers:
            for index, result in worker.result():
                entries[index].update(result)


def _report(args):
    paths = production_files()
    if args.path is not None and args.path not in paths:
        raise ValueError(f'not a production file: {args.path}')

    changes = None
    selected = [args.path] if args.path else paths
    if args.changed_since is not None:
        changes = changed_lines(ROOT, paths, args.changed_since)
        selected = sorted(changes)

    files = mutation_inputs(paths)
    revision = fingerprint(files)
    entries, work, counts = _inventory(paths, set(selected), changes)
    if work:
        _execute(entries, work, files, args.jobs, args.timeout)
    elif changes is not None:
        print('No mutable production lines changed; skipping mutation execution.')
    else:
        raise ValueError('mutation selection is empty')

    errors = [{'id': entry['id'], 'error': entry['error']} for entry in entries if 'error' in entry]
    raw = {status: [] for status in sorted(VALID_STATUSES)}
    for entry in entries:
        if entry['status'] in raw:
            raw[entry['status']].append(entry['id'])
    report = {
        'schema_version': 1,
        'fingerprint': revision,
        'complete': changes is None and args.path is None and not errors,
        'scope': paths,
        'selected_scope': selected,
        'file_counts': counts,
        'inventory': entries,
        'raw_ids': raw,
        'errors': errors,
    }
    if changes is not None:
        report['changed_since'] = args.changed_since
        report['changed_lines'] = {path: sorted(lines) for path, lines in changes.items()}
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--jobs', type=int, default=1)
    parser.add_argument('--timeout', type=float, default=60.0)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument('--path', help='limit execution to one production file')
    selection.add_argument(
        '--changed-since', metavar='BASE', help='only mutate changed lines since BASE'
    )
    parser.add_argument('--output', default='artifacts/mutations.json')
    args = parser.parse_args(argv)
    if args.jobs < 1 or args.timeout <= 0:
        parser.error('--jobs and --timeout must be positive')

    report = _report(args)
    output = ROOT / args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + '\n')
    print(f'Wrote {len(report["inventory"])} mutants to {output}')

    counts = Counter()
    for entry in report['inventory']:
        status = entry['status']
        if status == 'not-run':
            continue
        counts[status] += 1
        if args.changed_since and status in ('survived', 'timeout'):
            print(f'{status}: {entry["id"]}')
    print(
        'Selected mutants:', sum(counts.values()), ', '.join(f'{n} {s}' for s, n in counts.items())
    )
    for error in report['errors']:
        print(f'{error["id"]}: {error["error"]}', file=sys.stderr)
    return 2 if report['errors'] or counts['timeout'] else 0


if __name__ == '__main__':
    sys.exit(main())
