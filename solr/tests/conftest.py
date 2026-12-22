import json
import logging
from collections import namedtuple
from email.parser import BytesParser
from email.policy import default
from urllib.parse import parse_qs, urlsplit

import pytest
from httpretty import HTTPretty
from requests.structures import CaseInsensitiveDict

from solr.app import create_app
from solr.models import Base


CapturedRequest = namedtuple('CapturedRequest', 'url method headers form params body parts')


class MontySolr(object):
    """Strict, ordered HTTP boundary for the small montysolr contract corpus."""

    hosts = {
        'normal': 'normal.test',
        'bot': 'bot.test',
        'anonymous': 'anonymous.test',
    }

    corpus = [
        {'id': str(i), 'recid': i, 'title': 'Title {}'.format(i), 'bibcode': 'BIBCODE{}'.format(i)}
        for i in range(1, 6)
    ]

    def __init__(self):
        self.expected = []
        self.calls = []
        self._error = None

    def expect(self, path='/select', *, host='normal', body=None, status=200, headers=None):
        self.expected.append(
            {
                'path': path,
                'host': self.hosts[host] if host in self.hosts else host,
                'body': body,
                'status': status,
                'headers': headers or {},
            }
        )
        HTTPretty.register_uri(
            HTTPretty.POST,
            'http://{}/solr{}'.format(self.expected[-1]['host'], path),
            body=self._callback,
        )
        return self

    def _callback(self, request, uri, response_headers):
        actual_url, request_headers, form, query, raw, parts = self._capture(request, uri)
        self.calls.append(
            CapturedRequest(actual_url, request.method, request_headers, form, query, raw, parts)
        )

        index = len(self.calls) - 1
        if index >= len(self.expected):
            self._error = AssertionError('unexpected Solr request: {}'.format(actual_url))
            return 599, response_headers, b'Unexpected Solr request'

        expected = self.expected[index]
        self._check_destination(request, uri, request_headers, expected, actual_url)
        params = form or query
        body = expected['body']
        if body is None:
            body = self._corpus_response(params)
        payload = body if isinstance(body, str) else json.dumps(body)
        response_headers.update(expected['headers'])
        response_headers.setdefault('Content-Type', 'application/json')
        return expected['status'], response_headers, payload

    def _capture(self, request, uri):
        parsed_uri = urlsplit(uri)
        parsed_path = urlsplit(request.path)
        actual_url = '{}://{}{}'.format(parsed_uri.scheme, parsed_uri.netloc, parsed_path.path)
        headers = CaseInsensitiveDict(request.headers.items())
        raw = request.body
        if isinstance(raw, str):
            raw = raw.encode('utf-8')
        raw = raw or b''
        query = parse_qs(parsed_path.query, keep_blank_values=True)
        form, parts = self._parse_body(raw, headers.get('Content-Type', ''))
        return actual_url, headers, form, query, raw, parts

    @staticmethod
    def _parse_body(raw, content_type):
        if not content_type.lower().startswith('multipart/form-data'):
            return parse_qs(raw.decode('utf-8', 'replace'), keep_blank_values=True), []

        message = BytesParser(policy=default).parsebytes(
            (
                'Content-Type: {}\r\nMIME-Version: 1.0\r\n\r\n'.format(content_type).encode('ascii')
                + raw
            )
        )
        form = {}
        parts = []
        for part in message.iter_parts():
            disposition = part.get_params(header='content-disposition', failobj=[])
            attrs = dict(disposition[1:])
            payload = part.get_payload(decode=True) or b''
            name = attrs.get('name', '')
            filename = attrs.get('filename')
            parts.append((name, filename, part.get_content_type(), payload))
            if filename is None:
                charset = part.get_content_charset() or 'utf-8'
                form.setdefault(name, []).append(payload.decode(charset, 'replace'))
        return form, parts

    def _check_destination(self, request, uri, headers, expected, actual_url):
        parsed_uri = urlsplit(uri)
        parsed_path = urlsplit(request.path)
        authority = expected['host']
        if (
            parsed_path.path != '/solr' + expected['path']
            or parsed_uri.netloc != authority
            or headers.get('Host') != authority
        ):
            self._error = AssertionError(
                'Solr request {} did not match expected path/host {}'.format(
                    actual_url, expected['path'] + ' at ' + authority
                )
            )

    def _corpus_response(self, params):
        rows = int(params.get('rows', ['5'])[0])
        start = max(0, int(params.get('start', ['0'])[0]))
        fields = params.get('fl', [])
        docs = self.corpus[start : start + rows]
        if fields and fields[0] != '*':
            selected = {field.strip() for item in fields for field in item.split(',')}
            docs = [{key: value for key, value in doc.items() if key in selected} for doc in docs]
        return {
            'responseHeader': {
                'status': 0,
                'params': {
                    key: values[0] if len(values) == 1 else values for key, values in params.items()
                },
            },
            'response': {'numFound': len(self.corpus), 'start': start, 'docs': docs},
        }

    def finish(self):
        if self._error:
            raise self._error
        assert len(self.calls) == len(self.expected), 'expected {} Solr calls, observed {}'.format(
            len(self.expected), len(self.calls)
        )


SourceCall = namedtuple('SourceCall', 'url headers params')


class Sources(object):
    def __init__(self):
        self.expected = []
        self.calls = []
        self._error = None

    def expect(self, url, body=None, status=200):
        self.expected.append(
            {
                'url': url,
                'body': body,
                'status': status,
            }
        )
        HTTPretty.register_uri(HTTPretty.GET, url, body=self._callback)
        return self

    def _callback(self, request, uri, response_headers):
        parsed = urlsplit(uri)
        path = urlsplit(request.path)
        actual_url = '{}://{}{}'.format(parsed.scheme, parsed.netloc, path.path)
        headers = CaseInsensitiveDict(request.headers.items())
        self.calls.append(
            SourceCall(
                actual_url,
                headers,
                parse_qs(path.query, keep_blank_values=True),
            )
        )

        index = len(self.calls) - 1
        if index >= len(self.expected):
            self._error = AssertionError('unexpected source request: {}'.format(actual_url))
            return 599, response_headers, b'Unexpected source request'

        expected = self.expected[index]
        if actual_url != expected['url']:
            self._error = AssertionError(
                'source URL {!r} != {!r}'.format(actual_url, expected['url'])
            )
            return 599, response_headers, b'Unexpected source URL'

        body = expected['body']
        payload = body if isinstance(body, str) else json.dumps(body)
        response_headers.setdefault('Content-Type', 'application/json')
        return expected['status'], response_headers, payload

    def finish(self):
        if self._error:
            raise self._error
        assert len(self.calls) == len(self.expected), (
            'expected {} source calls, observed {}'.format(len(self.expected), len(self.calls))
        )


@pytest.fixture(autouse=True)
def block_external_http():
    HTTPretty.enable(allow_net_connect=False)
    try:
        yield
    finally:
        HTTPretty.reset()
        HTTPretty.disable()


@pytest.fixture(autouse=True)
def disable_ambient_proxies(monkeypatch):
    monkeypatch.setenv('NO_PROXY', '*')
    monkeypatch.setenv('no_proxy', '*')


@pytest.fixture
def app():
    config = {
        'TESTING': True,
        'PROPAGATE_EXCEPTIONS': True,
        'SQLALCHEMY_DATABASE_URI': 'sqlite://',
        'SQLALCHEMY_ECHO': False,
        'BOT_TOKENS': ['bot', 'b'],
        'SOLR_SERVICE_SEARCH_HANDLER': 'http://normal.test/solr/select',
        'BOT_SOLR_SERVICE_SEARCH_HANDLER': 'http://bot.test/solr/select',
        'ANONYMOUS_SOLR_SERVICE_SEARCH_HANDLER': 'http://anonymous.test/solr/select',
        'SOLR_SERVICE_BIGQUERY_HANDLER': 'http://normal.test/solr/bigquery',
        'BOT_SOLR_SERVICE_BIGQUERY_HANDLER': 'http://bot.test/solr/bigquery',
        'ANONYMOUS_SOLR_SERVICE_BIGQUERY_HANDLER': 'http://anonymous.test/solr/bigquery',
        'SOLR_SERVICE_TVRH_HANDLER': 'http://normal.test/solr/tvrh',
        'SOLR_SERVICE_QTREE_HANDLER': 'http://normal.test/solr/qtree',
        'VAULT_ENDPOINT': 'http://vault.test/query',
        'LIBRARY_ENDPOINT': 'http://biblib.test/libraries',
    }
    application = create_app(**config)
    Base.metadata.create_all(bind=application.db.engine)

    try:
        with application.app_context():
            yield application
    finally:
        application.db.session.remove()
        Base.metadata.drop_all(bind=application.db.engine)
        application.db.engine.dispose()


@pytest.fixture
def app_logs(app):
    messages = []

    class Capture(logging.Handler):
        def emit(self, record):
            messages.append(record.getMessage())

    handler = Capture()
    old_level = app.logger.level
    app.logger.setLevel(logging.INFO)
    app.logger.addHandler(handler)
    try:
        yield messages
    finally:
        app.logger.removeHandler(handler)
        app.logger.setLevel(old_level)


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def monty():
    mock = MontySolr()
    try:
        yield mock
    finally:
        mock.finish()


@pytest.fixture
def sources():
    mock = Sources()
    try:
        yield mock
    finally:
        mock.finish()
