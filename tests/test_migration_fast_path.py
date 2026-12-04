"""Starting the app on a database that is already up to date does no migration work."""

from server import database


def _steps(log, names):
    def make(name):
        def step():
            log.append(name)
        return step
    return [(n, make(n)) for n in names]


def test_a_fresh_database_runs_every_migration_once(tmp_path, monkeypatch):
    monkeypatch.setenv("SQLITE_DATABASE_PATH", str(tmp_path / "fresh.db"))
    log = []
    database.run_migrations(_steps(log, ["0001_a", "0002_b"]))
    assert log == ["0001_a", "0002_b"]


def test_a_second_start_runs_no_migration_step(tmp_path, monkeypatch):
    monkeypatch.setenv("SQLITE_DATABASE_PATH", str(tmp_path / "again.db"))
    database.run_migrations(_steps([], ["0001_a", "0002_b"]))
    log = []
    applied = database.run_migrations(_steps(log, ["0001_a", "0002_b"]))
    assert log == []
    assert applied == []


def test_only_a_new_migration_runs_on_the_next_start(tmp_path, monkeypatch):
    monkeypatch.setenv("SQLITE_DATABASE_PATH", str(tmp_path / "newer.db"))
    database.run_migrations(_steps([], ["0001_a"]))
    log = []
    database.run_migrations(_steps(log, ["0001_a", "0002_b"]))
    assert log == ["0002_b"]
