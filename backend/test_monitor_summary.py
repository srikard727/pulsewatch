from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

import main


@pytest.mark.parametrize('size', [0, 3, 100])
def test_monitor_summary_in_one_query(size, tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'summary.db'}")
    monkeypatch.setattr(main, 'engine', engine)
    now = datetime(2026, 1, 2, tzinfo=timezone.utc)
    monkeypatch.setattr(main, 'now', lambda: now)
    main.Base.metadata.create_all(engine)
    with Session(engine) as db:
        for mid in range(1, size + 1):
            db.add(main.Monitor(id=mid, name=f'm{mid}', url='https://example.com',
                                interval=60, retries=1, next_check=now))
        db.flush()
        if size:
            for mid, hours, status in [(1, 25, 500), (1, 24, 200), (1, 1, 204),
                                       (1, 0, 503), (2, 48, 200)]:
                db.add(main.Check(monitor_id=mid, checked_at=now - timedelta(hours=hours),
                                  status=status, latency_ms=10,
                                  error='Unexpected HTTP status' if status >= 300 else None))
        db.commit()

    statements = []
    event.listen(engine, 'before_cursor_execute', lambda *args: statements.append(args[2]))
    with TestClient(main.app) as client:
        response = client.get('/monitors')
    engine.dispose()

    assert response.status_code == 200
    rows = response.json()
    assert [row['id'] for row in rows] == list(range(1, size + 1))
    if size:
        assert rows[0]['uptime'] == 66.67
        assert rows[0]['last']['status'] == 503
        assert rows[1]['uptime'] is None
        assert rows[1]['last']['status'] == 200
        assert rows[2]['uptime'] is None
        assert rows[2]['last'] is None
    assert len(statements) == 1
