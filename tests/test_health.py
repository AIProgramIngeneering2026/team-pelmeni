"""7.3: HTTP-пробы, отказ и восстановление в том же приложении."""
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Event
from uuid import uuid4

from fastapi.testclient import TestClient

from api.app import create_app
from api.main import build_app
from pelmeni.events import logger
from storage.health import SqliteReadinessCheck


def test_unconfigured_readiness_fails_closed_but_liveness_works():
    with TestClient(create_app()) as client:
        assert client.get('/health/live').json() == {'status': 'alive'}
        response = client.get('/health/ready')
        assert response.status_code == 503
        assert response.json() == {'status': 'not_ready'}
        assert response.headers['Cache-Control'] == 'no-store'


def test_database_disappears_and_recovers_without_restarting_app(tmp_path, monkeypatch):
    path = tmp_path / 'health database.sqlite3'
    monkeypatch.setenv('ROOMBOOK_DB', str(path))
    app = build_app()
    with TestClient(app) as client:
        start = datetime.now(timezone.utc) + timedelta(days=1)
        headers = {'X-Actor-Id': str(uuid4())}
        created = client.post('/jobs', headers=headers, json={
            'room_id': '00000000-0000-0000-0000-0000000000aa',
            'start_at': start.isoformat(), 'end_at': (start + timedelta(hours=1)).isoformat(),
            'topic': 'health-test'})
        assert created.status_code == 201
        assert client.get('/health/ready').status_code == 200
        offline = path.with_suffix('.offline')
        path.rename(offline)
        try:
            response = client.get('/health/ready')
            assert response.status_code == 503
            assert response.json() == {'status': 'not_ready'}
            assert not path.exists()  # readiness не создаёт новую пустую БД
            assert client.get('/health/live').status_code == 200
        finally:
            offline.rename(path)
        recovered = client.get('/health/ready')
        assert recovered.status_code == 200
        assert recovered.json() == {'status': 'ready'}
        assert client.get('/jobs/' + created.json()['id'], headers=headers).json() == created.json()
        assert client.app is app


def test_write_lock_blocks_readiness_not_liveness_and_recovery_is_automatic(tmp_path, monkeypatch):
    path = tmp_path / 'locked.sqlite3'
    monkeypatch.setenv('ROOMBOOK_DB', str(path))
    with TestClient(build_app()) as client:
        with sqlite3.connect(path) as connection:
            connection.execute('BEGIN IMMEDIATE')
            assert client.get('/health/ready').status_code == 503
            assert client.get('/health/live').status_code == 200
            connection.rollback()
            assert client.get('/health/ready').status_code == 200
            assert connection.execute('SELECT count(*) FROM bookings').fetchone()[0] == 0
            assert connection.execute('SELECT count(*) FROM booking_history').fetchone()[0] == 0


def test_empty_existing_database_is_not_ready(tmp_path):
    path = tmp_path / 'empty.sqlite3'
    with sqlite3.connect(path):
        pass
    with TestClient(create_app(readiness_check=SqliteReadinessCheck(path))) as client:
        assert client.get('/health/ready').status_code == 503
        assert client.get('/health/live').status_code == 200


def test_probe_exception_is_sanitized_and_requests_have_distinct_ids(caplog):
    secret = 'postgres://private-user:fake-secret@example/db SELECT /private/path'

    def fail():
        raise RuntimeError(secret)

    logger.addHandler(caplog.handler)
    try:
        with TestClient(create_app(readiness_check=fail)) as client:
            ready = client.get('/health/ready')
            live = client.get('/health/live')
        assert ready.status_code == 503 and live.status_code == 200
        assert ready.headers['X-Correlation-ID'] != live.headers['X-Correlation-ID']
        rows = [json.loads(record.getMessage()) for record in caplog.records if record.name == logger.name]
        assert rows[0]['error_code'] == 'DATABASE_UNAVAILABLE'
        assert rows[0]['operation'] == 'health.readiness'
        assert secret not in caplog.text + ready.text
    finally:
        logger.removeHandler(caplog.handler)


def test_blocked_probe_does_not_block_http_event_loop():
    entered, release = Event(), Event()

    def wait_for_database():
        entered.set()
        if not release.wait(5):
            raise TimeoutError()

    with TestClient(create_app(readiness_check=wait_for_database)) as client:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(client.get, '/health/ready')
            try:
                assert entered.wait(2)
                assert client.get('/health/live').status_code == 200
            finally:
                release.set()
            assert future.result(timeout=2).status_code == 200
