import os
import re
import tempfile

import numpy as np
import pytest

# Flask-Session picks its storage directory from the working directory when
# app.py is imported, so move into a throwaway directory before importing it.
_session_dir = tempfile.mkdtemp(prefix="attendance-test-")
_original_cwd = os.getcwd()
os.chdir(_session_dir)
os.environ["ATTENDANCE_DB"] = os.path.join(_session_dir, "unused.db")
os.environ["ADMIN_PASSWORD"] = "correct horse battery staple"

import app as app_module  # noqa: E402
import database  # noqa: E402

os.chdir(_original_cwd)

PASSWORD = os.environ["ADMIN_PASSWORD"]


@pytest.fixture(autouse=True)
def fresh_state(tmp_path, monkeypatch):
    """Give every test its own empty database and clean in-memory state."""
    monkeypatch.setenv("ATTENDANCE_DB", str(tmp_path / "attendance.db"))
    monkeypatch.setattr(database, "_db", None)
    monkeypatch.setattr(app_module, "new_face_id", None)
    monkeypatch.setattr(app_module, "is_known", False)
    app_module._login_failures.clear()
    app_module.attendance_confirmations.clear()
    yield


@pytest.fixture
def db():
    return database.get_db()


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


def csrf_from(client, path="/login"):
    html = client.get(path).get_data(as_text=True)
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match, f"No CSRF token on {path}"
    return match.group(1)


@pytest.fixture
def admin(client):
    token = csrf_from(client)
    response = client.post("/login", data={"password": PASSWORD, "csrf_token": token})
    assert response.status_code == 302
    return client


def fake_encoding(seed):
    return np.random.default_rng(seed).normal(0, 0.1, 128)


def add_person(db, first, last, contact, encoding):
    return db.execute(
        "INSERT INTO people (first_name, last_name, contact, face_encoding) VALUES (?, ?, ?, ?)",
        first, last, contact, database.encode_face(encoding),
    )
