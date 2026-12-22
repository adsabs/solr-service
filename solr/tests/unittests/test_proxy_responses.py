import datetime
from io import BytesIO
from types import SimpleNamespace

import pytest
import requests
from sqlalchemy import text

from solr.models import QueryLog
import solr.views as views


BLOCKED_RESPONSE = {
    "responseHeader": {"params": {"q": "title:restricted"}},
    "response": {
        "numFound": 1,
        "start": 0,
        "docs": [{"id": "blocked-1", "publisher": "IEEE"}],
    },
    "highlighting": {"blocked-1": {"body": ["<em>snippet</em>"]}},
    "allocatedBytes": 0,
}


class FrozenDateTime(datetime.datetime):
    calls = 0

    @classmethod
    def now(cls, tz=None):
        cls.calls += 1
        if cls.calls == 1:
            return cls(2024, 2, 3, 4, 5, 6, 123456, tzinfo=tz)
        return cls(2024, 2, 3, 4, 5, 8, 654321, tzinfo=tz)


def query_logs(app):
    return app.db.session.query(QueryLog).order_by(QueryLog.id).all()


@pytest.fixture
def reject_query_log_inserts(app):
    with app.db.engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TRIGGER reject_query_log BEFORE INSERT ON query_log "
                "BEGIN SELECT RAISE(FAIL, 'query log unavailable'); END"
            )
        )


def test_successful_get_filters_and_commits_query_log(app, app_logs, client, monty, monkeypatch):
    monty.expect("/select", body=BLOCKED_RESPONSE)
    FrozenDateTime.calls = 0
    monkeypatch.setattr(
        views,
        "datetime",
        SimpleNamespace(datetime=FrozenDateTime, timezone=datetime.timezone),
    )

    response = client.get(
        "/query",
        query_string={"q": "title:restricted", "hl": "true"},
        headers={"Authorization": "Bearer distinctive-secret"},
    )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["filtered"] == "true"
    assert "body" not in payload["highlighting"]["blocked-1"]
    assert "<em>snippet</em>" not in response.get_data(as_text=True)
    logs = query_logs(app)
    assert len(logs) == 1
    assert logs[0].query == "title:restricted"
    assert logs[0].allocated_bytes == 0
    assert logs[0].timestamp == FrozenDateTime(2024, 2, 3, 4, 5, 6, 123456)
    assert logs[0].request_duration == datetime.timedelta(seconds=2, microseconds=530865)
    assert any("title:restricted" in message and "0" in message for message in app_logs)
    assert all("distinctive-secret" not in message for message in app_logs)


def test_successful_get_response_headers_are_filtered(app, client, monty):
    body = {
        "responseHeader": {"params": {"q": "title:plain"}},
        "response": {"numFound": 0, "start": 0, "docs": []},
    }
    monty.expect(
        "/select",
        body=body,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Set-Cookie": "sroute=upstream; Path=/",
            "X-Upstream-Secret": "discard-me",
        },
    )

    response = client.get("/query", query_string={"q": "title:plain"})

    assert response.status_code == 200
    assert response.headers["Content-Type"].startswith("application/json")
    assert response.headers["Server"] == "Solr Microservice {}".format(
        app.config["SOLR_SERVICE_VERSION"]
    )
    assert response.headers["Cache-Control"] == app.config.get(
        "SOLR_CACHE_CONTROL", "public, max-age=600"
    )
    assert response.headers["Set-Cookie"] == "sroute=upstream; Path=/"
    assert "X-Upstream-Secret" not in response.headers
    assert query_logs(app) == []


@pytest.mark.parametrize(
    "body",
    [
        {
            "responseHeader": {"params": {"q": "title:plain"}},
            "response": {"numFound": 0, "start": 0, "docs": []},
        },
        {
            "responseHeader": {"params": {}},
            "response": {"numFound": 0, "start": 0, "docs": []},
            "allocatedBytes": 9,
        },
    ],
)
def test_get_without_complete_log_fields_never_inserts(app, client, monty, body):
    monty.expect("/select", body=body)

    response = client.get("/query", query_string={"q": "title:plain"})

    assert response.status_code == 200
    assert query_logs(app) == []


@pytest.mark.parametrize("allocated_bytes", [1, 9])
def test_get_with_allocated_bytes_logs_positive_usage(
    app, app_logs, client, monty, allocated_bytes
):
    body = {
        "responseHeader": {"params": {"q": "title:plain"}},
        "response": {"numFound": 0, "start": 0, "docs": []},
        "allocatedBytes": allocated_bytes,
    }
    monty.expect("/select", body=body)

    response = client.get("/query", query_string={"q": "title:plain"})

    assert response.status_code == 200
    logs = query_logs(app)
    assert len(logs) == 1
    assert logs[0].query == "title:plain"
    assert logs[0].allocated_bytes == allocated_bytes
    assert any("title:plain" in message and str(allocated_bytes) in message for message in app_logs)


@pytest.mark.parametrize("status", [400, 429, 503])
def test_http_error_responses_are_raw_and_uncached(app, client, monty, status):
    text_body = (
        '{"responseHeader":{"params":{"q":"title:restricted"}},'
        '"response":{"numFound":0,"start":0,"docs":[]},'
        '"allocatedBytes":19,"error":"upstream failure"}'
    )
    monty.expect(
        "/select", status=status, body=text_body, headers={"X-Upstream-Secret": "discard-me"}
    )

    response = client.get("/query", query_string={"q": "title:restricted", "hl": "true"})

    assert response.status_code == status
    assert response.get_data(as_text=True) == text_body
    assert response.headers["Content-Type"].startswith("application/json")
    assert response.headers["Server"] == "Solr Microservice {}".format(
        app.config["SOLR_SERVICE_VERSION"]
    )
    assert "Cache-Control" not in response.headers
    assert "X-Upstream-Secret" not in response.headers
    assert query_logs(app) == []


@pytest.mark.parametrize(
    "bad_body",
    [
        '{"response": "RESTRICTED SNIPPET"',
        {
            "highlighting": {"blocked-1": {"body": ["<em>snippet</em>"]}},
            "response": {},
        },
        {
            "responseHeader": {"params": {"q": "title:restricted"}},
            "response": {"docs": [{"id": "blocked-1", "publisher": "IEEE"}]},
            "highlighting": {
                "blocked-1": {
                    "body": ["RESTRICTED SNIPPET"],
                    "title": [None],
                }
            },
        },
    ],
)
def test_postprocessing_failure_never_returns_blocked_highlight(app, client, monty, bad_body):
    monty.expect("/select", body=bad_body)

    response = client.get("/query", query_string={"q": "title:restricted", "hl": "true"})

    assert response.status_code == 502
    assert response.get_json() == {"error": "Unable to process highlighted response"}
    assert "RESTRICTED SNIPPET" not in response.get_data(as_text=True)
    assert query_logs(app) == []


def test_malformed_highlighted_bigquery_post_fails_closed(app, client, monty):
    body = {
        "responseHeader": {"params": {"q": "title:restricted"}},
        "response": {"docs": [{"id": "blocked-1", "publisher": "IEEE"}]},
        "highlighting": {"blocked-1": {"body": ["RESTRICTED SNIPPET"], "title": [None]}},
    }
    monty.expect("/bigquery", body=body)

    response = client.post(
        "/bigquery",
        data={
            "q": "docs(stream)",
            "stream": (BytesIO(b"bibcode\nA\n"), "docs.csv", "big-query/csv"),
            "hl": "true",
        },
        headers={"Authorization": "Bearer user"},
    )

    assert response.status_code == 502
    assert response.get_json() == {"error": "Unable to process highlighted response"}
    assert "RESTRICTED SNIPPET" not in response.get_data(as_text=True)
    assert query_logs(app) == []


@pytest.mark.parametrize("request_hl", [False, True])
def test_query_log_commit_failure_handling_depends_on_highlight_request(
    app, client, monty, reject_query_log_inserts, request_hl
):
    body = {
        "responseHeader": {"params": {"q": "title:plain"}},
        "response": {"numFound": 0, "start": 0, "docs": []},
        "allocatedBytes": 12,
    }
    monty.expect("/select", body=body)

    query_string = {"q": "title:plain"}
    if request_hl:
        query_string["hl"] = "true"
    response = client.get("/query", query_string=query_string)

    if request_hl:
        assert response.status_code == 502
        assert response.get_json() == {"error": "Unable to process highlighted response"}
    else:
        assert response.status_code == 200
        assert response.get_json() == body
    assert query_logs(app) == []


def test_highlighted_query_log_commit_failure_does_not_return_snippet(
    app, client, monty, reject_query_log_inserts
):
    monty.expect("/select", body=BLOCKED_RESPONSE)

    response = client.get(
        "/query",
        query_string={"q": "title:restricted", "hl": "true"},
    )

    assert response.status_code == 502
    assert "<em>snippet</em>" not in response.get_data(as_text=True)
    assert query_logs(app) == []


def test_bigquery_post_without_highlights_is_passthrough_and_not_logged(app, client, monty):
    raw = (
        '{"responseHeader":{"params":{"q":"docs(1)"}},'
        '"response":{"docs":[{"id":"doc-1"}]},'
        '"allocatedBytes":21}'
    )
    monty.expect("/bigquery", body=raw)

    response = client.post(
        "/bigquery",
        data={
            "q": "docs(1)",
            "1": (BytesIO(b"bibcode\nA\n"), "docs.csv", "big-query/csv"),
        },
    )

    assert response.status_code == 200
    assert response.get_data(as_text=True) == raw
    assert query_logs(app) == []


def test_bigquery_post_highlights_without_request_hl_are_redacted_and_not_logged(
    app, client, monty
):
    body = {
        "responseHeader": {"params": {"q": "title:restricted"}},
        "response": {"docs": [{"id": "blocked-1", "publisher": "IEEE"}]},
        "highlighting": {"blocked-1": {"body": ["<em>snippet</em>"]}},
        "allocatedBytes": 17,
    }
    monty.expect("/bigquery", body=body)

    response = client.post(
        "/bigquery",
        data={
            "q": "docs(csv)",
            "csv": (BytesIO(b"bibcode\nA\n"), "docs.csv", "big-query/csv"),
            "allocatedBytes": "99",
        },
    )

    assert response.status_code == 200
    payload = response.get_json()
    assert "body" not in payload["highlighting"]["blocked-1"]
    assert "<em>snippet</em>" not in response.get_data(as_text=True)
    assert query_logs(app) == []


def test_non_document_get_payload_is_returned_unchanged(app, client, monty):
    raw = '{"responseHeader":{"status":0},"qtree":"(title:plain)"}'
    monty.expect("/select", body=raw)

    response = client.get("/query", query_string={"q": "title:plain"})

    assert response.status_code == 200
    assert response.get_data(as_text=True) == raw
    assert query_logs(app) == []


@pytest.mark.parametrize("raw", ['[1, "upstream"]', 'null', '"upstream"'])
def test_non_object_json_get_payload_is_returned_unchanged(app, client, monty, raw):
    monty.expect("/select", body=raw)

    response = client.get("/query", query_string={"q": "title:plain"})

    assert response.status_code == 200
    assert response.get_data(as_text=True) == raw
    assert query_logs(app) == []


@pytest.mark.parametrize(
    "body",
    [
        '["secret body"]',
        {"response": {"docs": {}}, "highlighting": {}},
        {"response": {"docs": []}, "highlighting": []},
        {"response": {"docs": [{"id": "1"}]}, "highlighting": {"1": {"body": "secret body"}}},
        {
            "responseHeader": {"params": {"q": "title:restricted"}},
            "response": {},
            "highlighting": {"orphan": {"body": ["secret body"]}},
        },
        {
            "responseHeader": {"params": {"q": "title:restricted"}},
            "response": {"docs": ["not a document"]},
            "highlighting": {"orphan": {"body": ["secret body"]}},
        },
        {
            "responseHeader": {"params": {"q": "title:restricted"}},
            "response": {"docs": [{"id": "doc-1", "publisher": "Elsevier"}]},
            "highlighting": {"orphan": {"body": ["secret body"]}},
        },
    ],
)
def test_malformed_highlighted_get_fails_closed(app, client, monty, body):
    monty.expect("/select", body=body)

    response = client.get("/query", query_string={"q": "title:restricted", "hl": "true"})

    assert response.status_code == 502
    assert "secret body" not in response.get_data(as_text=True)


@pytest.mark.parametrize("error", [requests.ConnectionError("offline"), requests.Timeout("slow")])
def test_transport_failures_are_distinct_from_http_responses(
    app, client, monty, monkeypatch, error
):
    def fail_request(*args, **kwargs):
        raise error

    monkeypatch.setattr(views.requests, "post", fail_request)

    with pytest.raises(type(error)):
        client.get("/query", query_string={"q": "title:restricted", "hl": "true"})
    assert query_logs(app) == []
