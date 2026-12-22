import pytest


@pytest.mark.parametrize(
    "params, expected_rows",
    [
        ({}, 10),
        ({"rows": "not-a-number"}, 10),
        ({"rows": "0"}, 0),
        ({"rows": ["2", "5"]}, 2),
        ({"rows": "1999"}, 1999),
        ({"rows": "2000"}, 2000),
        ({"rows": "2001"}, 2000),
    ],
)
def test_rows_defaults_first_value_and_cap(client, monty, params, expected_rows):
    monty.expect("/select")

    response = client.get("/query", query_string=params)

    assert response.status_code == 200
    assert monty.calls[0].form["rows"] == [str(expected_rows)]


@pytest.mark.parametrize(
    "rows, expected_rows",
    [
        (None, "7"),
        ("invalid", "7"),
        ("12", "11"),
    ],
)
def test_rows_use_deployment_default_and_cap(app, client, monty, rows, expected_rows):
    app.config["SOLR_SERVICE_DEFAULT_ROWS"] = 7
    app.config["SOLR_SERVICE_MAX_ROWS"] = 11
    monty.expect("/select")

    params = {} if rows is None else {"rows": rows}
    response = client.get("/query", query_string=params)

    assert response.status_code == 200
    assert monty.calls[0].form["rows"] == [expected_rows]


@pytest.mark.parametrize(
    "params, expected_start, expected_ids",
    [
        ({}, 0, ["1", "2", "3", "4", "5"]),
        ({"start": "invalid"}, 0, ["1", "2", "3", "4", "5"]),
        ({"start": ["2", "0"]}, 2, ["3", "4", "5"]),
        ({"start": "0"}, 0, ["1", "2", "3", "4", "5"]),
        ({"start": "2", "rows": "2"}, 2, ["3", "4"]),
    ],
)
def test_start_first_value_normalization_and_returned_page(
    client, monty, params, expected_start, expected_ids
):
    monty.expect("/select")

    response = client.get("/query", query_string=params)

    assert response.status_code == 200
    assert monty.calls[0].form["start"] == [str(expected_start)]
    assert [doc["id"] for doc in response.json["response"]["docs"]] == expected_ids
    assert response.json["response"]["numFound"] == 5


@pytest.mark.parametrize(
    "rows,nested_rows,expected_rows,expected_nested_rows",
    [
        ("3", ["2001", "1"], "3", "2000"),
        ("3", "1999", "3", "1999"),
        ("3", "2000", "3", "2000"),
        ("3", "invalid", "3", "10"),
        ("0", "0", "0", "0"),
    ],
)
def test_nested_rows_are_bounded_and_use_first_value(
    client, monty, rows, nested_rows, expected_rows, expected_nested_rows
):
    monty.expect("/select")

    response = client.get("/query", query_string={"cites.rows": nested_rows, "rows": rows})

    assert response.status_code == 200
    assert monty.calls[0].form["cites.rows"] == [expected_nested_rows]
    assert monty.calls[0].form["rows"] == [expected_rows]


@pytest.mark.parametrize("key", ["start", "rows", "cites.start", "cites.rows"])
def test_negative_pagination_is_rejected_before_dispatch(client, monty, key):
    response = client.get("/query", query_string={"q": "*:*", key: "-1"})

    assert response.status_code == 400
    assert response.get_json()["error"]
    assert not monty.calls


@pytest.mark.parametrize("key", ["start", "rows"])
def test_negative_bigquery_pagination_skips_source_lookup(client, monty, sources, key):
    response = client.post(
        "/bigquery",
        json={"q": "docs(saved)", key: -1},
        headers={"Authorization": "Bearer reader"},
    )

    assert response.status_code == 400
    assert not sources.calls
    assert not monty.calls


def test_row_cap_cannot_be_bypassed_by_rate_limit_header(app, client, monty):
    app.config["SOLR_SERVICE_MAX_ROWS"] = 2
    monty.expect("/select")

    response = client.get(
        "/query",
        query_string={"q": "*:*", "rows": "10", "start": "2"},
        headers={"X-Adsws-Ratelimit-Level": "10"},
    )

    assert response.status_code == 200
    assert monty.calls[0].form["rows"] == ["2"]
    assert [doc["id"] for doc in response.json["response"]["docs"]] == ["3", "4"]


def test_forced_json_and_time_allowed_policy(client, monty):
    monty.expect("/select")
    client.get("/query", query_string={"wt": "xml"})

    params = monty.calls[0].form
    assert params["wt"] == ["json"]
    # No shipped time limit is configured (the config.py setting is commented out).
    assert "timeAllowed" not in params


def test_configured_time_allowed_is_added_but_cursor_mark_disables_it(app, client, monty):
    app.config["SOLR_SERVICE_TIME_ALLOWED_MS"] = 4321
    monty.expect("/select")
    monty.expect("/select")

    client.get("/query")
    client.get("/query", query_string={"cursorMark": "*"})

    assert monty.calls[0].form["timeAllowed"] == ["4321"]
    assert "timeAllowed" not in monty.calls[1].form


def test_configured_time_allowed_overrides_explicit_limit(app, client, monty):
    app.config["SOLR_SERVICE_TIME_ALLOWED_MS"] = 4321
    monty.expect("/select")

    client.get("/query", query_string={"timeAllowed": "17"})

    assert monty.calls[0].form["timeAllowed"] == ["4321"]


def test_cursor_mark_preserves_explicit_time_allowed(app, client, monty):
    app.config["SOLR_SERVICE_TIME_ALLOWED_MS"] = 4321
    monty.expect("/select")

    client.get(
        "/query",
        query_string={"cursorMark": "*", "timeAllowed": "17"},
    )

    assert monty.calls[0].form["timeAllowed"] == ["17"]


def test_injected_parameters_preserve_explicit_values(app, client, monty):
    app.config["SOLR_INJECT_QUERY_PARAMS"] = {
        "injected": "default",
        "kept": "default",
        "boost": "injected boost",
    }
    monty.expect("/select")

    client.get("/query", query_string={"kept": "client"})

    params = monty.calls[0].form
    assert params["injected"] == ["default"]
    assert params["kept"] == ["client"]
    assert params["boost"] == ["injected boost"]


def test_all_configured_boost_types_and_default_def_type(client, monty):
    expected = (
        "astronomy_final_boost physics_final_boost earth_science_final_boost "
        "planetary_science_final_boost heliophysics_final_boost general_final_boost"
    )
    monty.expect("/select")

    client.get(
        "/query",
        query_string={
            "boostType": [
                "astrophysics",
                "physics",
                "earthscience",
                "planetary",
                "heliophysics",
                "general",
            ]
        },
    )

    params = monty.calls[0].form
    assert params["boost"] == [expected]
    assert params["defType"] == ["aqp"]


@pytest.mark.parametrize(
    "params, expected_boost, expected_def_type",
    [
        ({"boostType": "general"}, "general_final_boost", "aqp"),
        ({"boostType": ["unknown", "physics"]}, "physics_final_boost", "aqp"),
        ({"boostType": "unknown"}, "", "aqp"),
        ({"boostType": "general", "defType": "lucene"}, "general_final_boost", "lucene"),
        ({"defType": "lucene"}, None, "lucene"),
    ],
)
def test_boost_selection_and_explicit_def_type(
    client, monty, params, expected_boost, expected_def_type
):
    monty.expect("/select")

    client.get("/query", query_string=params)

    sent = monty.calls[0].form
    assert sent["defType"] == [expected_def_type]
    if expected_boost is not None:
        assert sent["boost"] == [expected_boost]
    else:
        assert "boost" not in sent


@pytest.mark.parametrize(
    "boost_type, expected_boost",
    [
        ("physics", "physics_final_boost"),
        (5, ""),
    ],
)
def test_json_bigquery_boost_selection(client, monty, boost_type, expected_boost):
    monty.expect("/bigquery")
    response = client.post(
        "/bigquery",
        json={"q": "docs(csv)", "csv": "bibcode\nA", "boostType": boost_type},
    )

    assert response.status_code == 200
    assert monty.calls[0].params["boost"] == [expected_boost]


def test_json_bigquery_field_and_filter_normalization(client, monty):
    monty.expect("/bigquery")
    response = client.post(
        "/bigquery",
        json={
            "q": "docs(csv)",
            "csv": "bibcode\nA",
            "hl.fl": "title,not_allowed",
            "facet.pivot": "year,not_allowed",
            "fq": 42,
        },
    )

    assert response.status_code == 200
    params = monty.calls[0].params
    assert params["hl.fl"] == ["title"]
    assert params["facet.pivot"] == ["year"]
    assert params["fq"] == ["42"]


def test_global_and_field_highlight_bounds(client, monty):
    monty.expect("/select")
    client.get(
        "/query",
        query_string={
            "q": "*:*",
            "hl": "true",
            "hl.snippets": "-9",
            "hl.title.snippets": "99",
            "hl.fragsize": "0",
            "hl.title.fragsize": "9999",
        },
    )

    sent = monty.calls[0].form
    assert sent["hl.snippets"] == ["0"]
    assert sent["hl.title.snippets"] == ["4"]
    assert sent["hl.fragsize"] == ["1"]
    assert sent["hl.title.fragsize"] == ["800"]
    assert sent["hl.maxHighlightCharacters"] == ["800"]


def test_highlight_bounds_use_first_values_and_explicit_character_limit(client, monty):
    monty.expect("/select")
    client.get(
        "/query",
        query_string={
            "q": "*:*",
            "hl": "true",
            "hl.snippets": ["3", "99"],
            "hl.fragsize": ["201", "1"],
            "hl.maxHighlightCharacters": "1234",
        },
    )

    sent = monty.calls[0].form
    assert sent["hl.snippets"] == ["3"]
    assert sent["hl.fragsize"] == ["201"]
    assert sent["hl.maxHighlightCharacters"] == ["1234"]


def test_highlight_fetch_limit_is_four_times_output_window(client, monty):
    monty.expect("/select")
    client.get("/query", query_string={"q": "*:*", "hl": "true", "hl.fragsize": "125"})

    sent = monty.calls[0].form
    assert sent["hl.fragsize"] == ["125"]
    assert sent["hl.maxHighlightCharacters"] == ["800"]


def test_highlight_bounds_use_deployment_defaults(app, client, monty):
    app.config["SOLR_SERVICE_MAX_SNIPPETS"] = 2
    app.config["SOLR_SERVICE_MAX_FRAGSIZE"] = 31
    monty.expect("/select")

    response = client.get(
        "/query",
        query_string={"hl": "true", "hl.snippets": "9", "hl.fragsize": "125"},
    )

    assert response.status_code == 200
    sent = monty.calls[0].form
    assert sent["hl.snippets"] == ["2"]
    assert sent["hl.fragsize"] == ["124"]
    assert sent["hl.maxHighlightCharacters"] == ["124"]
