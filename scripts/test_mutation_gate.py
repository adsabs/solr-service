import pytest

from scripts.mutation_gate import validate_report
from scripts.scope import fingerprint, mutation_inputs, production_files


SCOPE = ['config.py', 'solr/views.py']


def report(killed=19):
    entries = []
    raw = {
        'killed': [],
        'survived': [],
        'timeout': [],
        'suspicious': [],
        'skipped': [],
        'untested': [],
    }
    file_counts = {path: 0 for path in SCOPE}
    for index in range(20):
        path = SCOPE[index % len(SCOPE)]
        file_counts[path] += 1
        status = 'killed' if index < killed else 'survived'
        mutant_id = 'mutant-{}'.format(index)
        entries.append(
            {
                'id': mutant_id,
                'path': path,
                'line': index + 1,
                'diff': '--- original\n+++ mutant\n',
                'status': status,
            }
        )
        raw[status].append(mutant_id)
    return {
        'schema_version': 1,
        'complete': True,
        'scope': list(SCOPE),
        'fingerprint': fingerprint(mutation_inputs(production_files())),
        'selected_scope': list(SCOPE),
        'inventory': entries,
        'file_counts': file_counts,
        'raw_ids': raw,
        'errors': [],
    }


def test_gate_accepts_exact_95_percent_score():
    result = validate_report(report(), expected_scope=SCOPE)

    assert result == {'generated': 20, 'killed': 19, 'score': 95.0}


def test_gate_rejects_score_below_threshold():
    with pytest.raises(ValueError, match='below 95%'):
        validate_report(report(killed=18), expected_scope=SCOPE)


@pytest.mark.parametrize(
    'bad_scope',
    [
        ['config.py'],
        ['config.py', 'solr/views.py', 'solr/models.py'],
        ['config.py', 'config.py'],
    ],
)
def test_gate_rejects_missing_extra_or_duplicate_scope(bad_scope):
    result = report()
    result['scope'] = bad_scope
    with pytest.raises(ValueError, match='scope'):
        validate_report(result, expected_scope=SCOPE)


def test_gate_rejects_stale_results():
    result = report()
    result['fingerprint'] = 'previous-revision'

    with pytest.raises(ValueError, match='stale'):
        validate_report(result, expected_scope=SCOPE)


def test_gate_rejects_partial_feedback_report():
    result = report()
    result['complete'] = False
    with pytest.raises(ValueError, match='incomplete'):
        validate_report(result, expected_scope=SCOPE)


def test_gate_rejects_infrastructure_errors():
    result = report()
    result['errors'] = ['runner failed']
    with pytest.raises(ValueError, match='infrastructure errors'):
        validate_report(result, expected_scope=SCOPE)


def test_gate_rejects_unresolved_timeout_even_above_score_threshold():
    result = report()
    result['inventory'][-1]['status'] = 'timeout'
    result['raw_ids']['survived'].remove(result['inventory'][-1]['id'])
    result['raw_ids']['timeout'].append(result['inventory'][-1]['id'])
    with pytest.raises(ValueError, match='unresolved mutants'):
        validate_report(result, expected_scope=SCOPE)


def test_gate_reconciles_raw_ids_and_inventory():
    result = report()
    result['raw_ids']['killed'].pop()
    with pytest.raises(ValueError, match='reconcile'):
        validate_report(result, expected_scope=SCOPE)


def test_gate_rejects_duplicate_ids():
    duplicate = report()
    duplicate['inventory'][1]['id'] = duplicate['inventory'][0]['id']
    with pytest.raises(ValueError, match='duplicate mutation IDs'):
        validate_report(duplicate, expected_scope=SCOPE)


def test_gate_rejects_pending_mutants():
    unresolved = report()
    unresolved['inventory'][0]['status'] = 'pending'
    with pytest.raises(ValueError, match='unresolved status'):
        validate_report(unresolved, expected_scope=SCOPE)


def test_gate_accepts_file_with_zero_mutants():
    result = report()
    result['scope'].append('solr/__init__.py')
    result['scope'].sort()
    result['selected_scope'].append('solr/__init__.py')
    result['selected_scope'].sort()
    result['file_counts']['solr/__init__.py'] = 0

    validated = validate_report(result, expected_scope=SCOPE + ['solr/__init__.py'])

    assert validated['generated'] == 20


@pytest.mark.parametrize('bad_count', [-1, 1.5, True, '2'])
def test_gate_rejects_invalid_file_counts(bad_count):
    result = report()
    result['file_counts']['config.py'] = bad_count
    with pytest.raises(ValueError, match='nonnegative integers'):
        validate_report(result, expected_scope=SCOPE)


@pytest.mark.parametrize(
    'mutation',
    [
        lambda counts: counts.pop('config.py'),
        lambda counts: counts.update({'other.py': 0}),
    ],
)
def test_gate_rejects_missing_or_extra_file_counts(mutation):
    result = report()
    mutation(result['file_counts'])
    with pytest.raises(ValueError, match='file counts'):
        validate_report(result, expected_scope=SCOPE)


def test_gate_rejects_file_count_mismatch():
    result = report()
    result['file_counts']['config.py'] -= 1
    with pytest.raises(ValueError, match='counts do not reconcile'):
        validate_report(result, expected_scope=SCOPE)


def test_gate_rejects_mutant_outside_scope():
    result = report()
    result['inventory'][0]['path'] = 'solr/tests/test_example.py'
    with pytest.raises(ValueError, match='invalid production path'):
        validate_report(result, expected_scope=SCOPE)
