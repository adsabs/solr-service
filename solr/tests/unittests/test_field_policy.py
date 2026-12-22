import pytest

from solr.models import Limits


FACET_FIELDS = [
    'bibstem_facet',
    'author_facet_hier',
    'property',
    'keyword_facet',
    'year',
    'bibgroup_facet',
    'data_facet',
    'vizier_facet',
    'grant_facet_hier',
    'database',
    'simbad_object_facet_hier',
    'aff_facet_hier',
    'doctype_facet_hier',
    'first_author_facet_hier',
    'ned_object_facet_hier',
]
PIVOT_FIELDS = ['property', 'year', 'citation_count', 'read_count', 'year']
STATS_FIELDS = ['citation_count', 'read_count', 'citation_count_norm', 'credit_count']
HIGHLIGHT_FIELDS = ['title', 'abstract', 'keyword', 'author']
SORT_FIELDS = [
    'id asc',
    'author_count asc',
    'bibcode asc',
    'citation_count asc',
    'citation_count_norm asc',
    'classic_factor asc',
    'first_author asc',
    'date asc',
    'entry_date asc',
    'read_count asc',
    'score asc',
    'id desc',
    'author_count desc',
    'bibcode desc',
    'citation_count desc',
    'citation_count_norm desc',
    'classic_factor desc',
    'first_author desc',
    'date desc',
    'entry_date desc',
    'read_count desc',
    'score desc',
]
ALLOWED_FIELDS = (
    'abstract,aff,alternate_bibcode,alternate_title,arxiv_class,author,bibcode,'
    'bibgroup,bibstem,citation_count,copyright,data,database,doctype,doi,first_author,'
    'grant,has,id,identifier,indexstamp,issue,keyword,lang,orcid_other,orcid_pub,'
    'orcid_user,page,property,pub,pubdate,read_count,title,vizier,volume,year'
)


def search(client, monty, params, headers=None):
    previous_calls = len(monty.calls)
    monty.expect('/select', host='normal')
    response = client.get('/query', query_string=params, headers=headers or {})
    assert response.status_code == 200
    assert len(monty.calls) == previous_calls + 1
    return monty.calls[-1]


def test_fl_normalization_and_wildcard_policy(client, monty):
    call = search(client, monty, [('fl', ' TITLE , body '), ('fl', 'ID,ack')])
    assert call.form['fl'] == ['title,id']
    assert 'fq' not in call.form

    call = search(client, monty, {'fl': ' * '})
    assert set(call.form['fl'][0].split(',')) == set(ALLOWED_FIELDS.split(','))

    call = search(client, monty, {'fl': 'title,*,body'})
    assert call.form['fl'] == ['title']


def test_wildcard_falls_back_to_id_without_public_fields(app, client, monty):
    app.config['SOLR_SERVICE_ALLOWED_FIELDS'] = []
    app.config['SOLR_SERVICE_DISALLOWED_FIELDS'] = None

    call = search(client, monty, {'fl': '*,*'})
    assert call.form['fl'] == ['id']


def test_disallowed_only_fields_do_not_expand_wildcard(client, monty):
    call = search(client, monty, {'fl': 'body,full,ack,readers,reader,email'})
    assert call.form['fl'] == ['id']
    assert 'fq' not in call.form

    call = search(client, monty, {'fl': '*,body'})
    assert set(call.form['fl'][0].split(',')) == set(ALLOWED_FIELDS.split(','))


@pytest.mark.parametrize(
    "key,allowed,denied",
    [
        ('facet.field', FACET_FIELDS, 'not_a_facet'),
        ('facet.pivot', PIVOT_FIELDS, 'not_a_pivot'),
        ('stats.field', STATS_FIELDS, 'body'),
        ('hl.fl', HIGHLIGHT_FIELDS, 'body'),
        ('sort', SORT_FIELDS, 'body asc'),
    ],
)
def test_shipped_field_allowlists_and_denials(client, monty, key, allowed, denied):
    supplied = ', '.join(value.upper() for value in allowed) + ', ' + denied
    call = search(client, monty, {key: supplied})
    assert set(call.form[key][0].split(',')) == set(allowed)

    call = search(client, monty, {key: denied})
    assert key not in call.form or call.form[key] == ['']


def test_highlight_fields_use_their_own_allowlist(app, client, monty):
    app.config['SOLR_SERVICE_ALLOWED_HIGHLIGHTS_FIELDS'] = ['ack']
    app.config['SOLR_SERVICE_DISALLOWED_FIELDS'] = ['ack']

    call = search(client, monty, {'hl.fl': 'ack'})
    assert call.form['hl.fl'] == ['ack']


def test_repeated_filtered_field_parameters_keep_order(client, monty):
    call = search(
        client,
        monty,
        [
            ('facet.field', ' YEAR,property '),
            ('facet.field', 'keyword_facet,unknown'),
            ('sort', ' ID DESC '),
            ('sort', 'score asc,wrong asc'),
        ],
    )
    assert call.form['facet.field'] == ['year,property,keyword_facet']
    assert call.form['sort'] == ['id desc,score asc']


def test_cites_fl_uses_field_policy(client, monty):
    call = search(client, monty, {'cites.fl': ' TITLE , body , ID '})
    assert call.form['cites.fl'] == ['title,id']


def test_bigquery_content_type_is_preserved_for_get_without_files(client, monty):
    monty.expect('/bigquery', host='normal')

    response = client.get(
        '/bigquery?q=*:*',
        headers={'Content-Type': 'big-query/json; charset=utf-8'},
    )

    assert response.status_code == 200
    assert monty.calls[0].headers['Content-Type'] == 'big-query/json; charset=utf-8'


def seed_protective_grants(app):
    with app.app_context():
        app.db.session.add_all(
            [
                Limits(uid='101', field='ack', filter='owner:alice'),
                Limits(uid='101', field='full', filter='owner:full'),
                Limits(uid='202', field='body', filter='owner:bob'),
                Limits(uid='303', field='ack', filter=''),
                Limits(uid='404', field='ack', filter='*:*'),
                Limits(uid='default', field='ack', filter='owner:default'),
            ]
        )
        app.db.session.commit()


@pytest.mark.parametrize(
    "headers,fields,expected_fields,expected_filter",
    [
        ({'X-Adsws-Uid': '101', 'X-api-uid': '202'}, 'title,ack', 'title,ack', 'owner:alice'),
        ({'X-Adsws-Uid': 'default', 'X-api-uid': '101'}, 'title,ack', 'title,ack', 'owner:alice'),
        ({'X-Adsws-Uid': '101'}, 'ack', 'id,ack', 'owner:alice'),
        ({'X-Adsws-Uid': '202'}, 'title,body', 'title,body', 'owner:bob'),
        ({'X-api-uid': '101'}, 'title,ack', 'title,ack', 'owner:alice'),
        ({'X-Adsws-Uid': '303'}, 'title,ack', 'title', None),
        ({}, 'title,body', 'title', None),
        ({'X-Adsws-Uid': '404'}, 'ack', 'id,ack', '*:*'),
        ({}, 'ack', 'id,ack', 'owner:default'),
    ],
)
def test_protective_grants_are_user_scoped(
    app, client, monty, headers, fields, expected_fields, expected_filter
):
    seed_protective_grants(app)
    call = search(client, monty, {'fl': fields}, headers)

    assert call.form['fl'] == [expected_fields]
    if expected_filter is None:
        assert 'fq' not in call.form
    else:
        assert call.form['fq'] == [expected_filter]


def test_protective_grants_preserve_existing_filters_and_multiple_grants(app, client, monty):
    seed_protective_grants(app)
    call = search(
        client,
        monty,
        [('fl', 'title,ack,full'), ('fq', 'year:2020'), ('fq', 'doctype:article')],
        {'X-Adsws-Uid': '101'},
    )

    assert set(call.form['fl'][0].split(',')) == {'title', 'ack', 'full'}
    assert call.form['fq'][:2] == ['year:2020', 'doctype:article']
    assert set(call.form['fq'][2:]) == {'owner:alice', 'owner:full'}


def test_grants_do_not_leak_between_sequential_users(app, client, monty):
    seed_protective_grants(app)

    first = search(client, monty, {'fl': 'ack'}, {'X-Adsws-Uid': '101'})
    second = search(client, monty, {'fl': 'ack,body'}, {'X-Adsws-Uid': '202'})

    assert first.form['fl'] == ['id,ack']
    assert first.form['fq'] == ['owner:alice']
    assert second.form['fl'] == ['id,body']
    assert second.form['fq'] == ['owner:bob']


def test_json_grant_only_filters_its_subquery(app, client, monty):
    with app.app_context():
        app.db.session.add(Limits(uid='505', field='body', filter='owner:nested'))
        app.db.session.commit()

    monty.expect('/bigquery', host='normal')
    response = client.post(
        '/bigquery',
        json={
            'q': 'docs(stream)',
            'stream': 'bibcode\n2026A\n',
            'a.b.fl': 'title,body',
            'a.b.fq': 'owner:nested-existing',
        },
        headers={'X-Adsws-Uid': '505'},
    )

    assert response.status_code == 200
    call = monty.calls[-1]
    assert call.params['a.b.fl'] == ['title,body']
    assert call.params['a.b.fq'] == ['owner:nested-existing', 'owner:nested']
    assert 'a.fq' not in call.params
    assert 'fq' not in call.params


def test_nested_grant_cannot_be_consumed_by_docs_query(app, client, monty):
    seed_protective_grants(app)

    response = client.get(
        '/query',
        query_string={'q': 'docs(sub.fq)', 'sub.fl': 'title,body'},
        headers={'X-Adsws-Uid': '202'},
    )

    assert response.status_code == 400
    assert monty.calls == []


def test_wildcard_does_not_expose_protected_grant_fields(app, client, monty):
    seed_protective_grants(app)
    call = search(client, monty, {'fl': '*'}, {'X-Adsws-Uid': '101'})

    assert set(call.form['fl'][0].split(',')) == set(ALLOWED_FIELDS.split(','))
    assert 'ack' not in call.form['fl'][0].split(',')
    assert 'fq' not in call.form


def test_nested_field_grants_are_isolated_from_top_level(app, client, monty):
    with app.app_context():
        app.db.session.add(Limits(uid='404', field='body', filter='owner:nested'))
        app.db.session.commit()

    call = search(
        client,
        monty,
        {
            'fl': 'title',
            'sub.fl': 'title,body',
            'sub.fq': 'existing:yes',
        },
        {'X-Adsws-Uid': '404'},
    )
    assert call.form['fl'] == ['title']
    assert 'fq' not in call.form
    assert call.form['sub.fl'] == ['title,body']
    assert call.form['sub.fq'] == ['existing:yes', 'owner:nested']
