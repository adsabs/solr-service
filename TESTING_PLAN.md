# Solr-service testing plan

## Required numeric gates and production scope

The production statement-line coverage gate is **at least 90%**. This is a statement-line threshold only; branch coverage is reported separately for review and is not combined with line coverage or used as a gate.

The full mutation gate requires **at least 95% raw killed/generated mutants** using the default **mutmut 2.4.5** operators, with no selection or coverage exclusions. Every generated mutant must resolve as killed or survived: there may be **no unresolved cases** (timeouts, suspicious, skipped, or untested). There must also be **no unresolved critical behavior-changing survivor**, regardless of the aggregate score.

Production scope is defined by `scripts/scope.py`: `config.py` plus every production `.py` file under `solr/`, recursively, excluding `tests/` and `__pycache__/` directories and files named `test_*.py` or `*_test.py`. The coverage report and full mutation inventory must match that scope exactly.

## Reproducible environment and commands

The offline test and mutation procedures use **uv 0.9.18** and **Python 3.8.20**. Keep the test and mutation dependencies isolated and locked; do not use date-based dependency resolution or install the mutation tool into the application test environment.

From the repository root, create and activate the test environment, then install its pinned dependencies:

```sh
uv venv --python 3.8.20 .venv
source .venv/bin/activate
uv pip sync --build-constraint build-constraints.txt test-requirements.lock
uv pip check
```

Run the suite and production coverage gate:

```sh
python -m pytest
python -m coverage json -o coverage.json
python -m scripts.coverage_gate coverage.json
```

The coverage gate checks production scope and the line threshold. Keep the JSON report for per-file line and branch review.

Mutation tooling has its own environment and lock file:

```sh
uv venv --python 3.8.20 .mutation-env
uv pip install --python .mutation-env/bin/python --build-constraint build-constraints.txt -r mutation-requirements.lock
```

After the ordinary test and coverage gates pass, generate the mutation inventory and apply the mutation gate:

```sh
python -m pytest -o addopts= scripts/
.mutation-env/bin/python -m scripts.mutation_runner --jobs 4
python -m scripts.mutation_gate artifacts/mutations.json
```

Keep the service environment active while invoking the separate mutation interpreter. The runner starts each candidate with the same WSGI test as the service suite so an import failure is distinguishable from a test collection error. The gate verifies a fingerprint of the production, test and runner inputs, including uncommitted changes. Re-run mutation testing when those inputs change.

## Recorded baseline

The recorded pre-change baseline is revision `fa676225b0ec7e7630627424d2815367474acba0`. Its offline suite reported **14 passed in 1.19s**. Coverage recorded **454/586 lines** and **155/276 branches**. The mutation inventory recorded **371 killed, 649 survived, and 5 timed out**, out of 1,025 generated mutants. These are baseline observations, not final or candidate scores.

Coverage by production file at that revision:

| File | Covered lines / statements | Covered branches / branches |
| --- | ---: | ---: |
| `config.py` | 42 / 42 | 0 / 0 |
| `solr/__init__.py` | 3 / 3 | 0 / 0 |
| `solr/app.py` | 43 / 46 | 9 / 12 |
| `solr/models.py` | 18 / 19 | 0 / 0 |
| `solr/views.py` | 348 / 476 | 146 / 264 |
| **Total** | **454 / 586** | **155 / 276** |

Baseline mutation counts by production file:

| File | Generated | Killed | Survived | Timed out |
| --- | ---: | ---: | ---: | ---: |
| `config.py` | 204 | 40 | 164 | 0 |
| `solr/app.py` | 49 | 31 | 18 | 0 |
| `solr/models.py` | 30 | 10 | 20 | 0 |
| `solr/views.py` | 742 | 290 | 447 | 5 |
| **Total** | **1,025** | **371** | **649** | **5** |

The baseline was measured locally on the original service and tests, not by that revision's CI workflow. The upstream montysolr reference was `9eea6f366dbcbb6403c523a98d763e7b659291db`.

## Contract and test matrix

Test externally observable behavior: what clients receive, what each upstream receives, and what is persisted. Use route-level Flask client tests for end-to-end contracts and direct helper tests for dense boundary conditions. The upstream montysolr checkout is a fixture reference, not a runtime dependency. Its deployed Solr handlers are defined in `deploy/adsabs/server/solr/collection1/conf/solrconfig.xml`; keep the referenced revision recorded above.

Use strict offline mocks: real `requests` serialization, no external network, exact expected request sequence, captured method/absolute URL/Host/headers/cookies/repeated parameters/body, and finite Vault/BibLib responses. Multipart assertions compare names, filenames, MIME types, and bytes, not random boundaries or dictionary order. A small ordered corpus should use distinct IDs and preserve `numFound` independently from pagination. Avoid importing proxy policy into mocks or using it to determine expected upstream requests.

| Priority / area | Consumer-visible cases and assertions |
| --- | --- |
| P0 field policy | Mixed case, whitespace, comma lists, repeated keys, protected-only `fl`, wildcard alone/mixed, `cites.fl`, and allowed/denied `hl.fl`, `facet.field`, `facet.pivot`, `stats.field`, and `sort`. Check exact outbound fields and filters. Cover users with different, absent, and empty grants; `*:*`; multiple grants; identity-header precedence/default; existing and nested `fq`; and per-request isolation. Wildcards must not expose denied fields; grants remain scoped to their intended field/filter. |
| P0 routing and identity | Exercise GET search, embedded search, and direct bigquery POST for regular, absent-credential, UID `1`, bot plus UID `1`, conflicting forwarded/direct tokens, and forwarded-header lengths 7 and 8. Assert exact destination and `Host` (derived from the final selected URL), trace/internal logging parameters, and authorization forwarding only to the expected Vault/BibLib requests. Round-trip only the approved `sroute` cookie and prove client isolation. |
| P0 highlights | Compare default search and other handlers; absent/present/false `hl`, explicit/derived `hl.q`, publisher injection without duplication, and mixed allowed/blocked publishers across scalar/list/case/absent forms. Remove blocked `body`/`ack` highlights while preserving allowed fields and other IDs. Cover snippet boundaries `L-1/L/L+1`, oversized and adjacent/distant matches, odd padding, both text edges, markup counting, and malformed highlight data. Highlight-processing failures on GET and POST fail closed with 502 rather than disclose unredacted content. |
| P0 responses and persistence | Successful GET processing adds string `"true"` under `filtered`; with deterministic time, assert one committed `QueryLog` with exact query, bytes (including zero), timestamp, and duration. Assert no row for missing query/bytes, upstream failure, or direct POST. Cover missing/malformed docs, invalid JSON, DB commit failure, 400/429/502/503 response bodies/status/content type, `Server`, configured cache only on 200, cookies, and discarded upstream-only headers. Distinguish connection errors/timeouts from HTTP errors. |
| P1 parameters | `rows`, nested `.rows`, and `start`: missing, invalid, repeated/conflicting, negative, zero, cap boundaries. Check first-value parsing, defaults, clamping, and actual page IDs. Assert forced `wt=json`, `timeAllowed` with/without `cursorMark`, supplied values, injected values without overwrite, `boostType`, explicit `defType`, and snippet/fragment clamps including `hl.maxHighlightCharacters`. |
| P1 bigquery streams | Form/query/JSON precedence; raw CSV bitset filters versus multipart behavior; named inline values, files, repeated names, multiple distinct `docs()` in `q`/`fq`, duplicates, unrelated uploads, empty and unterminated references. Assert exact stream bytes, URL removal of inline CSV, no unnecessary lookups, and malformed POST returns `400 {"error":"Malformed request"}` without a Solr call. Preserve valid upload streams. |
| P1 document sources | Vault JSON-encoded `query`: URL-decoded value before `bigquery` fallback, missing value, malformed response, missing auth, 400/403/404 and transport errors. BibLib overlapping pages, missing totals, exact total, short/empty page, and no progress. Assert rows/offsets, bounded calls, deduplicated CSV rows independent of set order, and no final dispatch after resolution failure. Malformed docs/UID and missing upstream auth return 400. |
| P2 web services | Discovery, status, alternate/trailing slash, methods, and representation. Assert advertised methods/scopes/rate limits and 405 where appropriate; verify `/qtree` parse-error and `/tvrh` vector response shapes. `/bigquery` supports GET and POST. |

Keep outbound request expectations independent from returned-document assertions. Script response bodies, headers, and statuses; do not make mocks silently enforce proxy policy. For successful search fixtures, preserve unrelated facets, stats, partial-result metadata, and the response shapes used by `/qtree` and `/tvrh`. For uploads, decode multipart using its declared boundary and preserve duplicate part names.

## CI execution and artifacts

Every pull request runs the service unit tests and coverage gate, then mutates only added or modified production lines in the tested merge commit relative to the PR base SHA. Test-only changes, deletions and non-mutatable edits still run the unit tests. The mutation job reports survivors for review; Git, runner or baseline failures fail the job. Partial reports cannot satisfy the full mutation gate. To reproduce on a feature branch, run `.mutation-env/bin/python -m scripts.mutation_runner --jobs 4 --changed-since "$(git merge-base origin/master HEAD)"` (substitute the PR's actual target branch).

Scheduled and manually dispatched workflows run the full production mutation inventory and enforce the mutation gate. CI archives the revision/environment record, decision-plan copy, test report, coverage JSON and mutation artifacts, including reports on failed jobs where available. The coverage job's artifact is consumed by the Coveralls job and uploaded to Coveralls.

For local diagnosis, `scripts.mutation_runner --path <production-file>` can target one file, but that result is advisory only: selection means it does not cover the full production scope and cannot satisfy the raw full-scope mutation gate. Use the unselected default run for a gate result.

## Verified manual regression probes

Retain and rerun these already verified probes when the related routing, policy, windowing, or document-source logic changes:

- Exercise anonymous and bot identities (including bot plus UID `1`) and assert the selected destination and matching `Host`; catch swapped anonymous/bot precedence.
- Exercise a request with a user grant and inspect the outbound filters; assert the grant filter remains present and scoped correctly.
- Exercise window boundaries and assert the span covers the intended endpoints without an extra or missing item.
- Exercise BibLib pagination with enough results to require another page; assert requests continue until the expected total is resolved rather than stopping one page early.

These complement, but do not replace, the automated matrix and full gates.

## Approved behavior decisions

These decisions are the expected contract, not open questions:

- Wildcard field requests are deny-filtered; they do not expose protected fields. User grants are scoped to their intended filter/field, including nested field requests.
- `Host` follows the final selected upstream URL (including bot/anonymous routing), rather than a previously derived default destination.
- Highlighted GET and POST processing fails closed with 502 if processing fails; it must not fall back to unredacted upstream text.
- Malformed `docs()` input, invalid UID, and missing required upstream authentication are rejected with 400.
- Negative `rows` and `start` values are clamped to zero. Valid upload streams are preserved, including multiple files/parts.

## Pre-refactor candidate evidence

The reviewed candidate based on `fa676225` passed 294 service tests under two hash seeds and 31 tooling tests. It covered 486/489 production statements (99.39%) and 193/196 branches. The full run killed 834/870 mutants (95.86%) with no unresolved cases. These are measurements, not fixed test counts.

| File | Killed / generated | Remaining gaps |
| --- | ---: | --- |
| `config.py` | 190 / 203 | Logging, ORM tracking, and empty injection defaults. The deployment affinity map has no in-service consumer; the proxy's actual `sroute` forwarding is tested separately. |
| `solr/app.py` | 40 / 49 | Standalone development server, SQLite isolation beyond rollback, and equivalent slash or media-type behavior through Flask-RESTful. |
| `solr/models.py` | 30 / 30 | None. |
| `solr/views.py` | 574 / 588 | Internal error and log wording, equivalent fallback values for absent headers and stream prefixes, and equivalent extraction of the final dotted parameter component. |

The initializer generated no mutants. All 36 survivors remain in the denominator. Review of their diffs found no remaining critical behavior change in the supported service routes. Re-evaluate `inventory[].diff` for each candidate, especially if the deployment starts consuming the affinity map.

## Review and sign-off

Use missing production lines/branches and mutation survivor diffs to choose tests; do not pin implementation details or weaken existing assertions to raise a score. The required mutation gate is separate from the runner's completion status. Review every survivor, timeout, and incomplete/error status; do not count a timeout as a kill. Critical behavior-changing mutations in field restrictions, publisher redaction, credential/cookie isolation, destination selection, or request caps require resolution even if aggregate thresholds pass.

Archive the candidate revision, environment versions, test report, coverage JSON, mutation inventory and counts, and survivor dispositions. Baseline values above are historical only; publish actual candidate results from its own artifacts and never claim baseline values as final scores.
