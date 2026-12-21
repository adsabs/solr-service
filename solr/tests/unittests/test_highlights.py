import json

import pytest

from solr.views import SolrInterface


def response_with_highlights(docs, highlighting):
    return {
        'response': {'numFound': len(docs), 'start': 0, 'docs': docs},
        'responseHeader': {'status': 0, 'QTime': 7},
        'highlighting': highlighting,
        'facets': {'count': 3},
    }


def test_search_highlights_inject_publisher_and_derive_hl_query(client, monty):
    response = response_with_highlights(
        [{'id': '1', 'publisher': 'Allowed'}],
        {'1': {'body': ['before <em>match</em> after']}},
    )
    monty.expect('/select', body=response)

    result = client.get('/query', query_string={'q': 'title:match', 'hl': 'true'})

    assert result.status_code == 200
    assert json.loads(result.get_data(as_text=True))['highlighting'] == {
        '1': {'body': ['before <em>match</em> after']}
    }
    assert monty.calls[0].form['hl.q'] == ['title:match']
    assert 'publisher' in monty.calls[0].form['fl'][0].split(',')


def test_search_without_highlighting_does_not_inject_publisher(client, monty):
    response = response_with_highlights(
        [{'id': '1', 'publisher': 'Allowed'}],
        {'1': {'body': ['<em>match</em>']}},
    )
    monty.expect('/select', body=response)

    result = client.get('/query', query_string={'q': 'title:match'})

    assert result.status_code == 200
    assert 'publisher' not in monty.calls[0].form['fl'][0].split(',')


def test_search_with_multifield_fl_keeps_fields_and_other_highlights(client, monty):
    monty.expect(
        '/select',
        body=response_with_highlights(
            [
                {'id': 'blocked', 'publisher': 'IEEE'},
                {'id': 'allowed', 'publisher': 'Elsevier'},
            ],
            {'allowed': {'body': ['public <em>match</em>']}},
        ),
    )

    result = client.get(
        '/query',
        query_string={
            'q': '*:*',
            'hl': 'true',
            'fl': 'id,title,publisher',
        },
    )

    assert result.status_code == 200
    payload = json.loads(result.get_data(as_text=True))
    assert payload['highlighting'] == {
        'allowed': {'body': ['public <em>match</em>']},
    }
    assert monty.calls[0].form['fl'] == ['id,title,publisher']


def test_false_highlighting_value_is_forwarded(client, monty):
    monty.expect('/select', body={'response': {'docs': []}})

    result = client.get('/query', query_string={'q': 'title:match', 'hl': 'false'})

    assert result.status_code == 200
    assert 'error' not in result.get_json()
    assert monty.calls[0].form['hl'] == ['false']
    assert 'publisher' in monty.calls[0].form['fl'][0].split(',')


@pytest.mark.parametrize(
    'headers,host',
    [
        ({}, 'normal'),
        ({'Authorization': 'Bearer bot'}, 'bot'),
        ({'X-api-uid': '1'}, 'anonymous'),
    ],
)
def test_explicit_highlight_query_preserves_fl_and_adds_required_fields(
    client, monty, headers, host
):
    monty.expect(
        '/select',
        host=host,
        body=response_with_highlights(
            [{'id': '1', 'publisher': 'Allowed', 'title': 'the title'}],
            {'1': {'title': ['<em>x</em>']}},
        ),
    )

    result = client.get(
        '/query',
        query_string=[
            ('q', 'title:query'),
            ('hl', 'true'),
            ('hl.q', 'title:highlight'),
            ('fl', 'title'),
        ],
        headers=headers,
    )

    assert result.status_code == 200
    payload = json.loads(result.get_data(as_text=True))
    assert payload['response']['docs'][0]['title'] == 'the title'
    assert payload['highlighting']['1']['title'] == ['<em>x</em>']
    assert monty.calls[0].form['hl.q'] == ['title:highlight']
    assert {'id', 'publisher', 'title'} <= set(monty.calls[0].form['fl'][0].split(','))


@pytest.mark.parametrize('publisher', ['IEEE', ['Other', 'iEeE']])
def test_blocked_publisher_removes_only_body_and_ack_highlights(client, monty, publisher):
    body = response_with_highlights(
        [
            {'id': 10},
            {'id': 11, 'publisher': publisher},
            {'id': 12, 'publisher': 'Elsevier'},
            {'id': 13, 'publisher': 'Elsevier'},
        ],
        {
            '11': {
                'body': ['secret <em>body</em>'],
                'ack': ['secret <em>ack</em>'],
                'title': ['<em>title</em>'],
            },
            '12': {'body': ['public <em>body</em>'], 'ack': ['public <em>ack</em>']},
            '10': {'body': ['unknown <em>body</em>']},
            '13': {'body': ['unrelated <em>body</em>']},
        },
    )
    monty.expect('/select', body=body)

    result = client.get('/query', query_string={'q': '*:*', 'hl': 'true'})

    assert result.status_code == 200
    data = json.loads(result.get_data(as_text=True))
    assert data['highlighting'] == {
        '11': {'title': ['<em>title</em>']},
        '12': {'body': ['public <em>body</em>'], 'ack': ['public <em>ack</em>']},
        '10': {'body': ['unknown <em>body</em>']},
        '13': {'body': ['unrelated <em>body</em>']},
    }
    assert data['facets'] == {'count': 3}
    assert data['responseHeader'] == {'status': 0, 'QTime': 7}


def test_non_search_handler_does_not_inject_search_highlight_fields(client, monty):
    monty.expect(
        '/tvrh', body=response_with_highlights([{'id': '1'}], {'1': {'body': ['<em>match</em>']}})
    )

    result = client.get('/tvrh', query_string={'q': 'title:match', 'hl': 'true'})

    assert result.status_code == 200
    assert 'publisher' not in monty.calls[0].form['fl'][0].split(',')
    assert 'hl.q' not in monty.calls[0].form


@pytest.mark.parametrize(
    'authorization,host,extra_headers',
    [
        ('Bearer user', 'normal', {}),
        ('Bearer bot', 'bot', {}),
        ('Bearer user', 'anonymous', {'X-api-uid': '1'}),
    ],
)
def test_direct_bigquery_post_redacts_blocked_publisher_highlights(
    client, monty, authorization, host, extra_headers
):
    body = response_with_highlights(
        [{'id': 'blocked', 'publisher': 'IEEE', 'title': 'the title'}],
        {
            'blocked': {
                'body': ['restricted <em>secret</em>'],
                'ack': ['restricted <em>ack</em>'],
                'title': ['<em>public</em>'],
            }
        },
    )
    monty.expect('/bigquery', host=host, body=body)

    result = client.post(
        '/bigquery',
        data={'q': 'docs(stream)', 'stream': 'bibcode\n2020A\n', 'hl': 'true', 'fl': 'title'},
        headers={'Authorization': authorization, **extra_headers},
    )

    assert result.status_code == 200
    payload = json.loads(result.get_data(as_text=True))
    assert payload['highlighting']['blocked']['title'] == ['<em>public</em>']
    assert payload['response']['docs'][0]['title'] == 'the title'
    assert payload['responseHeader'] == {'status': 0, 'QTime': 7}
    assert 'body' not in payload['highlighting']['blocked']
    assert 'ack' not in payload['highlighting']['blocked']
    assert monty.calls[0].url.endswith('/bigquery')
    assert monty.calls[0].params['hl'] == ['true']
    assert {'id', 'publisher', 'title'} <= set(monty.calls[0].params['fl'][0].split(','))


@pytest.mark.parametrize(
    'text,limit,expected',
    [
        ('plain text without markup', 12, []),
        ('aa<EM>x</EM>zzzz', 10, ['<EM>x</EM>']),
        ('<em>a</em><em>b</em>tail', 20, ['<em>a</em><em>b</em>']),
        ('<em>a</em>0123456789<em>b</em>', 10, ['<em>a</em>', '<em>b</em>']),
        ('0123456789<em>x</em>abcdefghij', 12, ['9<em>x</em>a']),
        ('<em>x</em>0123456789', 10, ['<em>x</em>']),
        ('<em>x</em>', 11, ['<em>x</em>']),
        ('0123456789<em>x</em>', 10, ['<em>x</em>']),
        ('<em>1234</em>', 13, ['<em>1234</em>']),
        ('<em>12345</em>', 13, []),
    ],
)
def test_highlight_window_boundaries(text, limit, expected):
    assert SolrInterface().apply_highlight_window(text, limit) == expected


def test_highlight_window_groups_at_exact_span_boundaries():
    text = '<em>a</em>123456789<em>b</em>zzzzzzzzz'

    assert SolrInterface().apply_highlight_window(text, 28) == [
        '<em>a</em>123456789<em>b</em',
        '123456789<em>b</em>zzzzzzzzz',
    ]
    assert SolrInterface().apply_highlight_window(text, 29) == [
        '<em>a</em>123456789<em>b</em>',
    ]
    assert SolrInterface().apply_highlight_window(text, 30) == [
        '<em>a</em>123456789<em>b</em>z',
    ]


def test_highlight_window_redistributes_padding_at_right_edge():
    assert SolrInterface().apply_highlight_window('abcdefghijkl<em>x</em>z', 13) == [
        'kl<em>x</em>z'
    ]


def test_highlight_window_skips_oversized_match_and_keeps_following_match():
    assert SolrInterface().apply_highlight_window(
        '<em>this match is too long</em>xx<em>y</em>', 12
    ) == ['xx<em>y</em>']


def test_highlight_window_groups_matches_from_nonzero_offset():
    assert SolrInterface().apply_highlight_window('xx<em>a</em>12<em>b</em>yy', 24) == [
        'x<em>a</em>12<em>b</em>y'
    ]


def test_highlight_request_uses_configured_fragment_size(client, monty, monkeypatch):
    monkeypatch.setitem(client.application.config, 'SOLR_SERVICE_MAX_FRAGSIZE', 13)
    monty.expect(
        '/select',
        body=response_with_highlights(
            [{'id': 1, 'publisher': 'Allowed'}],
            {'1': {'body': ['abcdefghijkl<em>x</em>z']}},
        ),
    )

    result = client.get('/query', query_string={'q': '*:*', 'hl': 'true'})

    assert result.status_code == 200
    payload = json.loads(result.get_data(as_text=True))
    assert payload['highlighting']['1']['body'] == ['kl<em>x</em>z']


def test_highlight_request_uses_default_fragment_size_when_unconfigured(client, monty, monkeypatch):
    monkeypatch.delitem(client.application.config, 'SOLR_SERVICE_MAX_FRAGSIZE', raising=False)
    before = 'a' * 200
    after = 'b' * 200
    monty.expect(
        '/select',
        body=response_with_highlights(
            [{'id': 2, 'publisher': 'Allowed'}],
            {'2': {'body': [before + '<em>x</em>' + after]}},
        ),
    )

    result = client.get('/query', query_string={'q': '*:*', 'hl': 'true'})

    assert result.status_code == 200
    payload = json.loads(result.get_data(as_text=True))
    assert payload['highlighting']['2']['body'] == [before[-95:] + '<em>x</em>' + after[:95]]


def test_missing_publisher_before_blocked_numeric_id_preserves_allowed_snippet(client, monty):
    monty.expect(
        '/select',
        body=response_with_highlights(
            [{'id': 1}, {'publisher': 'IEEE', 'id': 2}],
            {
                '1': {'body': ['public <em>match</em>']},
                '2': {'body': ['private <em>match</em>']},
            },
        ),
    )
    result = client.get('/query', query_string={'q': '*:*', 'hl': 'true'})
    assert result.status_code == 200
    payload = json.loads(result.get_data(as_text=True))
    assert payload['highlighting'] == {
        '1': {'body': ['public <em>match</em>']},
        '2': {},
    }


def test_highlight_without_document_id_returns_bad_gateway(client, monty):
    monty.expect(
        '/select',
        body=response_with_highlights(
            [{'publisher': 'IEEE'}],
            {'restricted': {'body': ['restricted <em>match</em>']}},
        ),
    )
    result = client.get('/query', query_string={'q': '*:*', 'hl': 'true'})
    assert result.status_code == 502


def test_highlight_window_counts_markup_in_span_and_redistributes_odd_padding():
    # The complete marked match is 10 characters, leaving three padding characters.
    assert SolrInterface().apply_highlight_window('abcdefghijkl<em>x</em>mnopqrstuv', 13) == [
        'l<em>x</em>mn'
    ]
