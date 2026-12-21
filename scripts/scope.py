"""Shared definition of the production Python files in this repository."""

import hashlib
import os
import re
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def production_files():
    paths = ["config.py"]
    for path in (ROOT / "solr").rglob("*.py"):
        relative = path.relative_to(ROOT)
        if {"tests", "__pycache__"}.intersection(relative.parts):
            continue
        if path.match("test_*.py") or path.match("*_test.py"):
            continue
        paths.append(relative.as_posix())
    return sorted(paths)


def mutation_inputs(paths):
    """The gate must fingerprint the same sources that workers actually run."""
    files = set(paths)
    for folder in ("solr/tests", "alembic"):
        files.update(
            path.relative_to(ROOT).as_posix()
            for path in (ROOT / folder).rglob("*")
            if path.is_file() and "__pycache__" not in path.parts
        )
    files.update(
        (
            "pytest.ini",
            "alembic.ini",
            "requirements.txt",
            "dev-requirements.txt",
            "wsgi.py",
            "scripts/mutant_pytest.py",
            "scripts/mutation_runner.py",
            "scripts/scope.py",
            "test-requirements.lock",
            "mutation-requirements.lock",
        )
    )
    return sorted(files)


def fingerprint(files):
    digest = hashlib.sha256()
    for name in files:
        digest.update(name.encode() + b"\0")
        digest.update(hashlib.sha256((ROOT / name).read_bytes()).digest())
    return digest.hexdigest()


def changed_lines(root, paths, base, head="HEAD"):
    """Return one-based, post-image production line numbers, excluding deletions."""
    # Use a distinct addition marker: source text beginning with '++ ' must
    # never be mistaken for the next patch's '+++ ' filename header.
    patch = subprocess.check_output(
        [
            "git",
            "-c",
            "core.quotePath=false",
            "diff",
            "--no-color",
            "--no-prefix",
            "--no-ext-diff",
            "--no-textconv",
            "--unified=0",
            "--find-renames",
            # Include old names for rename detection, even when no longer in scope.
            "--output-indicator-new=>",
            base,
            head,
            "--",
            "*.py",
        ],
        cwd=root,
    )
    scope = set(paths)
    changed = {}
    path = None
    for line in patch.split(b"\n"):
        if line.startswith(b"+++ "):
            path = os.fsdecode(line[4:].rstrip(b"\t"))
        elif line.startswith(b"@@ ") and path in scope:
            match = re.match(rb"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", line)
            if not match:
                raise ValueError("Invalid Git hunk header: {!r}".format(line))
            start = int(match[1])
            count = int(match[2] or 1)
            if count:
                changed.setdefault(path, set()).update(range(start, start + count))
    return changed
