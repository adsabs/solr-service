import json

import pytest

from scripts import coverage_gate


SCOPE = ["solr/app.py", "solr/service.py"]


def report(covered=9, missing=1, branches=(0, 0)):
    files = {}
    for path, missing_branches in zip(SCOPE, branches):
        files[path] = {
            "summary": {
                "num_statements": 5,
                "covered_lines": 5 if path == SCOPE[0] else covered - 5,
                "missing_lines": 0 if path == SCOPE[0] else missing,
                "excluded_lines": 0,
                "num_branches": 2,
                "covered_branches": 2 - missing_branches,
                "missing_branches": missing_branches,
            }
        }
    totals = {
        "num_statements": 10,
        "covered_lines": covered,
        "missing_lines": missing,
        "excluded_lines": 0,
        "num_branches": 4,
        "covered_branches": 4 - sum(branches),
        "missing_branches": sum(branches),
    }
    return {"files": files, "totals": totals}


def run_report(tmp_path, monkeypatch, data):
    monkeypatch.setattr(coverage_gate, "production_files", lambda: SCOPE)
    path = tmp_path / "coverage.json"
    path.write_text(json.dumps(data))
    return coverage_gate.main([str(path)])


@pytest.mark.parametrize("covered, branches, status", [(9, (2, 2), 0), (8, (0, 0), 1)])
def test_only_statement_coverage_gates_the_build(tmp_path, monkeypatch, covered, branches, status):
    data = report(covered, 10 - covered, branches)
    assert run_report(tmp_path, monkeypatch, data) == status


def test_report_rejects_missing_production_file(tmp_path, monkeypatch, capsys):
    incomplete = report()
    del incomplete["files"][SCOPE[0]]
    assert run_report(tmp_path, monkeypatch, incomplete) == 2
    assert "missing production scope" in capsys.readouterr().err


def test_mismatched_total(tmp_path, monkeypatch, capsys):
    inconsistent = report()
    inconsistent["totals"]["covered_lines"] = 8
    assert run_report(tmp_path, monkeypatch, inconsistent) == 2
    assert "does not match file summaries" in capsys.readouterr().err


def test_negative_count(tmp_path, monkeypatch, capsys):
    invalid = report()
    invalid["totals"]["num_branches"] = -1
    assert run_report(tmp_path, monkeypatch, invalid) == 2
    assert "cannot be negative" in capsys.readouterr().err


def test_empty_scope_fails(tmp_path, monkeypatch, capsys):
    empty = report()
    for data in empty["files"].values():
        data["summary"]["num_statements"] = 0
        data["summary"]["covered_lines"] = 0
        data["summary"]["missing_lines"] = 0
    empty["totals"]["num_statements"] = 0
    empty["totals"]["covered_lines"] = 0
    empty["totals"]["missing_lines"] = 0
    assert run_report(tmp_path, monkeypatch, empty) == 2
    assert "zero production statements" in capsys.readouterr().err
