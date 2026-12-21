
[![Coverage Status](https://coveralls.io/repos/adsabs/solr-service/badge.svg?branch=master&service=github)](https://coveralls.io/github/adsabs/solr-service?branch=master)

# Microservice responsible for proxying requests to Solr

This service is a part of the ADS API. It is a tiny proxy in front of the SOLR.

## Development/Installation

Use [uv](https://docs.astral.sh/uv/) 0.9.18 with Python 3.8.20 for the locked development environment:

```sh
uv venv --python 3.8.20 .venv
source .venv/bin/activate
uv pip sync --build-constraint build-constraints.txt test-requirements.lock
uv pip check
```

Set the Solr URL before starting the standalone service so all handler URLs use the same origin:

```sh
SOLR_SERVICE_URL=http://localhost:8983/solr python cors.py
```

Production uses Gunicorn (`wsgi.py`) behind the `adsws` gateway. Run `python -m pytest` for offline tests. See [TESTING_PLAN.md](TESTING_PLAN.md) for mutation testing and CI gates.

## Request policy

Wildcard field requests exclude protected fields. Grants and filters apply only to the requested scope. Each upstream request uses its destination's `Host`.

Highlight-processing failures return 502 rather than unredacted results. Malformed document references, invalid UIDs, and missing required upstream authentication return 400. Negative pagination values are clamped to zero. Uploads preserve repeated file fields.

## Specifying Limits

Additional facets can be made available to users by specifying them in the `Limits` table. The table takes one `facet` along with an associated filter per user per line.
these entries are currently inserted manually
```sql
INSERT INTO public.limits (uid, field, filter)
VALUES (user_id, solr_field, filter);
```
The `filter` can be `*:*`.

## End User Api Documentation

The API documentation is available at: https://github.com/adsabs/adsabs.github.io/blob/new-api/content/v1/search.md
