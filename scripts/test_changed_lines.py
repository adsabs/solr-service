import subprocess

import pytest

from scripts.scope import changed_lines


@pytest.fixture
def tree(tmp_path):
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=tmp_path, text=True).strip()

    git('init', '--quiet')

    def snapshot(files):
        git('read-tree', '--empty')
        for name, text in files.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        git('update-index', '--add', '--', *files)
        return git('write-tree')

    return snapshot


def test_changed_lines_use_new_coordinates_across_files_and_hunks(tmp_path, tree):
    base = tree({'config.py': 'old\nkeep\na\nb\nkeep\nend\n', 'solr/views.py': 'keep\nold\n'})
    head = tree(
        {
            'config.py': 'keep\nreplacement\nkeep\nend\nextra\n',
            'solr/views.py': 'keep\na\nb\n',
            'solr/new module.py': 'one\ntwo\n',
            'solr/tests/test_views.py': 'ignored\n',
        }
    )
    paths = ['config.py', 'solr/views.py', 'solr/new module.py']
    assert changed_lines(tmp_path, paths, base, head) == {
        'config.py': {2, 5},
        'solr/views.py': {2, 3},
        'solr/new module.py': {1, 2},
    }


def test_renames_only_select_edited_lines(tmp_path, tree):
    base = tree({'solr/old.py': 'first = True\nsecond = False\nthird = 3\n'})
    head = tree({'solr/new.py': 'first = True\nsecond = True\nthird = 3\n'})
    assert changed_lines(tmp_path, ['solr/new.py'], base, head) == {'solr/new.py': {2}}


def test_deletions_renames_and_nonproduction_edits_have_no_targets(tmp_path, tree):
    base = tree(
        {
            'config.py': 'keep\nremove\n',
            'solr/deleted.py': 'gone\n',
            'solr/before.py': 'unchanged\n',
        }
    )
    head = tree(
        {
            'config.py': 'keep\n',
            'solr/after.py': 'unchanged\n',
            'solr/tests/test_app.py': 'test\n',
            'README.md': 'documentation\n',
        }
    )
    paths = ['config.py', 'solr/after.py']
    assert changed_lines(tmp_path, paths, base, head) == {}
    assert changed_lines(tmp_path, paths, head, head) == {}


def test_missing_base_is_not_a_successful_empty_diff(tmp_path, tree):
    head = tree({'config.py': 'value = 1\n'})
    with pytest.raises(subprocess.CalledProcessError):
        changed_lines(tmp_path, ['config.py'], 'missing-base', head)
