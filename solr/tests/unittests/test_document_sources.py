import json

import pytest
import requests


def vault_payload(query=None, bigquery=None):
    return {"query": json.dumps({"query": query or "", "bigquery": bigquery or ""})}


def request_with_docs(client, query, headers=None):
    return client.get("/query", query_string={"q": query}, headers=headers or {})


@pytest.mark.parametrize(
    "value,query_value,bigquery_value,expected_csv",
    [
        (
            "vault-query",
            "vault-query=bibcode%0A2020A%26A...1A",
            "bibcode\nfallback-value",
            b"bibcode\n2020A&A...1A",
        ),
        ("vault-fallback", "q=other", "bibcode\nfallback-value", b"bibcode\nfallback-value"),
    ],
)
def test_vault_value_precedence_and_csv_forwarding(
    client, monty, sources, value, query_value, bigquery_value, expected_csv
):
    sources.expect(
        "http://vault.test/query/" + value,
        body=vault_payload(query_value, bigquery_value),
    )
    monty.expect(path="/bigquery")

    response = request_with_docs(
        client,
        "bibcode:foo AND docs({})".format(value),
        headers={"Authorization": "Bearer user-token"},
    )

    assert response.status_code == 200
    assert len(sources.calls) == 1
    assert sources.calls[0].headers["Host"] == "vault.test"
    assert len(monty.calls) == 1
    part = next(part for part in monty.calls[0].parts if part[0] == value)
    assert part[3] == expected_csv


@pytest.mark.parametrize(
    "endpoint,host,identifier,query,body",
    [
        (
            "query",
            "vault.test",
            "vault-metadata",
            "docs({})",
            vault_payload("{}=doc-A,doc-B".format("vault-metadata")),
        ),
        (
            "libraries",
            "biblib.test",
            "library-auth",
            "docs(library/{})",
            {"documents": ["A", "B"], "metadata": {"num_documents": 2}},
        ),
    ],
)
def test_source_requests_forward_auth_and_trace(
    client, monty, sources, endpoint, host, identifier, query, body
):
    sources.expect(
        "http://{}/{}/{}".format(host, endpoint, identifier),
        body=body,
    )
    monty.expect(path="/bigquery")
    headers = {
        "Authorization": "Bearer source-token",
        "X-Forwarded-Authorization": "Bearer forwarded-token",
        "X-Amzn-Trace-Id": "Root=trace-source",
        "X-api-uid": "42",
    }

    response = request_with_docs(client, query.format(identifier), headers=headers)

    assert response.status_code == 200
    source_headers = sources.calls[0].headers
    assert source_headers["Authorization"] == "Bearer source-token"
    assert source_headers["X-Forwarded-Authorization"] == "Bearer forwarded-token"
    assert source_headers["X-Amzn-Trace-Id"] == "Root=trace-source"
    assert source_headers["Host"] == host
    assert monty.calls[0].headers["X-Amzn-Trace-Id"] == "Root=trace-source"
    assert monty.calls[0].params["internal_logging_params"] == ["X-Amzn-Trace-Id=Root=trace-source"]
    assert "Authorization" not in monty.calls[0].headers
    assert "X-Forwarded-Authorization" not in monty.calls[0].headers


@pytest.mark.parametrize("body,error_type", [({"query": "not json"}, ValueError)])
def test_vault_malformed_resolution_propagates_without_solr(
    client, monty, sources, body, error_type
):
    value = "vault-invalid"
    sources.expect("http://vault.test/query/" + value, body=body)

    with pytest.raises(error_type):
        request_with_docs(
            client,
            "docs({})".format(value),
            headers={"Authorization": "Bearer user-token"},
        )

    assert sources.calls
    assert not monty.calls


def test_vault_missing_resolution_is_bad_request_without_solr(client, monty, sources):
    value = "vault-invalid"
    sources.expect("http://vault.test/query/" + value, body=vault_payload())

    response = request_with_docs(
        client,
        "docs({})".format(value),
        headers={"Authorization": "Bearer user-token"},
    )

    assert response.status_code == 400
    assert response.get_json() == {"error": "Malformed request"}
    assert len(sources.calls) == 1
    assert sources.calls[0].headers["Host"] == "vault.test"
    assert not monty.calls


@pytest.mark.parametrize(
    "source,identifier,url,host",
    [
        ("vault", "vault-http-error", "http://vault.test/query/", "vault.test"),
        ("library", "library-http-error", "http://biblib.test/libraries/", "biblib.test"),
    ],
)
@pytest.mark.parametrize("status", [400, 403, 404])
def test_source_http_errors_propagate_without_solr(
    client, monty, sources, source, identifier, url, host, status
):
    sources.expect(url + identifier, status=status)

    with pytest.raises(requests.HTTPError, match=str(status)):
        if source == "vault":
            query = "docs({})".format(identifier)
        else:
            query = "docs(library/{})".format(identifier)
        request_with_docs(
            client,
            query,
            headers={"Authorization": "Bearer user-token"},
        )

    assert len(sources.calls) == 1
    assert sources.calls[0].headers["Host"] == host
    assert not monty.calls


@pytest.mark.parametrize(
    "error_type,message",
    [(requests.ConnectionError, "connection failed"), (requests.Timeout, "request timed out")],
)
def test_source_transport_errors_propagate_without_solr(
    app, client, monty, monkeypatch, error_type, message
):
    url = "http://vault.test/query/vault-transport-error"
    adapter = app.client.get_adapter(url)

    def fail_send(request, **kwargs):
        raise error_type(message)

    monkeypatch.setattr(adapter, "send", fail_send)

    with pytest.raises(error_type, match=message):
        request_with_docs(
            client,
            "docs(vault-transport-error)",
            headers={"Authorization": "Bearer user-token"},
        )

    assert not monty.calls


def test_missing_authorization_is_bad_request_without_remote_dispatch(client, monty, sources):
    response = request_with_docs(client, "docs(vault-no-auth)")

    assert response.status_code == 400
    assert response.get_json() == {"error": "Malformed request"}
    assert not sources.calls
    assert not monty.calls


@pytest.mark.parametrize(
    "page_size,pages,expected_offsets,expected_csv",
    [
        (1, [(["A"], {"num_documents": 1})], [0], b"bibcode\nA"),
        (1, [(["A"], {}), ([], {})], [0, 1], b"bibcode\nA"),
        (
            1,
            [(["A"], {"num_documents": 2}), (["B"], {"num_documents": 2})],
            [0, 1],
            b"bibcode\nA\nB",
        ),
        (1, [([], {"num_documents": 8})], [0], b"bibcode\n"),
        (1, [(["A"], {"num_documents": 8}), (["A"], {"num_documents": 8})], [0, 1], b"bibcode\nA"),
        (
            2,
            [
                (["A", "B"], {"num_documents": 5}),
                (["B", "C"], {"num_documents": 5}),
                (["D", "E"], {"num_documents": 5}),
            ],
            [0, 2, 4],
            b"bibcode\nA\nB\nC\nD\nE",
        ),
        (2, [(["A", "B"], {}), (["C"], {})], [0, 2], b"bibcode\nA\nB\nC"),
        (2, [(["A", "B"], {"num_documents": 2})], [0], b"bibcode\nA\nB"),
        (2, [(["A"], {"num_documents": 8})], [0], b"bibcode\nA"),
        (2, [([], {"num_documents": 8})], [0], b"bibcode\n"),
        (
            2,
            [(["A", "B"], {"num_documents": 8}), (["A", "B"], {"num_documents": 8})],
            [0, 2],
            b"bibcode\nA\nB",
        ),
    ],
)
def test_biblib_pages_deduplicate_and_stop_on_each_terminal_condition(
    app, client, monty, sources, page_size, pages, expected_offsets, expected_csv
):
    app.config["BIBLIB_MAX_ROWS"] = page_size
    library_id = "library-42"
    for documents, metadata in pages:
        sources.expect(
            "http://biblib.test/libraries/" + library_id,
            body={"documents": documents, "metadata": metadata},
        )
    monty.expect(path="/bigquery")

    response = request_with_docs(
        client,
        "docs(library/{})".format(library_id),
        headers={"Authorization": "Bearer user-token"},
    )

    assert response.status_code == 200
    assert len(sources.calls) == len(pages)
    assert [call.params["start"] for call in sources.calls] == [
        [str(offset)] for offset in expected_offsets
    ]
    assert all(call.params["rows"] == [str(page_size)] for call in sources.calls)
    assert all(call.headers["Host"] == "biblib.test" for call in sources.calls)
    part = next(part for part in monty.calls[0].parts if part[0] == "library/" + library_id)
    rows = part[3].decode().splitlines()
    expected_rows = expected_csv.decode().splitlines()
    assert rows[0] == "bibcode"
    assert sorted(rows[1:]) == sorted(expected_rows[1:])


def test_vault_bigquery_only_resolution_is_forwarded(client, monty, sources):
    value = "vault-bigquery-only"
    bigquery = "bibcode\nbigquery-only\n"
    sources.expect(
        "http://vault.test/query/" + value,
        body={"query": json.dumps({"bigquery": bigquery})},
    )
    monty.expect(path="/bigquery")

    response = request_with_docs(
        client,
        "docs({})".format(value),
        headers={"Authorization": "Bearer user-token"},
    )

    assert response.status_code == 200
    assert sources.calls[0].url == "http://vault.test/query/" + value
    assert sources.calls[0].headers["Host"] == "vault.test"
    assert sources.calls[0].headers["Authorization"] == "Bearer user-token"
    part = next(part for part in monty.calls[0].parts if part[0] == value)
    assert part[3] == bigquery.encode("utf-8")


def test_library_reference_without_id_is_bad_request_without_lookup(client, monty, sources):
    response = request_with_docs(
        client,
        "docs(library/)",
        headers={"Authorization": "Bearer user-token"},
    )

    assert response.status_code == 400
    assert response.get_json() == {"error": "Malformed request"}
    assert sources.calls == []
    assert monty.calls == []


def test_library_id_with_slash_is_forwarded_as_single_id(client, monty, sources):
    library_id = "collection/item"
    sources.expect(
        "http://biblib.test/libraries/" + library_id,
        body={"documents": ["slash-id"], "metadata": {"num_documents": 1}},
    )
    monty.expect(path="/bigquery")

    response = request_with_docs(
        client,
        "docs(library/{})".format(library_id),
        headers={"Authorization": "Bearer user-token"},
    )

    assert response.status_code == 200
    assert len(sources.calls) == 1
    assert sources.calls[0].url == "http://biblib.test/libraries/" + library_id
    assert sources.calls[0].headers["Authorization"] == "Bearer user-token"
    assert sources.calls[0].params == {"start": ["0"], "rows": ["2000"]}
    assert sources.calls[0].headers["Host"] == "biblib.test"
    assert monty.calls[0].parts[0][3] == b"bibcode\nslash-id"


def test_biblib_default_page_size_is_forwarded(app, client, monty, sources):
    sources.expect(
        "http://biblib.test/libraries/library-page-size",
        body={"documents": ["A"], "metadata": {"num_documents": 3}},
    )
    monty.expect(path="/bigquery")
    response = request_with_docs(
        client,
        "docs(library/library-page-size)",
        headers={"Authorization": "Bearer user-token"},
    )

    assert response.status_code == 200
    assert len(sources.calls) == 1
    assert sources.calls[0].params == {"start": ["0"], "rows": ["2000"]}
    assert sources.calls[0].headers["Host"] == "biblib.test"
    assert monty.calls[0].parts[0][3] == b"bibcode\nA"


def test_biblib_single_row_pages_continue_until_metadata_total(app, client, monty, sources):
    app.config["BIBLIB_MAX_ROWS"] = 1
    library_id = "library-single-row-pages"
    for documents in (["A"], ["B"], ["C"]):
        sources.expect(
            "http://biblib.test/libraries/" + library_id,
            body={"documents": documents, "metadata": {"num_documents": 3}},
        )
    monty.expect(path="/bigquery")

    response = request_with_docs(
        client,
        "docs(library/{})".format(library_id),
        headers={"Authorization": "Bearer user-token"},
    )

    assert response.status_code == 200
    assert [call.params for call in sources.calls] == [
        {"start": [str(start)], "rows": ["1"]} for start in range(3)
    ]
    assert all(call.headers["Host"] == "biblib.test" for call in sources.calls)
    header, *rows = monty.calls[0].parts[0][3].splitlines()
    assert header == b"bibcode" and sorted(rows) == [b"A", b"B", b"C"]
