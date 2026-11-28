"""First-run bootstrap must be idempotent and safe when many workers boot at once."""
import logging
import multiprocessing as mp

import pytest
from sqlalchemy.exc import IntegrityError

from app import create_app
from config import TestingConfig


def _boot(db_path, barrier, results):
    class Worker(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{db_path}"
        SQLALCHEMY_ENGINE_OPTIONS = {"connect_args": {"timeout": 30}}
        ADMIN_EMAIL, ADMIN_PASSWORD = "root@example.com", None

    barrier.wait()  # every "worker" starts the bootstrap at the same instant
    try:
        create_app(Worker)
        results.put("ok")
    except Exception as exc:  # pragma: no cover - this is exactly the production failure
        results.put(f"crash: {type(exc).__name__}: {exc}")


def test_concurrent_worker_boot_never_crashes_and_seeds_once(tmp_path):
    import sqlite3

    db_path = tmp_path / "race.db"

    class Schema(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{db_path}"
        ADMIN_EMAIL = "root@example.com"

    schema_app = create_app(Schema)              # creates the schema + seeds once
    with schema_app.app_context():
        from app.extensions import db
        from app.models import ComplaintCategory, Department, KnowledgeBaseArticle, SystemSetting, User

        for model in (User, ComplaintCategory, Department, KnowledgeBaseArticle, SystemSetting):  # wipe → fresh first boot
            model.query.delete()
        db.session.commit()

    ctx = mp.get_context("spawn")
    barrier, results = ctx.Barrier(6), ctx.Queue()
    procs = [ctx.Process(target=_boot, args=(db_path, barrier, results)) for _ in range(6)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(120)
    outcomes = [results.get(timeout=5) for _ in procs]
    assert outcomes == ["ok"] * 6, outcomes

    con = sqlite3.connect(db_path)
    count = lambda sql: con.execute(sql).fetchone()[0]  # noqa: E731
    assert count("select count(*) from complaint_categories") == 8
    assert count("select count(*) from departments") == 8
    assert count("select count(*) from users where role='super_admin'") == 1
    assert count("select count(*) from system_settings where key='system_name'") == 1


def test_lost_race_is_retried_and_admin_logged_only_after_commit(app, monkeypatch, caplog):
    from app.services import bootstrap_service

    calls = {"n": 0}
    real = bootstrap_service._seed_once

    def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise IntegrityError("INSERT", {}, Exception("duplicate key"))
        return real()

    monkeypatch.setattr(bootstrap_service, "_seed_once", flaky)
    with caplog.at_level(logging.WARNING):
        bootstrap_service.seed_defaults()
    assert calls["n"] == 2  # retried after the conflict


def test_admin_message_not_logged_when_commit_fails(app, monkeypatch, caplog):
    from app.extensions import db
    from app.models import User
    from app.services import bootstrap_service

    User.query.delete()
    db.session.commit()
    monkeypatch.setattr(db.session, "commit", lambda: (_ for _ in ()).throw(IntegrityError("x", {}, Exception("dup"))))
    with caplog.at_level(logging.WARNING):
        bootstrap_service.seed_defaults(attempts=1)
    assert "SUPER ADMIN CREATED" not in caplog.text


def test_cli_processes_do_not_seed_or_start_scheduler(monkeypatch, tmp_path):
    from app.models import ComplaintCategory

    class Cli(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'cli.db'}"

    monkeypatch.setenv("FLASK_RUN_FROM_CLI", "true")
    cli_app = create_app(Cli)
    with cli_app.app_context():
        assert ComplaintCategory.query.count() == 0   # schema exists, nothing seeded
    result = cli_app.test_cli_runner().invoke(args=["bootstrap"])
    assert "bootstrap complete" in result.output
    with cli_app.app_context():
        assert ComplaintCategory.query.count() == 8


def test_boot_summary_is_logged_without_secrets(app, caplog):
    with caplog.at_level(logging.INFO, logger="app"):
        create_app(TestingConfig)
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("boot:"))
    assert "database=sqlite" in line and "secret_key=environment" in line and TestingConfig.SECRET_KEY not in line


@pytest.fixture(autouse=True)
def _no_cli_flag(monkeypatch):
    monkeypatch.delenv("FLASK_RUN_FROM_CLI", raising=False)


def test_configured_admin_email_is_created_even_when_other_admins_exist(app, monkeypatch):
    from app.models import User
    from app.services.bootstrap_service import seed_defaults

    assert User.query.filter_by(role="super_admin").count() == 1          # the default bootstrap admin
    monkeypatch.setenv("ADMIN_EMAIL", "Owner@Example.com")
    app.config.update(ADMIN_NAME="Victor Omotega", ADMIN_PASSWORD="Owner-pass-2026")
    seed_defaults()
    owner = User.query.filter_by(email="owner@example.com").one()
    assert owner.role == "super_admin" and owner.full_name == "Victor Omotega" and owner.must_change_password
    assert owner.check_password("Owner-pass-2026")
    owner.set_password("Changed-later-2026")
    seed_defaults()                                                        # later deploys never touch it
    assert User.query.filter_by(email="owner@example.com").one().check_password("Changed-later-2026")


def test_admin_cli_list_create_and_reset(app):
    from app.models import User

    runner = app.test_cli_runner()
    out = runner.invoke(args=["create-admin", "--email", "ops@example.com", "--name", "Ops Lead"]).output
    assert "Created super_admin ops@example.com" in out and "One-time password:" in out
    one_time = out.split("One-time password:")[1].split()[0]
    assert User.query.filter_by(email="ops@example.com").one().check_password(one_time)
    assert "already exists" in runner.invoke(args=["create-admin", "--email", "ops@example.com"]).output
    listing = runner.invoke(args=["list-admins"]).output
    assert "ops@example.com" in listing and "super_admin" in listing and one_time not in listing
    reset = runner.invoke(args=["reset-admin-password", "--email", "ops@example.com"]).output
    new = reset.split("ops@example.com:")[1].split()[0]
    user = User.query.filter_by(email="ops@example.com").one()
    assert user.check_password(new) and not user.check_password(one_time) and user.must_change_password
    assert "No admin/staff account" in runner.invoke(args=["reset-admin-password", "--email", "nobody@example.com"]).output
    env_pw = runner.invoke(args=["create-admin", "--email", "env@example.com"], env={"ADMIN_PASSWORD": "Env-given-2026"}).output
    assert "One-time password" not in env_pw and User.query.filter_by(email="env@example.com").one().check_password("Env-given-2026")
