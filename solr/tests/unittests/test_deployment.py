import importlib
import json

import pytest

import config as deployment_config
from solr.app import create_app
from solr.views import SolrInterface


def _restore_loaded_config(monkeypatch, request):
    request.addfinalizer(lambda: (monkeypatch.undo(), importlib.reload(deployment_config)))


@pytest.mark.parametrize(
    "environment, expected",
    [
        (
            {},
            {
                "SOLR_SERVICE_URL": "http://localhost:8983/solr",
                "BOT_SOLR_SERVICE_URL": "http://localhost:8983/solr",
                "ANONYMOUS_SOLR_SERVICE_URL": "http://localhost:8983/solr",
            },
        ),
        (
            {
                "SOLR_SERVICE_URL": "http://normal.example:8984/solr",
                "BOT_SOLR_SERVICE_URL": "http://bot.example:8985/solr",
            },
            {
                "SOLR_SERVICE_URL": "http://normal.example:8984/solr",
                "BOT_SOLR_SERVICE_URL": "http://bot.example:8985/solr",
                "ANONYMOUS_SOLR_SERVICE_URL": "http://bot.example:8985/solr",
            },
        ),
        (
            {
                "SOLR_SERVICE_URL": "http://normal.example:8984/solr",
                "BOT_SOLR_SERVICE_URL": "http://bot.example:8985/solr",
                "ANONYMOUS_SOLR_SERVICE_URL": "http://anonymous.example:8986/solr",
            },
            {
                "SOLR_SERVICE_URL": "http://normal.example:8984/solr",
                "BOT_SOLR_SERVICE_URL": "http://bot.example:8985/solr",
                "ANONYMOUS_SOLR_SERVICE_URL": "http://anonymous.example:8986/solr",
            },
        ),
    ],
)
def test_deployment_handler_urls(environment, expected, monkeypatch, request):
    _restore_loaded_config(monkeypatch, request)
    for name in ("SOLR_SERVICE_URL", "BOT_SOLR_SERVICE_URL", "ANONYMOUS_SOLR_SERVICE_URL"):
        monkeypatch.delenv(name, raising=False)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)

    config = importlib.reload(deployment_config)
    assert config.SOLR_SERVICE_TVRH_HANDLER == expected["SOLR_SERVICE_URL"] + "/tvrh"
    assert config.SOLR_SERVICE_SEARCH_HANDLER == expected["SOLR_SERVICE_URL"] + "/select"
    assert config.SOLR_SERVICE_QTREE_HANDLER == expected["SOLR_SERVICE_URL"] + "/qtree"
    assert config.SOLR_SERVICE_BIGQUERY_HANDLER == expected["SOLR_SERVICE_URL"] + "/bigquery"
    assert config.BOT_SOLR_SERVICE_SEARCH_HANDLER == expected["BOT_SOLR_SERVICE_URL"] + "/select"
    assert (
        config.BOT_SOLR_SERVICE_BIGQUERY_HANDLER == expected["BOT_SOLR_SERVICE_URL"] + "/bigquery"
    )
    assert (
        config.ANONYMOUS_SOLR_SERVICE_SEARCH_HANDLER
        == expected["ANONYMOUS_SOLR_SERVICE_URL"] + "/select"
    )
    assert (
        config.ANONYMOUS_SOLR_SERVICE_BIGQUERY_HANDLER
        == expected["ANONYMOUS_SOLR_SERVICE_URL"] + "/bigquery"
    )


def test_deployment_url_fallbacks(monkeypatch, request):
    _restore_loaded_config(monkeypatch, request)
    monkeypatch.setenv("SOLR_SERVICE_URL", "http://normal.example:8984/solr")
    monkeypatch.delenv("BOT_SOLR_SERVICE_URL", raising=False)
    monkeypatch.delenv("ANONYMOUS_SOLR_SERVICE_URL", raising=False)
    config = importlib.reload(deployment_config)

    assert config.BOT_SOLR_SERVICE_URL == config.SOLR_SERVICE_URL
    assert config.ANONYMOUS_SOLR_SERVICE_URL == config.BOT_SOLR_SERVICE_URL
    assert config.BOT_SOLR_SERVICE_SEARCH_HANDLER == config.SOLR_SERVICE_SEARCH_HANDLER
    assert config.ANONYMOUS_SOLR_SERVICE_BIGQUERY_HANDLER == config.SOLR_SERVICE_BIGQUERY_HANDLER


@pytest.mark.parametrize(
    "path, headers, host, solr_path",
    [
        ("/query", {}, "normal.example:8984", "/select"),
        ("/query", {"Authorization": "Bearer bot-token"}, "bot.example:8985", "/select"),
        ("/query", {"X-api-uid": "1"}, "anonymous.example:8986", "/select"),
        ("/bigquery", {}, "uploads.example:8990", "/bigquery"),
        ("/bigquery", {"Authorization": "Bearer bot-token"}, "bot.example:8985", "/bigquery"),
        ("/bigquery", {"X-api-uid": "1"}, "anonymous.example:8986", "/bigquery"),
        (
            "/query?q=docs(remote-id)&remote-id=bibcode%0A1234",
            {},
            "uploads.example:8990",
            "/bigquery",
        ),
    ],
)
def test_search_uses_distinct_deployment_hosts_for_each_role(monty, path, headers, host, solr_path):
    app = create_app(
        TESTING=True,
        SQLALCHEMY_DATABASE_URI="sqlite://",
        SOLR_SERVICE_SEARCH_HANDLER="http://normal.example:8984/solr/select",
        SOLR_SERVICE_BIGQUERY_HANDLER="http://uploads.example:8990/solr/bigquery",
        BOT_SOLR_SERVICE_SEARCH_HANDLER="http://bot.example:8985/solr/select",
        BOT_SOLR_SERVICE_BIGQUERY_HANDLER="http://bot.example:8985/solr/bigquery",
        ANONYMOUS_SOLR_SERVICE_SEARCH_HANDLER="http://anonymous.example:8986/solr/select",
        ANONYMOUS_SOLR_SERVICE_BIGQUERY_HANDLER="http://anonymous.example:8986/solr/bigquery",
        BOT_TOKENS=["bot-token"],
    )
    monty.expect(solr_path, host=host, body={})
    try:
        response = app.test_client().get(path, headers=headers)

        assert response.status_code == 200
        assert len(monty.calls) == 1
        assert monty.calls[0].url == "http://{}/solr{}".format(host, solr_path)
        assert monty.calls[0].headers["Host"] == host
    finally:
        app.db.engine.dispose()


def test_default_startup_dispatches_public_query_without_bot_token_override(monty):
    app = create_app(
        TESTING=True,
        SQLALCHEMY_DATABASE_URI="sqlite://",
        SOLR_SERVICE_SEARCH_HANDLER="http://normal.test:8984/solr/select",
    )
    monty.expect("/select", host="normal.test:8984", body={"response": {"docs": []}})
    try:
        response = app.test_client().get("/query?q=public")

        assert response.status_code == 200
        assert len(monty.calls) == 1
        assert monty.calls[0].url == "http://normal.test:8984/solr/select"
    finally:
        app.db.engine.dispose()


@pytest.mark.parametrize(
    "reference, path, body",
    [
        ("saved", "/vault/query/saved", {"query": json.dumps({"bigquery": "bibcode\nA"})}),
        ("library/abc", "/biblib/libraries/abc", {"documents": ["A"], "metadata": {}}),
    ],
)
def test_default_sources_route_through_adsws(monty, sources, reference, path, body):
    app = create_app(
        TESTING=True,
        SQLALCHEMY_DATABASE_URI="sqlite://",
        SOLR_SERVICE_BIGQUERY_HANDLER="http://normal.test/solr/bigquery",
    )
    sources.expect("http://adsws" + path, body=body)
    monty.expect("/bigquery")
    try:
        response = app.test_client().get(
            "/query",
            query_string={"q": f"docs({reference})"},
            headers={"Authorization": "Bearer reader"},
        )
        assert response.status_code == 200
        assert sources.calls[0].headers["Host"] == "adsws"
    finally:
        app.db.engine.dispose()


def test_search_projection_includes_citation_and_publication_metadata(app):
    query = {"q": "star"}
    SolrInterface().preprocess_request("SOLR_SERVICE_SEARCH_HANDLER", query)

    fields = set(query["fl"].split(","))
    assert {"id", "recid", "title", "abstract", "author", "bibcode", "identifier"} <= fields
    assert {"volume", "page", "bibstem", "doctype", "pubdate", "pub", "pub_raw"} <= fields
    assert {"citation_count", "read_count", "esources"} <= fields


@pytest.mark.parametrize("handler", ["SOLR_SERVICE_QTREE_HANDLER", "SOLR_SERVICE_TVRH_HANDLER"])
def test_non_search_handlers_skip_default_projection(app, handler):
    query = {"q": "star"}
    SolrInterface().preprocess_request(handler, query)
    assert "fl" not in query


def test_default_solr_service_bind_executes_query_without_bind_override():
    app = create_app(SQLALCHEMY_DATABASE_URI="sqlite://")
    engine = app.db.get_engine(app, bind="solr_service")

    try:
        with engine.connect() as connection:
            assert connection.execute("SELECT 1").scalar() == 1
    finally:
        engine.dispose()
        app.db.engine.dispose()
