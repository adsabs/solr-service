import json
from collections import Counter
from io import BytesIO

import pytest
from werkzeug.datastructures import MultiDict


AUTH = {"Authorization": "Bearer user-token"}


def test_raw_csv_adds_bitset_only_when_needed(client, monty):
    csv = b"bibcode\nraw-1\nraw-2\n"
    monty.expect(
        "/bigquery",
        body={"ids": ["raw-1", "raw-2"]},
    )

    response = client.post(
        "/bigquery?q=*:*&fl=bibcode",
        data=csv,
        headers=AUTH,
    )

    assert response.status_code == 200
    call = monty.calls[0]
    assert call.method == "POST"
    assert call.params["fq"] == ["{!bitset}"]
    assert call.params["q"] == ["*:*"]
    assert Counter(call.parts) == Counter(
        {
            ("old-bad-behaviour", "old-bad-behaviour", "big-query/csv", csv): 1,
        }
    )


def test_raw_csv_preserves_existing_and_repeated_bitset_filters(client, monty):
    csv = b"bibcode\nraw-3\n"
    monty.expect("/bigquery", body={"ids": ["raw-3"]})
    response = client.post(
        "/bigquery?q=*:*&fq=source:archive",
        data=csv,
        headers=AUTH,
    )
    assert response.status_code == 200
    assert monty.calls[0].params["fq"] == ["source:archive", "{!bitset}"]

    repeated_csv = b"bibcode\nraw-4\n"
    monty.expect("/bigquery", body={"ids": ["raw-4"]})
    response = client.post(
        "/bigquery?q=*:*&fq=%7B%21bitset%7D&fq=year:2020&fq=%7B%21bitset%7D",
        data=repeated_csv,
        headers=AUTH,
    )
    assert response.status_code == 200
    assert monty.calls[1].params["fq"] == ["{!bitset}", "year:2020", "{!bitset}"]

    compressed_csv = b"bibcode\nraw-5\n"
    monty.expect("/bigquery", body={"ids": ["raw-5"]})
    response = client.post(
        "/bigquery?q=*:*&fq=%7B%21bitset+compression+%3D+true%7D",
        data=compressed_csv,
        headers=AUTH,
    )
    assert response.status_code == 200
    assert monty.calls[2].params["fq"] == ["{!bitset compression = true}"]


def test_multipart_uploads_do_not_add_automatic_bitset(client, monty):
    first = b"bibcode\nupload-1\n"
    second = b"bibcode\nupload-2\n"
    monty.expect("/bigquery", body={"ids": ["upload-1", "upload-2"]})
    response = client.post(
        "/bigquery",
        headers=AUTH,
        data=MultiDict(
            [
                ("q", "*:*"),
                ("file-a", (BytesIO(first), "first.csv", "big-query/csv")),
                ("file-b", (BytesIO(second), "second.csv", "text/csv")),
            ]
        ),
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    call = monty.calls[0]
    assert "fq" not in call.params
    assert Counter(call.parts) == Counter(
        {
            ("file-a", "file-a", "big-query/csv", first): 1,
            ("file-b", "file-b", "text/csv", second): 1,
        }
    )


def test_inline_streams_and_multiple_docs_references_are_forwarded(client, monty):
    alpha = b"bibcode\ninline-alpha\n"
    beta = b"bibcode\ninline-beta\n"
    monty.expect("/bigquery", body={"ids": ["inline-alpha", "inline-beta"]})
    response = client.post(
        "/bigquery",
        headers=AUTH,
        data=MultiDict(
            [
                ("q", "docs(alpha) AND docs(beta)"),
                ("fq", "docs(beta)"),
                ("alpha", alpha.decode("ascii")),
                ("beta", beta.decode("ascii")),
            ]
        ),
    )

    assert response.status_code == 200
    call = monty.calls[0]
    assert "alpha" not in call.params and "beta" not in call.params
    assert call.params["q"] == ["docs(alpha) AND docs(beta)"]
    assert call.params["fq"] == ["docs(beta)"]
    assert Counter(call.parts) == Counter(
        {
            ("alpha", "alpha", "big-query/csv", alpha): 1,
            ("beta", "beta", "big-query/csv", beta): 1,
        }
    )


def test_repeated_upload_name_and_unreferenced_uploads_are_preserved(client, monty):
    one = b"bibcode\nrepeat-1\n"
    two = b"bibcode\nrepeat-2\n"
    unrelated = b"not a bibcode stream\n"
    monty.expect("/bigquery", body={"ids": ["repeat-1", "repeat-2"]})
    response = client.post(
        "/bigquery",
        headers=AUTH,
        data=MultiDict(
            [
                ("q", "docs(repeated)"),
                ("repeated", (BytesIO(one), "one.csv", "big-query/csv")),
                ("repeated", (BytesIO(two), "two.csv", "big-query/csv")),
                ("other", (BytesIO(unrelated), "other.bin", "application/octet-stream")),
            ]
        ),
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    assert Counter(monty.calls[0].parts) == Counter(
        {
            ("repeated", "repeated", "big-query/csv", one): 1,
            ("repeated", "repeated", "big-query/csv", two): 1,
            ("other", "other", "application/octet-stream", unrelated): 1,
        }
    )


def test_query_string_stream_overrides_form_payload(client, monty):
    monty.expect("/bigquery", body={"ids": ["query-value"]})
    response = client.post(
        "/bigquery?stream=query-value",
        data={"q": "docs(stream)", "stream": "form-value"},
        headers=AUTH,
    )

    assert response.status_code == 200
    call = monty.calls[0]
    assert "stream" not in call.params
    assert Counter(call.parts) == Counter(
        {
            ("stream", "stream", "big-query/csv", b"query-value"): 1,
        }
    )


def test_json_payload_overrides_query_parameters_and_stream(client, monty):
    stream = "bibcode\njson-precedence\n"
    monty.expect("/bigquery", body={"ids": ["json-precedence"]})
    response = client.post(
        "/bigquery?q=docs(stream)&fq=query:filter&stream=query-stream",
        json={"q": "docs(stream)", "fq": ["json:filter", "year:2024"], "stream": stream},
        headers=AUTH,
    )

    assert response.status_code == 200
    call = monty.calls[0]
    assert call.params["fq"] == ["json:filter", "year:2024"]
    assert "stream" not in call.params
    assert Counter(call.parts) == Counter(
        {
            ("stream", "stream", "big-query/csv", stream.encode("utf-8")): 1,
        }
    )


@pytest.mark.parametrize(
    "key",
    [
        "q",
        "fq",
        "fl",
        "sub.rows",
        "start",
        "wt",
        "timeAllowed",
        "cursorMark",
        "hl",
        "hl.snippets",
        "hl.fragsize",
        "hl.maxHighlightCharacters",
        "internal_logging_params",
        "facet.field",
    ],
)
def test_stream_cannot_consume_query_controls(client, monty, sources, key):
    params = {key: "1", "q": f"docs({key})"}
    response = client.post("/bigquery", data=params, headers=AUTH)

    assert response.status_code == 400
    assert not sources.calls
    assert not monty.calls


@pytest.mark.parametrize(
    "payload,as_json",
    [
        ({}, False),
        ({"q": "docs("}, False),
        ({"q": "docs()"}, False),
        ({"q": "docs( )"}, False),
        ({"q": "docs(stream)", "stream": ""}, False),
        ({"stream": "", "q": "docs(stream)"}, False),
        ({"q": "docs(stream)", "stream": []}, True),
        ({"q": "docs(stream)", "stream": None}, True),
    ],
)
def test_malformed_docs_inputs_are_bad_request_without_lookup(
    client, monty, sources, payload, as_json
):
    request_data = {"json": payload} if as_json else {"data": payload}
    response = client.post("/bigquery", headers=AUTH, **request_data)

    assert response.status_code == 400
    assert response.get_json() == {"error": "Malformed request"}
    assert monty.calls == []
    assert sources.calls == []


def test_remote_docs_reference_without_authorization_is_bad_request(client, monty, sources):
    response = client.post("/bigquery", data={"q": "docs(remote-id)"})

    assert response.status_code == 400
    assert response.get_json() == {"error": "Malformed request"}
    assert monty.calls == []
    assert sources.calls == []


@pytest.mark.parametrize(
    "query,expected_parts",
    [
        ("docs(first)docs(second)", ("first", "second")),
        ("docs(first) AND docs(second)", ("first", "second")),
        ("docs(first) AND docs(remote-id) AND docs(first)", ("first", "remote-id")),
        ("docs(remote-id) AND docs(first) AND docs(remote-id)", ("first", "remote-id")),
    ],
)
def test_adjacent_separated_and_repeated_docs_references_keep_inline_streams(
    client, monty, sources, query, expected_parts
):
    first = b"bibcode\ninline-first\n"
    second = b"bibcode\ninline-second\n"
    remote = b"bibcode\nremote-id\n"
    if "remote-id" in query:
        sources.expect(
            "http://vault.test/query/remote-id",
            body={"query": json.dumps({"bigquery": remote.decode("ascii")})},
        )
    monty.expect("/bigquery", body={"ids": ["inline-first", "inline-second", "remote-id"]})

    payload = [("q", query)]
    if "first" in expected_parts:
        payload.append(("first", first.decode("ascii")))
    if "second" in expected_parts:
        payload.append(("second", second.decode("ascii")))
    response = client.post(
        "/bigquery",
        headers=AUTH,
        data=MultiDict(payload),
    )

    assert response.status_code == 200
    if "remote-id" in expected_parts:
        assert len(sources.calls) == 1
        assert sources.calls[0].url == "http://vault.test/query/remote-id"
        assert sources.calls[0].headers["Authorization"] == AUTH["Authorization"]
    else:
        assert sources.calls == []
    call = monty.calls[0]
    assert call.params["q"] == [query]
    streams = {
        "first": ("first", "first", "big-query/csv", first),
        "second": ("second", "second", "big-query/csv", second),
        "remote-id": ("remote-id", "remote-id", "big-query/csv", remote),
    }
    assert Counter(call.parts) == Counter(streams[name] for name in expected_parts)


@pytest.mark.parametrize("key", ["sub.q", "sub.fq"])
def test_only_query_parameters_resolve_streams(client, monty, sources, key):
    monty.expect("/bigquery")
    response = client.post(
        "/bigquery",
        data={key: "docs(local)", "local": "bibcode\nA", "label": "docs(unrelated)"},
        headers=AUTH,
    )

    assert response.status_code == 200
    assert monty.calls[0].parts == [("local", "local", "big-query/csv", b"bibcode\nA")]
    assert not sources.calls


def test_post_resolves_vault_fq_and_preserves_unrelated_upload(client, monty, sources):
    vault_csv = "bibcode\nvault-doc\n"
    upload = b"bibcode\nunrelated-upload\n"
    sources.expect(
        "http://vault.test/query/vault-doc",
        body={"query": json.dumps({"query": "", "bigquery": vault_csv})},
    )
    monty.expect("/bigquery", body={"ids": ["vault-doc", "unrelated-upload"]})

    response = client.post(
        "/bigquery",
        headers=AUTH,
        data=MultiDict(
            [
                ("q", "*:*"),
                ("fq", "docs(vault-doc)"),
                ("unrelated", (BytesIO(upload), "unrelated.csv", "big-query/csv")),
            ]
        ),
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    assert len(sources.calls) == 1
    call = monty.calls[0]
    assert call.params["q"] == ["*:*"]
    assert call.params["fq"] == ["docs(vault-doc)"]
    assert Counter(call.parts) == Counter(
        {
            ("vault-doc", "vault-doc", "big-query/csv", vault_csv.encode("utf-8")): 1,
            ("unrelated", "unrelated", "big-query/csv", upload): 1,
        }
    )


def test_post_resolves_biblib_reference_in_q(client, monty, sources):
    sources.expect(
        "http://biblib.test/libraries/library-42",
        body={"documents": ["A"], "metadata": {"num_documents": 1}},
    )
    monty.expect("/bigquery", body={"ids": ["A"]})

    response = client.post(
        "/bigquery",
        headers=AUTH,
        data={"q": "docs(library/library-42)"},
    )

    assert response.status_code == 200
    assert len(sources.calls) == 1
    call = monty.calls[0]
    assert call.params["q"] == ["docs(library/library-42)"]
    assert Counter(call.parts) == Counter(
        {
            ("library/library-42", "library/library-42", "big-query/csv", b"bibcode\nA"): 1,
        }
    )


def test_repeated_form_filters_and_upload_parts_are_preserved(client, monty):
    stream = b"bibcode\nuploaded\n"
    monty.expect("/bigquery", body={"ids": ["uploaded"]})
    response = client.post(
        "/bigquery",
        headers=AUTH,
        data=MultiDict(
            [
                ("q", "docs(stream)"),
                ("fq", "year:2020"),
                ("fq", "source:archive"),
                ("stream", (BytesIO(stream), "stream.csv", "big-query/csv")),
            ]
        ),
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    call = monty.calls[0]
    assert call.params["fq"] == ["year:2020", "source:archive"]
    assert "stream" not in call.params
    assert Counter(call.parts) == Counter(
        {
            ("stream", "stream", "big-query/csv", stream): 1,
        }
    )
