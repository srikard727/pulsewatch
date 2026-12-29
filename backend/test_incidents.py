import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import call, patch

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from fastapi.testclient import TestClient
import main

@pytest.fixture(params=['sqlite', 'postgresql'])
def db(request, tmp_path, monkeypatch):
    url = os.getenv('INCIDENT_TEST_DATABASE_URL') if request.param == 'postgresql' else f'sqlite:///{tmp_path}/test.db'
    if not url:
        pytest.skip('Dedicated PostgreSQL test database required')
    engine = create_engine(url)
    monkeypatch.setattr(main, 'engine', engine)
    command.upgrade(Config(str(Path(__file__).with_name('alembic.ini'))), 'head')
    with Session(engine) as session:
        monitor = main.Monitor(name='incident test', url='https://example.com', interval=60, retries=0, next_check=main.now())
        session.add(monitor)
        session.commit()
        mid = monitor.id
    try:
        yield engine, mid
    finally:
        main.delete(mid)
        engine.dispose()

def result(error=None):
    return dict(status=500 if error else 200, latency_ms=10, error=error)

def test_lifecycle(db):
    engine, mid = db
    with patch('main.probe', side_effect=[result(), result('failure'), result('failure'), result(), result('second outage')]):
        for _ in range(5):
            main.run_check.run(mid)
    with Session(engine) as session:
        rows = list(session.scalars(select(main.Incident).where(main.Incident.monitor_id == mid).order_by(main.Incident.id)))
        assert len(rows) == 2
        assert rows[0].resolved_at >= rows[0].started_at
        assert rows[0].reason == 'failure'
        assert rows[1].resolved_at is None
    response = TestClient(main.app).get(f'/monitors/{mid}/incidents')
    assert response.status_code == 200
    assert len(response.json()) == 2
    assert all(i['duration_seconds'] >= 0 for i in response.json())

def test_unique_active_incident(db):
    engine, mid = db
    with Session(engine) as session:
        for _ in range(2):
            session.add(main.Incident(monitor_id=mid, started_at=main.now(), reason='failure'))
        with pytest.raises(IntegrityError):
            session.commit()

def test_concurrent_failures_and_recovery(db):
    engine, mid = db
    if engine.dialect.name != 'postgresql':
        pytest.skip('Row locking requires PostgreSQL')
    for error in ['failure', None]:
        with patch('main.probe', return_value=result(error)):
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda _: main.run_check.run(mid), range(4)))
        with Session(engine) as session:
            rows = list(session.scalars(select(main.Incident).where(main.Incident.monitor_id == mid)))
            assert len(rows) == 1
            assert (rows[0].resolved_at is None) == bool(error)

def test_unknown_monitor(db):
    assert TestClient(main.app).get('/monitors/-1/incidents').status_code == 404


def test_query_indexes_on_migrated_schema(db):
    engine, _ = db
    inspector = inspect(engine)
    expected = {
        "monitors": {"ix_monitors_next_check": ["next_check"]},
        "checks": {"ix_checks_monitor_id_id": ["monitor_id", "id"]},
        "incidents": {
            "ix_incidents_monitor_id_id": ["monitor_id", "id"],
            "uq_active_incident": ["monitor_id"],
        },
    }
    for table, indexes in expected.items():
        actual = {idx["name"]: idx["column_names"] for idx in inspector.get_indexes(table)}
        assert actual == indexes


def test_probe_retries_control_incident_lifecycle(db):
    """A failed attempt is not a failed check unless every attempt fails."""
    engine, mid = db
    with Session(engine) as session:
        session.get(main.Monitor, mid).retries = 1
        session.commit()

    outcomes = iter([
        httpx.ConnectTimeout, 200,  # Recovery within the check: no incident.
        httpx.ConnectTimeout, httpx.ReadTimeout,  # Exhaustion: open incident.
        httpx.ReadTimeout, 204,  # Recovery within the check: resolve incident.
    ])
    real_client = httpx.Client
    requests = []

    def handler(request):
        requests.append(request)
        outcome = next(outcomes)
        if isinstance(outcome, type):
            raise outcome("simulated timeout", request=request)
        return httpx.Response(outcome)

    def client_factory(**kwargs):
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    def persisted_results():
        with Session(engine) as session:
            checks = session.scalars(select(main.Check).where(
                main.Check.monitor_id == mid).order_by(main.Check.id)).all()
            incidents = session.scalars(select(main.Incident).where(
                main.Incident.monitor_id == mid)).all()
            return [(c.status, c.error) for c in checks], incidents

    with (
        patch("main.validate_target"),
        patch("main.httpx.Client", side_effect=client_factory),
        patch("main.time.sleep") as sleep,
    ):
        main.run_check.run(mid)
        checks, incidents = persisted_results()
        assert checks == [(200, None)]
        assert incidents == []

        main.run_check.run(mid)
        checks, incidents = persisted_results()
        assert checks == [(200, None), (None, "ReadTimeout")]
        assert len(incidents) == 1
        assert incidents[0].reason == "ReadTimeout"
        assert incidents[0].resolved_at is None
        incident_id = incidents[0].id

        main.run_check.run(mid)
        checks, incidents = persisted_results()
        assert checks == [(200, None), (None, "ReadTimeout"), (204, None)]
        assert len(incidents) == 1
        assert incidents[0].id == incident_id
        assert incidents[0].resolved_at is not None
        assert incidents[0].resolved_at >= incidents[0].started_at

    assert len(requests) == 6
    assert sleep.call_args_list == [call(1)] * 3
