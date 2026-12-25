import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import main


@pytest.fixture
def client(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/history.db")
    monkeypatch.setattr(main, "engine", engine)
    main.Base.metadata.create_all(engine)
    with Session(engine) as db:
        for mid in (1, 2):
            db.add(main.Monitor(id=mid, name=str(mid), url="https://example.com",
                                interval=60, retries=0, next_check=main.now()))
        db.commit()
    with TestClient(main.app) as api:
        yield api
    engine.dispose()


def add_rows(resource, ids):
    with Session(main.engine) as db:
        for row_id in ids:
            mid = 1 if row_id % 2 else 2
            timestamp = main.now()
            if resource == "checks":
                row = main.Check(id=row_id, monitor_id=mid, checked_at=timestamp,
                                 status=200, latency_ms=10)
            else:
                row = main.Incident(id=row_id, monitor_id=mid, started_at=timestamp,
                                    resolved_at=timestamp, reason="timeout")
            db.add(row)
        db.commit()


@pytest.mark.parametrize("resource", ["checks", "incidents"])
def test_history_pages(client, resource):
    path = f"/monitors/1/{resource}"

    def ids(**params):
        response = client.get(path, params=params)
        assert response.status_code == 200
        return [row["id"] for row in response.json()]

    add_rows(resource, range(1, 204))
    assert ids() == list(range(203, 3, -2))
    first = ids(limit=2)
    assert first == [203, 201]
    add_rows(resource, [205])
    assert ids(limit=2, before_id=first[-1]) == [199, 197]
    assert ids(before_id=5) == [3, 1]
    assert ids(before_id=1) == []
    assert client.get(f"/monitors/99/{resource}?limit=2").status_code == 404


@pytest.mark.parametrize("resource", ["checks", "incidents"])
@pytest.mark.parametrize("query", ["limit=0", "limit=101", "before_id=0", "before_id=abc"])
def test_invalid_history_parameters(client, resource, query):
    assert client.get(f"/monitors/1/{resource}?{query}").status_code == 422
