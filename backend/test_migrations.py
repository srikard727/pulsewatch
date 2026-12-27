from pathlib import Path
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
import main


def test_migration_round_trip(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setattr(main, "engine", engine)
    config = Config(str(Path(__file__).with_name("alembic.ini")))
    try:
        command.upgrade(config, "head")
        assert {"monitors", "checks", "incidents"} <= set(inspect(engine).get_table_names())
        assert inspect(engine).get_indexes("checks")[0]["name"] == "ix_checks_monitor_id_id"
        command.check(config)
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO monitors (id, name, url, interval, retries, next_check) VALUES (1, 'test', 'https://example.com', 60, 1, '2026-01-01')"))
        command.upgrade(config, "head")
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM monitors")).scalar_one() == 1
        command.downgrade(config, "base")
        assert not {"monitors", "checks", "incidents"} & set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_incident_upgrade_preserves_existing_monitor_and_check_history(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'existing.db'}")
    monkeypatch.setattr(main, "engine", engine)
    config = Config(str(Path(__file__).with_name("alembic.ini")))
    try:
        command.upgrade(config, "0001_initial")
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO monitors (id, name, url, interval, retries, next_check) "
                "VALUES (1, 'test', 'https://example.com', 60, 1, '2026-01-01')"
            ))
            conn.execute(text(
                "INSERT INTO checks (id, monitor_id, checked_at, status, latency_ms) "
                "VALUES (7, 1, '2026-01-01', 200, 12.5)"
            ))
        command.upgrade(config, "head")
        command.check(config)
        assert "incidents" in inspect(engine).get_table_names()
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM incidents")).scalar_one() == 0
        command.downgrade(config, "0001_initial")
        assert "incidents" not in inspect(engine).get_table_names()
        with engine.connect() as conn:
            assert conn.execute(text("SELECT name FROM monitors WHERE id = 1")).scalar_one() == "test"
            assert conn.execute(text(
                "SELECT monitor_id, status, latency_ms FROM checks WHERE id = 7"
            )).one() == (1, 200, 12.5)
    finally:
        engine.dispose()


def test_query_index_upgrade_and_downgrade_preserve_history(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'indexes.db'}")
    monkeypatch.setattr(main, "engine", engine)
    config = Config(str(Path(__file__).with_name("alembic.ini")))

    def indexes(table):
        return {idx["name"]: idx["column_names"] for idx in inspect(engine).get_indexes(table)}

    def assert_history():
        with engine.connect() as conn:
            assert conn.execute(text("SELECT id, name FROM monitors")).one() == (1, "test")
            assert conn.execute(text("SELECT id, monitor_id, status FROM checks")).one() == (7, 1, 500)
            assert conn.execute(text("SELECT id, monitor_id, reason FROM incidents")).one() == (9, 1, "timeout")

    try:
        command.upgrade(config, "0002_incidents")
        assert indexes("monitors") == {}
        assert indexes("checks") == {"ix_checks_monitor_id": ["monitor_id"]}
        assert indexes("incidents") == {
            "ix_incidents_monitor_id": ["monitor_id"],
            "uq_active_incident": ["monitor_id"],
        }
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO monitors (id, name, url, interval, retries, next_check) "
                "VALUES (1, 'test', 'https://example.com', 60, 1, '2026-01-01')"
            ))
            conn.execute(text(
                "INSERT INTO checks (id, monitor_id, checked_at, status, latency_ms) "
                "VALUES (7, 1, '2026-01-01', 500, 12.5)"
            ))
            conn.execute(text(
                "INSERT INTO incidents (id, monitor_id, started_at, reason) "
                "VALUES (9, 1, '2026-01-01', 'timeout')"
            ))
        command.upgrade(config, "head")
        assert indexes("monitors") == {"ix_monitors_next_check": ["next_check"]}
        assert indexes("checks") == {"ix_checks_monitor_id_id": ["monitor_id", "id"]}
        assert indexes("incidents") == {
            "ix_incidents_monitor_id_id": ["monitor_id", "id"],
            "uq_active_incident": ["monitor_id"],
        }
        command.check(config)
        assert_history()

        command.downgrade(config, "0002_incidents")
        assert indexes("monitors") == {}
        assert indexes("checks") == {"ix_checks_monitor_id": ["monitor_id"]}
        assert indexes("incidents") == {
            "ix_incidents_monitor_id": ["monitor_id"],
            "uq_active_incident": ["monitor_id"],
        }
        assert_history()

        command.upgrade(config, "head")
        command.check(config)
        assert_history()
    finally:
        engine.dispose()
