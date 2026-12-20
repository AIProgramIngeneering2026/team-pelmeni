"""7.4: shared repository SQL plus real PostgreSQL checks in CI."""
import os
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text

from api.main import build_dispatcher, _raw_db
from pelmeni.dispatcher import ToolError
from pelmeni.tool import ToolContext
from storage.db import SqlAlchemyConnection, PostgresUnitOfWork
from storage.jobs import SqliteJobRepository
from storage.idempotency import SqliteIdempotencyStore
from storage.rooms import SqliteRoomRepository
from storage.migrations import upgrade, _url
from storage.current import current

ROOM = UUID('00000000-0000-0000-0000-0000000000aa')


def test_sqlalchemy_adapter_preserves_bound_values_and_mapping_rows(tmp_path):
    path = tmp_path / 'sqlalchemy.sqlite3'
    upgrade(path)
    engine = create_engine(f'sqlite:///{path.as_posix()}')
    try:
        with engine.begin() as raw:
            connection = SqlAlchemyConnection(raw)
            assert SqliteRoomRepository(connection).get(ROOM).id == ROOM
            assert len(SqliteRoomRepository(connection).list_available()) == 1
            store = SqliteIdempotencyStore(connection)
            record = store.begin(scope='scope', key="key?with:quotes'", request_fingerprint='fp')
            assert record.state == 'NEW'
            assert store.begin(scope='scope', key=record.key, request_fingerprint='fp').state == 'IN_PROGRESS'
            store.complete(record, {'id': 'saved'})
            replay = store.begin(scope='scope', key=record.key, request_fingerprint='fp')
            assert replay.state == 'DONE' and replay.result_data == {'id': 'saved'}
            assert store.begin(scope='scope', key=record.key, request_fingerprint='other').state == 'REUSED'
            pending = store.begin(scope='scope', key='pending', request_fingerprint='fp')
            store.fail(pending)
            assert store.begin(scope='scope', key='pending', request_fingerprint='fp').state == 'NEW'
            assert list(connection.execute('SELECT id FROM rooms'))[0]['id'] == str(ROOM)
            with pytest.raises(ValueError, match='parameter count'):
                connection.execute('SELECT ?', ())
    finally:
        engine.dispose()


def test_explicit_storage_path_overrides_environment(monkeypatch, tmp_path):
    monkeypatch.setenv('ROOMBOOK_DB_URL', 'postgresql+psycopg://invalid/database')
    path = tmp_path / 'isolated.sqlite3'
    assert _raw_db(path) == str(path)
    assert _url(path).startswith('sqlite:///')
    assert _raw_db() == 'postgresql+psycopg://invalid/database'
    build_dispatcher(path)


@pytest.fixture
def postgres_url():
    url = os.environ.get('ROOMBOOK_TEST_DB_URL')
    if not url:
        pytest.skip('Set ROOMBOOK_TEST_DB_URL to a disposable PostgreSQL database')
    upgrade(url)
    return url


def test_postgres_dispatch_restart_replay_and_rollback(postgres_url, monkeypatch):
    actor = uuid4()
    context = ToolContext(actor, False, uuid4())
    start = datetime.now(timezone.utc) + timedelta(days=700, seconds=uuid4().int % 100000000)
    request = {'room_id': ROOM, 'start_at': start, 'end_at': start + timedelta(hours=1), 'topic': 'PG test'}
    dispatcher = build_dispatcher(postgres_url)
    first = dispatcher.dispatch('create_booking', request, context, idempotency_key='pg-test')
    restarted = build_dispatcher(postgres_url)
    replay = restarted.dispatch('create_booking', request, context, idempotency_key='pg-test')
    assert replay.replayed and replay.data == first.data
    job_id = UUID(first.data['id'])
    assert restarted.dispatch('get_own_booking', {'id': job_id}, context).data == first.data

    original = SqliteJobRepository.update_state
    def fail_after_update(self, *args, **kwargs):
        original(self, *args, **kwargs)
        raise RuntimeError('rollback test')
    monkeypatch.setattr(SqliteJobRepository, 'update_state', fail_after_update)
    with pytest.raises(ToolError, match='') as error:
        restarted.dispatch('cancel_booking', {'id': job_id}, context)
    assert error.value.code == 'INTERNAL_ERROR'
    engine = create_engine(postgres_url)
    try:
        with PostgresUnitOfWork(engine) as uow:
            assert current() is uow
            assert uow.jobs.get(job_id).state.value == 'PENDING_CONFIRMATION'
            rows = uow._conn.execute('SELECT * FROM booking_history WHERE booking_id=?', (str(job_id),)).fetchall()
            assert len(rows) == 1
        with pytest.raises(RuntimeError, match='No active'):
            current()
        monkeypatch.setattr(SqliteJobRepository, 'update_state', original)
        restarted.dispatch('cancel_booking', {'id': job_id}, context)
        assert restarted.dispatch('get_own_booking', {'id': job_id}, context).data['state'] == 'CANCELLED'
    finally:
        engine.dispose()


def test_postgres_readiness_uses_configured_database(postgres_url, monkeypatch):
    from fastapi.testclient import TestClient
    from api.main import build_app
    monkeypatch.setenv('ROOMBOOK_DB_URL', postgres_url)
    with TestClient(build_app()) as client:
        assert client.get('/health/ready').status_code == 200
        assert client.get('/health/live').status_code == 200
    from storage.health import PostgresReadinessCheck
    from api.app import create_app
    from sqlalchemy.engine import make_url
    offline = make_url(postgres_url).set(port=1).render_as_string(hide_password=False)
    with TestClient(create_app(readiness_check=PostgresReadinessCheck(offline))) as client:
        assert client.get('/health/ready').status_code == 503
        assert client.get('/health/live').status_code == 200
