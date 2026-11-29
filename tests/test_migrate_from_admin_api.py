"""manage.py migrate_from_admin_api on SQLite files laid out like installs of the old ``admin_api`` labels.

An old install is built with today's migrations, then its tables, migration rows and content types are
renamed back to the old labels: the same schema 0.1.0a3 and the unreleased search app created.
"""

import contextlib
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
OLD = {"admin_api_mcp_search": "admin_api_search", "admin_api_mcp": "admin_api"}  # new: old, longest first

SEED = """
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.auth.models import Group, Permission, User
from django.contrib.contenttypes.models import ContentType
from admin_api_mcp.contrib.search.models import SearchIndexState
from admin_api_mcp.models import ApiToken, McpUserInstructions
ann = User.objects.create_user("ann")
token, raw = ApiToken.objects.create_token(ann, "laptop")
McpUserInstructions.objects.create(user=ann, instructions="Answer in Arabic.")
ann.user_permissions.add(Permission.objects.get(codename="view_apitoken"))
Group.objects.create(name="ops").permissions.add(Permission.objects.get(codename="change_apitoken"))
ct = ContentType.objects.get_for_model(ApiToken)
LogEntry.objects.create(user=ann, content_type=ct, object_id=str(token.pk), object_repr="laptop", action_flag=CHANGE)
SearchIndexState.objects.create(label="testapp.client", fingerprint="f1")
print(raw)
"""


def manage(db, *args):
    env = {**os.environ, "ADMIN_API_TEST_DB": str(db)}
    cmd = [sys.executable, "-m", "django", *args, "--settings=tests.settings_file_db"]
    result = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def old_name(name):
    """``admin_api_mcp_search_entry`` -> ``admin_api_search_entry``; other names unchanged."""
    for new, old in OLD.items():
        if name.startswith(new):
            return old + name.removeprefix(new)
    return name


@contextlib.contextmanager
def connect(db):
    """A sqlite3 connection that commits and closes."""
    with contextlib.closing(sqlite3.connect(db)) as con, con:
        yield con


def query(db, sql, *params):
    with connect(db) as con:
        return con.execute(sql, params).fetchall()


def to_old_labels(db):
    """Rename the new labels' tables (and their indexes), migration rows and content types to the old ones."""
    with connect(db) as con:
        for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name GLOB 'admin_api_mcp*'"):
            con.execute(f'ALTER TABLE "{table}" RENAME TO "{old_name(table)}"')
        indexes = (
            "SELECT name, sql FROM sqlite_master WHERE type='index' AND name GLOB 'admin_api_mcp*' AND sql NOT NULL"
        )
        for name, sql in con.execute(indexes).fetchall():
            con.execute(f'DROP INDEX "{name}"')
            con.execute(sql.replace(f'"{name}"', f'"{old_name(name)}"', 1))
        for new, old in OLD.items():
            con.execute("UPDATE django_migrations SET app = ? WHERE app = ?", [old, new])
            con.execute("UPDATE django_content_type SET app_label = ? WHERE app_label = ?", [old, new])


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    """An old install with data at the old labels, and the raw token it issued."""
    db = tmp_path_factory.mktemp("old") / "db.sqlite3"
    manage(db, "migrate", "-v0")
    raw = manage(db, "shell", "-c", SEED).splitlines()[-1]  # after the auto-import notice of Django 5.2+
    to_old_labels(db)
    return db, raw


@pytest.fixture
def old_db(template, tmp_path):
    db = tmp_path / "db.sqlite3"
    shutil.copy(template[0], db)
    return db


def dump(db):
    with connect(db) as con:
        return list(con.iterdump())


def test_dry_run_prints_the_plan_and_writes_nothing(old_db):
    before = dump(old_db)
    out = manage(old_db, "migrate_from_admin_api", "--dry-run")
    assert "would migrate admin_api_mcp to 0003_mcp_user_instructions: 0001_initial, 0002_mcp_confirmation" in out
    assert "would copy 1 rows admin_api_apitoken -> admin_api_mcp_apitoken" in out
    assert "admin_api_search: rows not copied, run `manage.py search_index ensure` after migrate." in out
    assert "would create permission admin_api_mcp.view_apitoken" in out
    assert "would grant admin_api_mcp.view_apitoken to 1 user(s)" in out
    assert "would grant admin_api_mcp.change_apitoken to 1 group(s)" in out
    assert "would move 1 admin log entries admin_api.apitoken -> admin_api_mcp" in out
    assert dump(old_db) == before


def test_copies_tables_history_content_types_permissions_and_log(old_db, template):
    manage(old_db, "migrate_from_admin_api")

    assert query(old_db, "SELECT COUNT(*) FROM admin_api_mcp_search_state") == [(0,)]  # derived: rebuilt, not copied
    for table in ("admin_api_apitoken", "admin_api_mcpuserinstructions"):
        new_table = table.replace("admin_api", "admin_api_mcp", 1)
        assert query(old_db, f"SELECT * FROM {new_table}") == query(old_db, f"SELECT * FROM {table}") != []
    history = "SELECT name FROM django_migrations WHERE app = ? ORDER BY name"
    assert query(old_db, history, "admin_api_mcp") == query(old_db, history, "admin_api")
    assert query(old_db, history, "admin_api_mcp_search") == query(old_db, history, "admin_api_search")
    grants = """SELECT t.app_label, p.codename FROM {through} x JOIN auth_permission p ON p.id = x.permission_id
                JOIN django_content_type t ON t.id = p.content_type_id ORDER BY 1"""
    assert query(old_db, grants.format(through="auth_user_user_permissions")) == [
        ("admin_api", "view_apitoken"),
        ("admin_api_mcp", "view_apitoken"),
    ]
    assert [r[0] for r in query(old_db, grants.format(through="auth_group_permissions"))] == [
        "admin_api",
        "admin_api_mcp",
    ]
    log = "SELECT t.app_label FROM django_admin_log l JOIN django_content_type t ON t.id = l.content_type_id"
    assert query(old_db, log) == [("admin_api_mcp",)]

    assert "No migrations to apply." in manage(old_db, "migrate")
    check = f"from admin_api_mcp.models import ApiToken; print(ApiToken.objects.get_for_raw({template[1]!r}).name)"
    assert manage(old_db, "shell", "-c", check).splitlines()[-1] == "laptop"
    issue = "from admin_api_mcp.models import ApiToken as T; print(T.objects.create_token(T.objects.get().user, 'cli')[0].pk)"
    assert manage(old_db, "shell", "-c", issue).splitlines()[-1] == "2"


def test_second_run_copies_nothing(old_db):
    manage(old_db, "migrate_from_admin_api")
    after_first = dump(old_db)
    out = manage(old_db, "migrate_from_admin_api")
    assert "copy 0 rows admin_api_apitoken -> admin_api_mcp_apitoken" in out
    assert not [line for line in out.splitlines() if line.startswith(("create", "grant", "move", "migrate"))]
    assert dump(old_db) == after_first


def test_after_migrate_ran_first(old_db):
    """``migrate`` before the command creates empty tables and the new content types; the command fills them."""
    manage(old_db, "migrate", "-v0")
    out = manage(old_db, "migrate_from_admin_api")
    assert "migrate admin_api_mcp" not in out and "create permission" not in out
    assert query(old_db, "SELECT COUNT(*) FROM admin_api_mcp_apitoken") == [(1,)]
    log = "SELECT t.app_label FROM django_admin_log l JOIN django_content_type t ON t.id = l.content_type_id"
    assert query(old_db, log) == [("admin_api_mcp",)]


def test_install_of_0_1_0a3(old_db):
    """0.1.0a3 had migrations up to 0002 and no search app: the command migrates that far, migrate does the rest."""
    with connect(old_db) as con:
        con.execute("DROP TABLE admin_api_mcpuserinstructions")
        con.execute("DROP TABLE admin_api_search_entry")
        con.execute("DROP TABLE admin_api_search_state")
        con.execute(
            "DELETE FROM django_migrations WHERE app = 'admin_api_search' OR name = '0003_mcp_user_instructions'"
        )
        newer = "app_label = 'admin_api_search' OR model = 'mcpuserinstructions'"
        con.execute(
            f"DELETE FROM auth_permission WHERE content_type_id IN (SELECT id FROM django_content_type WHERE {newer})"
        )
        con.execute(f"DELETE FROM django_content_type WHERE {newer}")

    out = manage(old_db, "migrate_from_admin_api")
    assert "migrate admin_api_mcp to 0002_mcp_confirmation: 0001_initial, 0002_mcp_confirmation" in out
    assert "admin_api_mcp_search" not in out
    out = manage(old_db, "migrate")
    assert "Applying admin_api_mcp.0003_mcp_user_instructions... OK" in out
    assert "Applying admin_api_mcp_search.0001_initial... OK" in out
    assert query(old_db, "SELECT COUNT(*) FROM admin_api_mcp_apitoken") == [(1,)]
