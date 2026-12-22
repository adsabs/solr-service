import json
import re


RESOURCE_CONTRACTS = {
    '/status': ([], ['GET', 'HEAD', 'OPTIONS'], [1000, 86400]),
    '/query': ([], ['GET', 'HEAD', 'OPTIONS'], [5000, 86400]),
    '/tvrh': ([], ['GET', 'HEAD', 'OPTIONS'], [500, 86400]),
    '/qtree': ([], ['GET', 'HEAD', 'OPTIONS'], [500, 86400]),
    '/bigquery': (['api'], ['GET', 'HEAD', 'OPTIONS', 'POST'], [100, 86400]),
}


def resource_for(resources, endpoint):
    endpoint_name = endpoint.rstrip('/').rsplit('/', 1)[-1]
    matches = [
        value
        for path, value in resources.items()
        if path.rstrip('/').rsplit('/', 1)[-1] == endpoint_name
    ]
    assert len(matches) == 1
    return matches[0]


def test_resource_discovery_contract(client):
    response = client.get('/resources')

    assert response.status_code == 200
    assert response.is_json
    resources = response.get_json()
    for endpoint, (scopes, methods, rate_limit) in RESOURCE_CONTRACTS.items():
        resource = resource_for(resources, endpoint)
        assert resource['scopes'] == scopes
        assert set(resource['methods']) == set(methods)
        assert resource['rate_limit'] == rate_limit
        assert isinstance(resource['description'], str)


def test_status_and_success_representation(client):
    response = client.get('/status')

    assert response.status_code == 200
    assert response.get_json() == {'app': 'solr.app', 'status': 'online'}
    assert response.headers['Content-Type'].startswith('application/json')
    assert re.fullmatch(r'Solr Microservice v\d+\.\d+', response.headers['Server'])
    assert response.headers['Cache-Control'] == 'public, max-age=600'


def test_status_cache_control_can_be_configured(app, client):
    app.config['SOLR_CACHE_CONTROL'] = 'private, max-age=30'

    response = client.get('/status')

    assert response.headers['Cache-Control'] == 'private, max-age=30'


def test_server_header_uses_configured_deployment_version(app, client):
    app.config['SOLR_SERVICE_VERSION'] = 'v8.2'

    response = client.get('/status')

    assert response.headers['Server'] == 'Solr Microservice v8.2'


def test_search_default_parameters_and_representation(client, monty):
    monty.expect('/select', host='normal')

    response = client.get('/query')

    assert response.status_code == 200
    assert response.is_json
    assert response.headers['Server'].startswith('Solr Microservice ')
    assert response.headers['Cache-Control'] == 'public, max-age=600'
    assert monty.calls[0].headers['Content-Type'] == 'application/x-www-form-urlencoded'
    form = monty.calls[0].form
    assert form['rows'] == ['10']
    assert form['start'] == ['0']
    assert form['fl'] == ['id']
    assert form['wt'] == ['json']


def test_bigquery_get_without_stream_uses_bigquery_handler(client, monty):
    expected = {
        'responseHeader': {'params': {'q': ['*:*']}},
        'response': {'numFound': 1, 'start': 0, 'docs': [{'id': '1', 'title': 'Title 1'}]},
    }
    monty.expect('/bigquery', host='normal', body=expected)

    response = client.get('/bigquery?q=*:*')

    assert response.status_code == 200
    assert response.get_json()['response']['docs'] == [{'id': '1', 'title': 'Title 1'}]
    assert monty.calls[0].url.endswith('/bigquery')


def test_qtree_preserves_json_tree_representation(client, monty):
    tree = {'field': 'author', 'children': [{'term': 'Ada'}]}
    expected = {'responseHeader': {'status': 0}, 'qtree': json.dumps(tree)}
    monty.expect('/qtree', host='normal', body=expected)

    response = client.get('/qtree?q=author:Ada')

    assert response.status_code == 200
    assert response.get_json() == expected


def test_qtree_preserves_parse_error_representation(client, monty):
    expected = {'qtreeError': 'Cannot parse query'}
    monty.expect('/qtree', host='normal', body=expected)

    response = client.get('/qtree?q=bad:(')

    assert response.status_code == 200
    assert response.get_json() == expected


def test_tvrh_adds_filter_marker_to_term_vector_response(client, monty):
    expected = {
        'termVectors': ['uniqueKeyFieldName', 'id', '1', ['uniqueKey', '1']],
        'filtered': 'true',
        'response': {'numFound': 1, 'docs': [{'id': '1'}]},
    }
    monty.expect(
        '/tvrh',
        host='normal',
        body={'termVectors': expected['termVectors'], 'response': expected['response']},
    )

    response = client.get('/tvrh?q=author:Ada')

    assert response.status_code == 200
    assert response.get_json() == expected


def test_trailing_slashes_are_accepted(client):
    status = client.get('/status/')
    resources = client.get('/resources/')

    assert status.status_code == 200
    assert status.get_json()['status'] == 'online'
    assert resources.status_code == 200


def test_query_trailing_slash_reaches_handler(client, monty):
    expected = {
        'responseHeader': {'params': {'q': ['*:*']}},
        'response': {'numFound': 1, 'start': 0, 'docs': [{'id': '1', 'title': 'Title 1'}]},
    }
    monty.expect('/select', host='normal', body=expected)

    response = client.get('/query/?q=*:*')

    assert response.status_code == 200
    assert response.get_json()['response']['docs'] == [{'id': '1', 'title': 'Title 1'}]


def test_upstream_error_status_is_preserved(client, monty):
    expected = {'error': 'upstream unavailable'}
    monty.expect('/qtree', host='normal', body=expected, status=503)

    response = client.get('/qtree?q=author:Ada')

    assert response.status_code == 503
    assert response.get_json() == expected
    assert response.headers['Content-Type'].startswith('application/json')
    assert 'Cache-Control' not in response.headers


def test_sql_statement_text_is_not_logged_in_production_mode(caplog):
    from sqlalchemy import text

    from solr.app import create_app

    app = create_app(SQLALCHEMY_DATABASE_URI='sqlite://')
    secret_query = 'production-private-query-text'
    try:
        with app.app_context():
            with app.db.engine.connect() as connection:
                connection.execute(text("SELECT '{}'".format(secret_query)))

        assert secret_query not in caplog.text

    finally:
        app.db.engine.dispose()


def test_unsupported_resource_methods_do_not_dispatch(client, monty):
    for endpoint, method in [
        ('/resources', 'post'),
        ('/status', 'post'),
        ('/query', 'post'),
        ('/tvrh', 'post'),
        ('/qtree', 'post'),
        ('/bigquery', 'put'),
        ('/bigquery', 'delete'),
    ]:
        response = getattr(client, method)(endpoint)
        assert response.status_code == 405, (endpoint, method)

    assert monty.calls == []
