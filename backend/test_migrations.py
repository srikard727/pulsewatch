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
        assert inspect(engine).get_indexes("checks")[0]["name"] == "ix_checks_monitor_id"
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
