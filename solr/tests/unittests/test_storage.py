import datetime
import json
import os
import runpy

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from solr.app import create_app
from solr.models import Limits, QueryLog


def apply_migrations(engine):
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
    migrations = (
        '51f3b3b5cd5d_creating_basic_db_structure.py',
        '59ce6fb5526_create_query_logging_table.py',
    )
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            for migration in migrations:
                path = os.path.join(root, 'alembic', 'versions', migration)
                runpy.run_path(path)['upgrade']()


@pytest.fixture
def migrated_engine(tmp_path):
    database = tmp_path / 'storage.sqlite'
    engine = create_engine('sqlite:///{}'.format(database))
    apply_migrations(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def test_limits_json_serializes_grant_and_empty_filter():
    grant = Limits(uid='42', field='ack', filter='owner:alice')
    empty_grant = Limits(uid='42', field='full', filter='')

    assert json.dumps(grant.toJSON(), sort_keys=True) == json.dumps(
        {'uid': '42', 'field': 'ack', 'filter': 'owner:alice'}, sort_keys=True
    )
    assert empty_grant.toJSON() == {'uid': '42', 'field': 'full', 'filter': None}


def test_query_log_matches_migration_and_round_trips(migrated_engine):
    schema = {
        column['name']: column for column in inspect(migrated_engine).get_columns('query_log')
    }
    for name, mapped in QueryLog.__table__.columns.items():
        assert schema[name]['nullable'] == mapped.nullable

    session = sessionmaker(bind=migrated_engine)()
    duration = datetime.timedelta(seconds=2, microseconds=500000)
    record = QueryLog(
        timestamp=datetime.datetime(2026, 1, 2, 3, 4, 5),
        query='q=external-field',
        allocated_bytes=8192,
        request_duration=duration,
    )
    try:
        expected_timestamp = datetime.datetime(2026, 1, 2, 3, 4, 5)
        session.add(record)
        session.commit()
    finally:
        session.close()

    reopened_session = sessionmaker(bind=migrated_engine)()
    try:
        stored = reopened_session.query(QueryLog).filter_by(query='q=external-field').one()
        assert stored.timestamp == expected_timestamp
        assert stored.query == 'q=external-field'
        assert stored.allocated_bytes == 8192
        assert stored.request_duration == duration
    finally:
        reopened_session.close()


def test_limits_round_trip_migrated_external_columns(migrated_engine):
    limits_schema = {
        column['name']: column for column in inspect(migrated_engine).get_columns('limits')
    }
    assert {'id', 'uid', 'field', 'filter'} <= set(limits_schema)
    for name in ('uid', 'field'):
        mapped = Limits.__table__.columns[name]
        assert limits_schema[name]['type'].length == mapped.type.length

    session = sessionmaker(bind=migrated_engine)()
    try:
        session.add(Limits(uid='external-user', field='ack', filter='owner:alice'))
        session.commit()
        stored = session.query(Limits).filter_by(uid='external-user').one()
        assert (stored.uid, stored.field, stored.filter) == ('external-user', 'ack', 'owner:alice')
    finally:
        session.close()


def test_failed_query_log_insert_can_be_rolled_back(migrated_engine):
    session = sessionmaker(bind=migrated_engine)()
    try:
        session.add(
            QueryLog(
                timestamp=datetime.datetime(2026, 1, 2),
                allocated_bytes=1,
                request_duration=datetime.timedelta(seconds=1),
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
        assert session.query(QueryLog).count() == 0
    finally:
        session.close()


def test_create_app_sqlite_engine_rolls_back_transactional_ddl(tmp_path):
    database = tmp_path / 'transactional.sqlite'
    app = create_app(SQLALCHEMY_DATABASE_URI='sqlite:///{}'.format(database))
    try:
        with pytest.raises(RuntimeError):
            with app.db.engine.begin() as connection:
                connection.execute(text('CREATE TABLE transient_ddl (id INTEGER)'))
                raise RuntimeError('rollback DDL')

        assert 'transient_ddl' not in inspect(app.db.engine).get_table_names()
    finally:
        app.db.engine.dispose()


def test_named_solr_service_bind_accepts_migrations(tmp_path):
    database = tmp_path / 'solr-service.sqlite'
    app = create_app(
        SQLALCHEMY_DATABASE_URI='sqlite://',
        SQLALCHEMY_BINDS={'solr_service': 'sqlite:///{}'.format(database)},
    )
    engine = app.db.get_engine(app, bind='solr_service')
    try:
        apply_migrations(engine)

        assert inspect(engine).get_table_names() == ['limits', 'query_log']
        assert inspect(app.db.engine).get_table_names() == []
    finally:
        engine.dispose()
        app.db.engine.dispose()
