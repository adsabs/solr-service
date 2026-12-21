#!/usr/bin/env python
"""Check production line coverage and print a per-file branch-miss report."""

import json
import sys

from scripts.scope import production_files


MINIMUM_PERCENT = 90
COUNT_FIELDS = (
    "num_statements",
    "covered_lines",
    "missing_lines",
    "excluded_lines",
    "num_branches",
    "covered_branches",
    "missing_branches",
)


def _normalized_path(path):
    path = path.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path


def _validate_report(report, expected):
    if not isinstance(report, dict):
        raise ValueError("root must be an object")
    files = report.get("files")
    if not isinstance(files, dict):
        raise ValueError("'files' must be an object")

    by_path = {}
    for path, data in files.items():
        if not isinstance(path, str):
            raise ValueError("file paths must be strings")
        normalized = _normalized_path(path)
        if normalized in by_path:
            raise ValueError("duplicate file path '{}'".format(normalized))
        by_path[normalized] = data

    extra = sorted(set(by_path) - set(expected))
    missing = [path for path in expected if path not in by_path]
    if extra or missing:
        if extra:
            raise ValueError("files outside production scope: {}".format(", ".join(extra)))
        raise ValueError("missing production scope: {}".format(", ".join(missing)))

    totals = report.get("totals")
    if not isinstance(totals, dict):
        raise ValueError("'totals' must be an object")
    summaries = []
    for path in expected:
        data = by_path[path]
        if not isinstance(data, dict) or not isinstance(data.get("summary"), dict):
            raise ValueError("missing summary for {}".format(path))
        summaries.append(data["summary"])

    for field in COUNT_FIELDS:
        if field not in totals or any(field not in summary for summary in summaries):
            raise ValueError("missing count '{}'".format(field))
        values = [totals[field]] + [summary[field] for summary in summaries]
        if any(type(value) is not int for value in values):
            raise ValueError("count '{}' must be an integer".format(field))
        if any(value < 0 for value in values):
            raise ValueError("count '{}' cannot be negative".format(field))
        if totals[field] != sum(summary[field] for summary in summaries):
            raise ValueError("total '{}' does not match file summaries".format(field))

    for summary in summaries + [totals]:
        if summary["covered_lines"] + summary["missing_lines"] != summary["num_statements"]:
            raise ValueError("line counts do not match statement total")
        if summary["covered_branches"] + summary["missing_branches"] != summary["num_branches"]:
            raise ValueError("branch counts do not match branch total")

    if totals["num_statements"] == 0:
        raise ValueError("zero production statements")
    return by_path, totals


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: python -m scripts.coverage_gate coverage.json", file=sys.stderr)
        return 2

    report_path = argv[0]
    try:
        with open(report_path, "r") as report_file:
            report = json.load(report_file)
        expected = production_files()
        by_path, totals = _validate_report(report, expected)
    except (IOError, ValueError) as error:
        print("invalid coverage report {}: {}".format(report_path, error), file=sys.stderr)
        return 2

    print("Branch misses by production file:")
    for path in expected:
        summary = by_path[path]["summary"]
        print(
            "  {}: {}/{} missing".format(path, summary["missing_branches"], summary["num_branches"])
        )

    statements = totals["num_statements"]
    covered_lines = totals["covered_lines"]
    percentage = 100.0 * covered_lines / statements
    print(
        "Production line coverage: {} of {} statements ({:.2f}%)".format(
            covered_lines, statements, percentage
        )
    )
    if 100 * covered_lines < MINIMUM_PERCENT * statements:
        print(
            "FAIL: production line coverage is below {}%".format(MINIMUM_PERCENT), file=sys.stderr
        )
        return 1
    print("PASS: production line coverage is at least {}%".format(MINIMUM_PERCENT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
