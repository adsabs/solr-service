import datetime
import json
import re
from urllib.parse import parse_qs

import requests
from flask import current_app, request
from flask_discoverer import advertise
from flask_restful import Resource
from werkzeug.exceptions import BadRequest

from .models import Limits, QueryLog

try:
    from flask_login import current_user
except ImportError:
    current_user = None  # Standalone deployments run without adsws.


_ALLOWLISTS = {
    'hl.fl': 'SOLR_SERVICE_ALLOWED_HIGHLIGHTS_FIELDS',
    'facet.field': 'SOLR_SERVICE_ALLOWED_FACET_FIELDS',
    'facet.pivot': 'SOLR_SERVICE_ALLOWED_FACET_PIVOT',
    'stats.field': 'SOLR_SERVICE_ALLOWED_STATS_FIELDS',
    'sort': 'SOLR_SERVICE_ALLOWED_SORT_FIELDS',
}
_TRACE = 'X-Amzn-Trace-Id'
_MATCH = re.compile(r'<em>[^>]*</em>', re.IGNORECASE)


class StatusView(Resource):
    """Returns the status of this app"""

    scopes = []
    rate_limit = [1000, 60 * 60 * 24]
    decorators = [advertise('scopes', 'rate_limit')]

    def get(self):
        return {'app': current_app.name, 'status': 'online'}, 200


class SolrInterface(Resource):
    handler: dict

    def get_handler_class(self):
        return 'default'

    def get(self):
        return self._forward(request.args.to_dict(flat=False))

    def _forward(self, query):
        is_post = request.method == 'POST'
        try:
            role = self.get_handler_class()
            headers = self.cleanup_solr_request(query)
            files = self.check_for_embedded_bigquery(query)
            if is_post and not files:
                raise BadRequest()
            if files and not is_post:
                role += '_embedded_bigquery'
                if role not in self.handler:
                    raise BadRequest()
        except BadRequest:
            return json.dumps({'error': 'Malformed request'}), 400

        handler = self.handler[role]
        self.preprocess_request(handler, query)
        url = current_app.config[handler]
        if files:
            headers.pop('Content-Type', None)
        body = {'params': query, 'files': files} if files else {'data': query}

        self._log_dispatch(url)
        start = datetime.datetime.now(datetime.timezone.utc)
        # A pooled connection can bypass ingress affinity cookie assignment.
        response = requests.post(url, headers=headers, cookies=self.set_cookies(request), **body)
        end = datetime.datetime.now(datetime.timezone.utc)
        current_app.logger.info(
            "Received response from endpoint '%s' with status code '%s'", url, response.status_code
        )
        return self._process_response(response, query, start, end, is_post)

    @staticmethod
    def _log_dispatch(url):
        uid = request.headers.get('X-api-uid')
        if current_user is not None:
            try:
                uid = current_user.get_id()
            except (AttributeError, RuntimeError):
                # Flask-Login may be installed without an active login manager.
                pass
        current_app.logger.info(
            "Dispatching 'POST' request to endpoint '%s' for user '%s'", url, uid or 'anonymous'
        )

    def _process_response(self, response, query, start, end, is_post):
        if not response.ok:
            return response.text, response.status_code, response.headers

        sensitive = 'hl' in query
        try:
            data = response.json()
            if not isinstance(data, dict):
                if sensitive:
                    raise ValueError('Invalid highlight envelope')
                return response.text, response.status_code, response.headers

            if 'highlighting' in data:
                sensitive = True
                self._filter_highlights(data)
            elif is_post or 'docs' not in data.get('response', {}):
                return response.text, response.status_code, response.headers

            if not is_post and 'allocatedBytes' in data:
                self._log_usage(data, start, end)
            data['filtered'] = 'true'
            return json.dumps(data), response.status_code, response.headers
        except Exception as error:
            current_app.logger.error(error)
            if sensitive:
                return json.dumps({'error': 'Unable to process highlighted response'}), 502
            return response.text, response.status_code, response.headers

    def preprocess_request(self, handler: str, query) -> None:
        config = current_app.config
        for key, value in (config.get('SOLR_INJECT_QUERY_PARAMS') or {}).items():
            query.setdefault(key, value)

        defaults = config.get('SOLR_SERVICE_DEFAULT_FIELDS')
        if defaults and handler == 'SOLR_SERVICE_SEARCH_HANDLER' and 'fl' not in query:
            query['fl'] = ','.join(defaults)

        if 'hl' in query and handler.endswith(('_SEARCH_HANDLER', '_BIGQUERY_HANDLER')):
            # Redaction needs the document identity and publisher even for narrow projections.
            fields = query['fl'].split(',')
            for field in ('id', 'publisher'):
                if field not in fields:
                    fields.append(field)
            query['fl'] = ','.join(fields)
            if 'q' in query:
                query.setdefault('hl.q', query['q'])

        boosts = config.get('SOLR_SERVICE_BOOST_TYPES')
        if boosts and 'boostType' in query:
            names = query['boostType']
            if not isinstance(names, list):
                names = [names]
            query.setdefault('defType', 'aqp')
            query['boost'] = ' '.join(boosts[name] for name in names if name in boosts)

    @staticmethod
    def _log_usage(data, start, end):
        query = data.get('responseHeader', {}).get('params', {}).get('q')
        if not query:
            return
        allocated = data['allocatedBytes']
        current_app.logger.info('Query: %s, Allocated Bytes: %s', query, allocated)
        with current_app.session_scope() as session:
            session.add(
                QueryLog(
                    timestamp=start,
                    query=query,
                    allocated_bytes=allocated,
                    request_duration=end - start,
                )
            )
            session.commit()

    def _filter_highlights(self, data):
        docs = data['response']['docs']
        highlights = data['highlighting']
        if not isinstance(docs, list) or not isinstance(highlights, dict):
            raise ValueError('Invalid highlighted response')

        blocked = current_app.config.get('SOLR_SERVICE_DISALLOWED_HIGHLIGHTS_PUBLISHERS', [])
        ids = set()
        for doc in docs:
            doc_id = str(doc['id'])
            ids.add(doc_id)
            publishers = doc.get('publisher', [])
            if not isinstance(publishers, list):
                publishers = [publishers]
            if any(name.lower() in blocked for name in publishers):
                fields = highlights.get(doc_id, {})
                for field in ('body', 'ack'):
                    fields.pop(field, None)

        # Never expose snippets we could not associate with a publisher policy.
        limit = current_app.config.get('SOLR_SERVICE_MAX_FRAGSIZE', 200)
        for doc_id, fields in highlights.items():
            if doc_id not in ids:
                raise ValueError('Unknown highlight document')
            for field, snippets in fields.items():
                if not isinstance(snippets, list):
                    raise ValueError('Invalid highlight snippets')
                fields[field] = [
                    window
                    for text in snippets
                    for window in self.apply_highlight_window(text, limit)
                ]

    def apply_highlight_window(self, highlight_text: str, max_len: int):
        # The publisher limit includes markup. Group only complete matches.
        windows = []
        start = end = None
        for match in _MATCH.finditer(highlight_text):
            if start is not None and match.end() - start > max_len:
                windows.append((start, end))
                start = None
            if start is None:
                start = match.start()
            end = match.end()
        if start is not None:
            windows.append((start, end))

        snippets = []
        for start, end in windows:
            padding = max_len - (end - start)
            if padding < 0:
                continue
            left = max(0, min(start - padding // 2, len(highlight_text) - max_len))
            snippets.append(highlight_text[left : left + max_len])
        return snippets

    @staticmethod
    def set_cookies(request):
        names = current_app.config.get('SOLR_SERVICE_FORWARDED_COOKIES', ())
        return {key: request.cookies[key] for key in names if request.cookies.get(key)}

    @staticmethod
    def apply_protective_filters(query, uid, protected, key):
        # A subquery grant must restrict only that subquery's result set.
        fq = key[:-2] + 'fq'
        filters = query.get(fq, [])
        if not isinstance(filters, list):
            filters = [filters]

        with current_app.session_scope() as session:
            grants = session.query(Limits).filter(Limits.uid == uid, Limits.field.in_(protected))
            for grant in grants:
                if grant.filter:
                    query[key] += ',' + grant.field
                    filters.append(grant.filter)
                    query[fq] = filters

    def cleanup_solr_request(self, query):
        config = current_app.config
        uid = request.headers.get('X-Adsws-Uid', 'default')
        if uid == 'default':
            uid = request.headers.get('X-api-uid', 'default')
        content_type = request.content_type or ''
        if 'big-query' not in content_type:
            content_type = 'application/x-www-form-urlencoded'
        headers = {'Content-Type': content_type}

        # Solr log parsers expect the trace field even when the gateway omitted it.
        if _TRACE in request.headers:
            headers[_TRACE] = request.headers[_TRACE]
        query['internal_logging_params'] = f"{_TRACE}={headers.get(_TRACE, 'Root=-')}"
        query['wt'] = 'json'
        query.setdefault('fl', 'id')
        query.setdefault('rows', config['SOLR_SERVICE_DEFAULT_ROWS'])
        query.setdefault('start', 0)

        timeout = config.get('SOLR_SERVICE_TIME_ALLOWED_MS')
        if timeout and 'cursorMark' not in query:
            query['timeAllowed'] = timeout

        snippets = config.get('SOLR_SERVICE_MAX_SNIPPETS', 4)
        fragment = config.get('SOLR_SERVICE_MAX_FRAGSIZE', 200) * 4
        if 'hl' in query:
            query.setdefault('hl.maxHighlightCharacters', fragment)

        # Grants may add a filter while we iterate.
        for key, value in list(query.items()):
            if key in _ALLOWLISTS:
                allowed = config.get(_ALLOWLISTS[key])
                fields = self._fields(value)
                query[key] = ','.join(field for field in fields if not allowed or field in allowed)
            elif key == 'fl' or key.endswith('.fl'):
                self._cleanup_fl(query, uid, key)
            elif key == 'start' or key.endswith('.start'):
                query[key] = _page_int(value, default=0)
            elif key == 'rows' or key.endswith('.rows'):
                rows = _page_int(value, default=config['SOLR_SERVICE_DEFAULT_ROWS'])
                query[key] = min(rows, int(config['SOLR_SERVICE_MAX_ROWS']))
            elif 'hl.' in key and key.endswith('.snippets'):
                query[key] = max(0, min(_safe_int(value, default=snippets), snippets))
            elif 'hl.' in key and key.endswith('.fragsize'):
                # Zero asks Solr to return the entire field.
                query[key] = max(1, min(_safe_int(value, default=fragment), fragment))
        return headers

    @staticmethod
    def _fields(value):
        values = value if isinstance(value, list) else [value]
        return [field.strip().lower() for item in values for field in item.split(',')]

    def _cleanup_fl(self, query, uid, key):
        fields = self._fields(query[key])
        denied = current_app.config.get('SOLR_SERVICE_DISALLOWED_FIELDS') or ()
        protected = [field for field in fields if field in denied]
        public = [field for field in fields if field != '*' and field not in denied]
        if not public and '*' in fields:
            allowed = current_app.config.get('SOLR_SERVICE_ALLOWED_FIELDS', [])
            public = [field for field in allowed if field not in denied]

        query[key] = ','.join(public) or 'id'
        if protected:
            self.apply_protective_filters(query, uid, protected, key)

    @staticmethod
    def _extract_docs_values(text):
        for fragment in text.split('docs(')[1:]:
            value, separator, _ = fragment.partition(')')
            if not separator or not value.strip():
                raise BadRequest()
            yield value

    def check_for_embedded_bigquery(self, params):
        streams = {}
        for key, value in params.items():
            if key not in ('q', 'fq') and not key.endswith(('.q', '.fq')):
                continue
            values = value if isinstance(value, (list, tuple)) else [value]
            for query in values:
                if isinstance(query, str) and 'docs(' in query:
                    for stream in self._extract_docs_values(query):
                        streams.setdefault(stream, None)

        # Preserve the legacy raw bitset upload, but never interpret a JSON
        # request body as CSV.
        raw_data = request.data
        if raw_data and not request.is_json and isinstance(raw_data, (str, bytes)):
            if 'fq' not in params:
                params['fq'] = ['{!bitset}']
            elif isinstance(params['fq'], list) and not any('!bitset' in x for x in params['fq']):
                params['fq'].append('{!bitset}')

            streams.setdefault('old-bad-behaviour', None)
            params['old-bad-behaviour'] = raw_data

        return self._get_stream_data(params, streams, request)

    @staticmethod
    def _is_policy_parameter(name):
        # An inline stream is removed from the query, so it cannot double as a grant or limit.
        leaf = name.rsplit('.', 1)[-1]
        return name in _ALLOWLISTS or leaf in {
            'q',
            'fq',
            'fl',
            'rows',
            'start',
            'wt',
            'timeAllowed',
            'cursorMark',
            'hl',
            'snippets',
            'fragsize',
            'maxHighlightCharacters',
            'internal_logging_params',
        }

    def _get_stream_data(self, params, streams, request):
        remaining = []
        out = []

        for stream_name in streams:
            if stream_name in params:
                if self._is_policy_parameter(stream_name):
                    raise BadRequest()
                value = params.pop(stream_name)
                if isinstance(value, (list, tuple)):
                    if not value:
                        raise BadRequest()
                    value = value[0]
                if value is None or value == '':
                    raise BadRequest()
                out.append((stream_name, (stream_name, value, 'big-query/csv')))
            elif stream_name not in request.files:
                remaining.append(stream_name)

        if remaining:
            source_headers = self._source_headers(request)
        for stream in remaining:
            prefix, value = stream.split('/', 1) if '/' in stream else ('', stream)
            if prefix == 'library':
                if not value:
                    raise BadRequest()
                docs = self._library_stream(value, source_headers)
            else:
                docs = self._vault_stream(value, source_headers)
            out.append((stream, (stream, docs, 'big-query/csv')))

        # Montysolr uses the field name as the filename, including repeated parts.
        for field_name, uploaded in request.files.items(multi=True):
            out.append((field_name, (field_name, uploaded.stream, uploaded.mimetype)))
        return out

    def _source_headers(self, request):
        headers = {}
        authorization = request.headers.get('Authorization')
        if not authorization:
            raise BadRequest()
        headers['Authorization'] = authorization
        forwarded = request.headers.get('X-Forwarded-Authorization')
        if forwarded:
            headers['X-Forwarded-Authorization'] = forwarded
        if _TRACE in request.headers:
            headers[_TRACE] = request.headers[_TRACE]
        return headers

    def _vault_stream(self, value, headers):
        r = current_app.client.get(
            current_app.config['VAULT_ENDPOINT'] + '/' + value, headers=headers
        )
        r.raise_for_status()
        query = json.loads(r.json()['query'])
        try:
            params = parse_qs(query['query'])
        except (KeyError, TypeError, ValueError):
            params = {}
        if value in params:
            return params[value][0]
        if query.get('bigquery'):
            return query['bigquery']
        raise BadRequest()

    def _library_stream(self, library_id, headers):
        url = current_app.config['LIBRARY_ENDPOINT'] + '/' + library_id
        size = current_app.config.get('BIBLIB_MAX_ROWS', 2000)
        params = {'rows': size, 'start': 0}
        documents = set()
        while True:
            response = current_app.client.get(url, params=params, headers=headers)
            response.raise_for_status()
            page = response.json()
            before = len(documents)
            documents.update(page['documents'])
            total = page['metadata'].get('num_documents')

            # BibLib's unstable ordering may repeat an entire page.
            if (
                len(documents) == before
                or len(page['documents']) < size
                or (total is not None and len(documents) >= total)
            ):
                break
            params['start'] += size
        return 'bibcode\n' + '\n'.join(documents)


class Tvrh(SolrInterface):
    """Exposes the solr term-vector histogram endpoint"""

    scopes = []
    rate_limit = [500, 60 * 60 * 24]
    decorators = [advertise('scopes', 'rate_limit')]
    handler = {'default': 'SOLR_SERVICE_TVRH_HANDLER'}


class _RoutedSolrInterface(SolrInterface):
    def get_handler_class(self):
        try:
            uid = int(request.headers.get('X-api-uid', '0'))
        except ValueError:
            raise BadRequest()

        forwarded = request.headers.get('X-Forwarded-Authorization', '')
        auth = forwarded if len(forwarded) > 7 else request.headers.get('Authorization', '')
        if auth[7:] in current_app.config['BOT_TOKENS']:
            return 'bot'
        return 'anonymous' if uid == 1 else 'default'


class Search(_RoutedSolrInterface):
    """Exposes the solr select endpoint"""

    scopes = []
    rate_limit = [5000, 60 * 60 * 24]
    decorators = [advertise('scopes', 'rate_limit')]
    handler = {
        'default': 'SOLR_SERVICE_SEARCH_HANDLER',
        'default_embedded_bigquery': 'SOLR_SERVICE_BIGQUERY_HANDLER',
        'bot': 'BOT_SOLR_SERVICE_SEARCH_HANDLER',
        'bot_embedded_bigquery': 'BOT_SOLR_SERVICE_BIGQUERY_HANDLER',
        'anonymous': 'ANONYMOUS_SOLR_SERVICE_SEARCH_HANDLER',
        'anonymous_embedded_bigquery': 'ANONYMOUS_SOLR_SERVICE_BIGQUERY_HANDLER',
    }


class Qtree(SolrInterface):
    """Exposes the qtree endpoint"""

    scopes = []
    rate_limit = [500, 60 * 60 * 24]
    decorators = [advertise('scopes', 'rate_limit')]
    handler = {'default': 'SOLR_SERVICE_QTREE_HANDLER'}


class BigQuery(_RoutedSolrInterface):
    """Exposes the bigquery endpoint"""

    scopes = ['api']
    rate_limit = [100, 60 * 60 * 24]
    decorators = [advertise('scopes', 'rate_limit')]
    handler = {
        'default': 'SOLR_SERVICE_BIGQUERY_HANDLER',
        'default_embedded_bigquery': 'SOLR_SERVICE_BIGQUERY_HANDLER',
        'bot': 'BOT_SOLR_SERVICE_BIGQUERY_HANDLER',
        'bot_embedded_bigquery': 'BOT_SOLR_SERVICE_BIGQUERY_HANDLER',
        'anonymous': 'ANONYMOUS_SOLR_SERVICE_BIGQUERY_HANDLER',
        'anonymous_embedded_bigquery': 'ANONYMOUS_SOLR_SERVICE_BIGQUERY_HANDLER',
    }

    def post(self):
        query = request.form.to_dict(flat=False)
        query.update(request.args.to_dict(flat=False))
        if request.is_json:
            query.update(request.json)
        return self._forward(query)


def _page_int(value, default):
    number = _safe_int(value, default)
    if number < 0:
        raise BadRequest()
    return number


def _safe_int(val, default):
    if isinstance(val, (list, tuple)):
        val = val[0]
    try:
        return int(val)
    except (ValueError, TypeError):
        return default
