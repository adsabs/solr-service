import io
import re
from types import SimpleNamespace

import pytest


CORPUS_RESPONSE = {
    "responseHeader": {"params": {"q": "*:*"}},
    "response": {"numFound": 0, "start": 0, "docs": []},
}


def request_search(client, request_kind, headers):
    local = b"bibcode\nembedded-1\nembedded-2\n"
    if request_kind == "ordinary_get":
        return client.get("/query", query_string={"q": "*:*"}, headers=headers)
    if request_kind in ("embedded_get", "bigquery_get"):
        path = "/query" if request_kind == "embedded_get" else "/bigquery"
        return client.get(
            path,
            query_string={"q": "docs(local)", "local": local.decode("ascii")},
            headers=headers,
        )
    return client.post(
        "/bigquery",
        data={
            "q": "docs(csv)",
            "csv": (io.BytesIO(b"bibcode\ndirect-1\n"), "items.csv", "big-query/csv"),
        },
        headers=headers,
        content_type="multipart/form-data",
    )


@pytest.mark.parametrize(
    "request_kind",
    ["ordinary_get", "embedded_get", "bigquery_get", "bigquery_post"],
)
@pytest.mark.parametrize(
    "headers,host",
    [
        ({}, "normal"),
        ({"X-api-uid": "42"}, "normal"),
        ({"X-api-uid": "1"}, "anonymous"),
        ({"Authorization": "Bearer bot"}, "bot"),
        ({"Authorization": "Bearer bot", "X-api-uid": "1"}, "bot"),
        # A forwarded credential takes precedence over direct auth in either direction.
        (
            {"Authorization": "Bearer ordinary", "X-Forwarded-Authorization": "Bearer bot"},
            "bot",
        ),
        (
            {"Authorization": "Bearer bot", "X-Forwarded-Authorization": "Bearer ordinary"},
            "normal",
        ),
        # Seven characters are ignored; eight are used.
        (
            {"Authorization": "Bearer bot", "X-Forwarded-Authorization": "Bearer "},
            "bot",
        ),
        (
            {"Authorization": "Bearer ordinary", "X-Forwarded-Authorization": "Bearer b"},
            "bot",
        ),
    ],
)
def test_search_routes_credentials_and_protects_auth_headers(
    client, monty, request_kind, headers, host
):
    trace = dict(headers)
    trace["X-Amzn-Trace-Id"] = "Root=1-abc"
    url_path = "/select" if request_kind == "ordinary_get" else "/bigquery"
    url = f"http://{host}.test/solr{url_path}"
    trace_location = "form" if request_kind == "ordinary_get" else "params"
    monty.expect(url_path, host=host, body=CORPUS_RESPONSE)

    response = request_search(client, request_kind, trace)

    assert response.status_code == 200
    call = monty.calls[0]
    assert call.url == url
    assert call.method == "POST"
    assert call.headers["Host"] == host + ".test"
    assert call.headers["X-Amzn-Trace-Id"] == "Root=1-abc"
    trace_args = call.form if trace_location == "form" else call.params
    assert trace_args["internal_logging_params"] == ["X-Amzn-Trace-Id=Root=1-abc"]

    assert "Authorization" not in call.headers
    assert "X-Forwarded-Authorization" not in call.headers


def test_direct_bigquery_post_routes_and_forwards_only_selected_cookie(client, monty):
    monty.expect(
        "/bigquery",
        host="bot",
        body=CORPUS_RESPONSE,
        headers={"Set-Cookie": "sroute=route-one; Path=/"},
    )
    client.set_cookie("localhost", "sroute", "incoming")
    client.set_cookie("localhost", "ignored", "secret")
    response = client.post(
        "/bigquery",
        data={
            "q": "*:*",
            "csv": (io.BytesIO(b"bibcode\ndirect-1\n"), "items.csv", "big-query/csv"),
        },
        headers={"Authorization": "Bearer bot"},
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    assert response.headers.get("Set-Cookie", "").startswith("sroute=route-one")
    call = monty.calls[0]
    assert call.url == "http://bot.test/solr/bigquery"
    assert call.headers["Host"] == "bot.test"
    assert call.headers["Cookie"] == "sroute=incoming"
    assert "Authorization" not in call.headers
    assert "X-Forwarded-Authorization" not in call.headers
    assert call.parts == [("csv", "csv", "big-query/csv", b"bibcode\ndirect-1\n")]


@pytest.mark.parametrize(
    "user,headers,expected_user",
    [
        ("session-user", {"Authorization": "Bearer bot"}, "session-user"),
        (RuntimeError("unavailable"), {"Authorization": "Bearer bot", "X-api-uid": "42"}, "42"),
        (AttributeError("no login manager"), {"X-api-uid": "44"}, "44"),
        (None, {"Authorization": "Bearer bot", "X-api-uid": "43"}, "43"),
        (RuntimeError("unavailable"), {}, "anonymous"),
    ],
)
def test_dispatch_logs_selected_endpoint_status_and_user(
    app, app_logs, client, monty, monkeypatch, user, headers, expected_user
):
    if isinstance(user, Exception):

        def get_id():
            raise user
    else:

        def get_id():
            return user

    current_user = None if user is None else SimpleNamespace(get_id=get_id)
    monkeypatch.setattr("solr.views.current_user", current_user, raising=False)
    monty.expect(
        "/select",
        host="bot" if headers.get("Authorization") else "normal",
        status=206,
        body=CORPUS_RESPONSE,
    )

    response = client.get("/query", query_string={"q": "*:*"}, headers=headers)

    endpoint = (
        "http://bot.test/solr/select"
        if headers.get("Authorization")
        else "http://normal.test/solr/select"
    )
    assert response.status_code == 206
    assert any(
        endpoint in message
        and re.search(r"(?<!\w){}(?!\w)".format(re.escape(expected_user)), message)
        for message in app_logs
    )
    assert any(
        endpoint in message and re.search(r"(?<!\d)206(?!\d)", message) for message in app_logs
    )
    supplied_secrets = [
        value
        for name, value in headers.items()
        if name in ("Authorization", "X-Forwarded-Authorization")
    ]
    assert all(secret not in message for secret in supplied_secrets for message in app_logs)


def test_default_trace_id_is_forwarded(client, monty):
    monty.expect("/select", host="normal", body=CORPUS_RESPONSE)

    response = client.get("/query", query_string={"q": "*:*"})

    assert response.status_code == 200
    call = monty.calls[0]
    assert "X-Amzn-Trace-Id" not in call.headers
    assert call.form["internal_logging_params"] == ["X-Amzn-Trace-Id=Root=-"]


def test_routed_cookie_roundtrip_isolation(client, monty):
    monty.expect(
        "/select",
        host="normal",
        body=CORPUS_RESPONSE,
        headers={"Set-Cookie": "sroute=sticky; Path=/"},
    )
    monty.expect("/select", host="normal", body=CORPUS_RESPONSE)

    client.set_cookie("localhost", "sroute", "prior")
    client.set_cookie("localhost", "ignored", "do-not-forward")
    first = client.get("/query", query_string={"q": "*:*"})
    assert first.status_code == 200
    assert first.headers.get("Set-Cookie", "").startswith("sroute=sticky")
    second = client.get("/query", query_string={"q": "*:*"})

    assert second.status_code == 200
    assert monty.calls[0].headers.get("Cookie") == "sroute=prior"
    assert monty.calls[1].headers.get("Cookie") == "sroute=sticky"


def test_cookies_are_isolated_between_clients(client, app, monty):
    monty.expect("/select", host="normal", body=CORPUS_RESPONSE)
    monty.expect("/select", host="normal", body=CORPUS_RESPONSE)
    client.set_cookie("localhost", "sroute", "one")
    client.get("/query", query_string={"q": "*:*"})
    other_client = app.test_client()
    response = other_client.get("/query", query_string={"q": "*:*"})

    assert response.status_code == 200
    assert monty.calls[0].headers.get("Cookie") == "sroute=one"
    assert "Cookie" not in monty.calls[1].headers


def test_empty_routed_cookie_is_not_forwarded(client, monty):
    monty.expect("/select", host="normal", body=CORPUS_RESPONSE)
    client.set_cookie("localhost", "sroute", "")
    response = client.get("/query", query_string={"q": "*:*"})

    assert response.status_code == 200
    assert "Cookie" not in monty.calls[0].headers


@pytest.mark.parametrize(
    "request_kind",
    ["ordinary_get", "embedded_get", "bigquery_get", "bigquery_post"],
)
def test_bot_with_malformed_uid_is_rejected_before_solr_dispatch(client, monty, request_kind):
    headers = {"Authorization": "Bearer bot", "X-api-uid": "not-an-integer"}
    response = request_search(client, request_kind, headers)

    assert response.status_code == 400
    assert not monty.calls


@pytest.mark.parametrize(
    "method,path,data,uid",
    [
        ("get", "/query", None, "not-an-integer"),
        (
            "post",
            "/bigquery",
            {"q": "*:*", "csv": (io.BytesIO(b"bibcode\\nx\\n"), "x.csv", "big-query/csv")},
            "not-an-integer",
        ),
        ("get", "/bigquery", None, "bot"),
    ],
)
def test_malformed_uid_is_rejected_before_solr_dispatch(client, monty, method, path, data, uid):
    response = getattr(client, method)(
        path,
        query_string={"q": "*:*"} if method == "get" else None,
        data=data,
        headers={"X-api-uid": uid},
        content_type="multipart/form-data" if data else None,
    )

    assert response.status_code == 400
    assert not monty.calls
